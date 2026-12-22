"""
The RAG pipeline: the ONE function both auto-answer and `/rag/compare` call
(docs/design-rag.md sections 7.2 and 7.4).

    check model -> embed question -> search profile collection -> threshold
        -> (no hit: matched=False, nothing generated)
        -> build tagged prompt -> generate with Ollama -> citations

Ingestion-time choices (chunking, embedding model) come from the profile row;
query-time choices (threshold, system prompt, generation model) are arguments.
It reads MySQL, Chroma, Infinity and Ollama and writes nothing.
"""

from __future__ import annotations

import time

from sqlalchemy import select

from ...common.exceptions import BadRequestError, NotFoundError
from ...config import settings
from ...database import AsyncSessionLocal
from ...models.rag import RagIngestionProfile
from .citations import build_citations
from .clients import ollama
from .metrics import CpuSampler, elapsed_ms
from .prompt import build_user_prompt
from .retrieval import retrieve
from .types import Metrics, RagResult


async def load_profile(course_id: int, name: str) -> RagIngestionProfile:
    """The course's profile by name, or 404. Never creates one."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(RagIngestionProfile).where(
                RagIngestionProfile.course_id == course_id,
                RagIngestionProfile.name == name,
            )
        )
        profile = result.scalar_one_or_none()
    if profile is None:
        raise NotFoundError(
            f"Ingestion profile {name!r} does not exist in course {course_id}; "
            "ingest content under it first"
        )
    return profile


def model_is_pulled(model: str, pulled: list[str]) -> bool:
    # Ollama names an untagged pull "<name>:latest".
    return model in pulled or f"{model}:latest" in pulled


async def require_pulled(model: str) -> None:
    """400 for a model Ollama does not have; the pipeline never pulls one."""
    pulled = await ollama.list_models()
    if not model_is_pulled(model, pulled):
        raise BadRequestError(
            f"Generation model {model!r} is not pulled in Ollama "
            f"(available: {', '.join(pulled) or 'none'}). "
            "Pull it with scripts/pull_models.sh; there is no fallback model."
        )


async def run(
    question: str,
    course_id: int,
    profile: str,
    threshold: float,
    system_prompt: str,
    generation_model: str,
) -> RagResult:
    profile_row = await load_profile(course_id, profile)
    # Checked before anything else, so an unpulled model is always a 400, even
    # for a question that would not have matched.
    await require_pulled(generation_model)

    async with CpuSampler() as cpu:
        found = await retrieve(
            course_id=course_id,
            profile=profile,
            embedding_model=profile_row.embedding_model,
            query_instruction=profile_row.query_instruction,
            question=question,
            threshold=threshold,
            top_k=settings.RAG_TOP_K,
        )
        answer: str | None = None
        generation_ms = 0
        if found.kept:
            start = time.perf_counter()
            answer = await ollama.chat(
                generation_model,
                system_prompt,
                build_user_prompt(question, found.kept),
            )
            generation_ms = elapsed_ms(start)

    matched = bool(found.kept)
    return RagResult(
        matched=matched,
        retrieved_chunks=found.kept,
        answer=answer,
        citations=build_citations(found.kept) if matched else [],
        metrics=Metrics(
            embedding_time_ms=found.embedding_time_ms,
            retrieval_time_ms=found.retrieval_time_ms,
            generation_time_ms=generation_ms,
            cpu_percent=cpu.average,
        ),
        profile=profile,
        model=generation_model,
        threshold=threshold,
        top_score=found.top_score,
    )
