"""
Auto-answering new questions (docs/design-rag.md sections 5.2-5.4).

`create_question` commits the question, then, if auto-answer is usable in the
course, marks it PENDING and schedules `run_auto_answer` as a background task.
The task never raises: every outcome lands in `questions.ai_answer_status`
(POSTED, SKIPPED or FAILED). Logs carry ids only, never question or answer text.

Load is bounded three ways: at most RAG_MAX_QUEUE tasks queued or running in
this process, a per-user hourly limit in Redis, and one generation at a time.
All of it assumes a single backend worker (design section 2).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import structlog
from sqlalchemy import select, update

from ...config import settings
from ...database import AsyncSessionLocal
from ...models.qa import Question
from ...models.rag import RagIngestion, RagIngestionProfile
from ...models.user import User
from ...redis_client import get_redis
from .. import qa_service
from ..bootstrap import AI_USERNAME
from . import pipeline

logger = structlog.get_logger()

TOTAL_TIME_LIMIT_SECONDS = 300
SEMAPHORE_WAIT_SECONDS = 120
MAX_QUESTION_CHARS = 2000

_generation_slot = asyncio.Semaphore(1)
_active = 0  # tasks queued or running in this process


def compose_question(title: str, body: str) -> str:
    return f"{title}\n{body}"[:MAX_QUESTION_CHARS]


async def is_usable(db, course_id: int) -> bool:
    """
    Enabled, and the course's default profile has at least one finished
    ingestion with chunks (design 5.2). A plain database check.
    """
    if not settings.RAG_AUTO_ANSWER_ENABLED:
        return False
    result = await db.execute(
        select(RagIngestion.id)
        .join(RagIngestionProfile, RagIngestion.profile_id == RagIngestionProfile.id)
        .where(
            RagIngestionProfile.course_id == course_id,
            RagIngestionProfile.name == settings.RAG_DEFAULT_PROFILE,
            RagIngestion.status == "DONE",
            RagIngestion.chunk_count > 0,
        )
        .limit(1)
    )
    return result.first() is not None


async def within_user_limit(user_id: str) -> bool:
    """Fixed hourly window per asking user. Fails open if Redis is down."""
    hour = datetime.now(timezone.utc).strftime("%Y%m%d%H")
    key = f"rag:auto:{user_id}:{hour}"
    try:
        redis = await get_redis()
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, 3600)
    except Exception:
        logger.warning("rag_rate_limit_unavailable", user_id=user_id)
        return True
    return count <= settings.RAG_MAX_AUTO_ANSWERS_PER_USER_PER_HOUR


async def _set_status(question_id: int, status: str) -> None:
    async with AsyncSessionLocal() as db:
        await qa_service.set_ai_answer_status(
            db, question_id, status, only_if="PENDING"
        )
        await db.commit()


async def _answer(question_id: int, course_id: int, user_id: str) -> str:
    """The work itself; returns the final status."""
    if not await within_user_limit(user_id):
        logger.info("rag_auto_answer_rate_limited", question_id=question_id)
        return "SKIPPED"

    try:
        await asyncio.wait_for(_generation_slot.acquire(), SEMAPHORE_WAIT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning("rag_auto_answer_queue_timeout", question_id=question_id)
        return "FAILED"
    try:
        async with AsyncSessionLocal() as db:
            question = await db.get(Question, question_id)
            if question is None or question.status == "CLOSED":
                return "SKIPPED"
            text = compose_question(question.title, question.body)

        result = await pipeline.run(
            text,
            course_id,
            settings.RAG_DEFAULT_PROFILE,
            settings.RAG_SIMILARITY_THRESHOLD,
            settings.RAG_SYSTEM_PROMPT,
            settings.RAG_GENERATION_MODEL,
        )
    finally:
        _generation_slot.release()

    if not result.matched or not result.answer:
        logger.info(
            "rag_auto_answer_no_match",
            question_id=question_id,
            top_score=result.top_score,
        )
        return "SKIPPED"

    async with AsyncSessionLocal() as db:
        ai_user = (
            await db.execute(select(User).where(User.username == AI_USERNAME))
        ).scalar_one()
        post = await qa_service.create_ai_post(
            db,
            question_id,
            ai_user,
            result.answer,
            result.citations,
            {
                "model": result.model,
                "profile": result.profile,
                "threshold": result.threshold,
                "top_score": result.top_score,
            },
        )
        await db.commit()
    return "POSTED" if post is not None else "SKIPPED"


async def run_auto_answer(question_id: int, course_id: int, user_id: str) -> None:
    """Background task for one question. Never raises."""
    global _active
    if _active >= settings.RAG_MAX_QUEUE:
        logger.warning("rag_auto_answer_queue_full", question_id=question_id)
        await _set_status(question_id, "SKIPPED")
        return

    _active += 1
    status = "FAILED"
    try:
        status = await asyncio.wait_for(
            _answer(question_id, course_id, user_id), TOTAL_TIME_LIMIT_SECONDS
        )
    except Exception as exc:
        logger.warning(
            "rag_auto_answer_failed",
            question_id=question_id,
            error=type(exc).__name__,
        )
        status = "FAILED"
    finally:
        _active -= 1

    try:
        # POSTED was already written with the post; this settles the rest.
        if status != "POSTED":
            await _set_status(question_id, status)
    except Exception:
        logger.exception(
            "rag_auto_answer_status_update_failed", question_id=question_id
        )
    logger.info("rag_auto_answer_finished", question_id=question_id, status=status)


async def recover_pending_answers(session_factory=AsyncSessionLocal) -> int:
    """After a restart no auto-answer task survives: fail the ones left PENDING."""
    async with session_factory() as db:
        result = await db.execute(
            update(Question)
            .where(Question.ai_answer_status == "PENDING")
            .values(ai_answer_status="FAILED", updated_at=Question.updated_at)
        )
        await db.commit()
        return result.rowcount
