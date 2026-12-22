"""Reads the board's own threads for the historical-Q&A resource."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ....models.qa import Question
from .chunkers.qa import thread_answer_text, thread_qualifies


async def load_board_threads(db: AsyncSession, course_id: int) -> list[dict]:
    """
    Snapshot the course's qualifying threads (accepted or closed) as plain
    dicts, the content of `threads.json`. Threads with no usable answer text
    are left out.
    """
    result = await db.execute(
        select(Question)
        .options(selectinload(Question.posts))
        .where(Question.course_id == course_id)
        .order_by(Question.id)
    )
    threads: list[dict] = []
    for question in result.scalars().all():
        if not thread_qualifies(question.status, question.posts):
            continue
        answer = thread_answer_text(question.posts)
        if not answer:
            continue
        threads.append(
            {
                "thread_id": question.id,
                "title": question.title,
                "body": question.body,
                "answer_text": answer,
                "updated_at": question.updated_at.isoformat()
                if question.updated_at
                else None,
            }
        )
    return threads
