"""
Retrieval: embed a question with the profile's model and search the profile's
collection (docs/design-rag.md section 7.4).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from . import vector_store
from .clients import infinity
from .metrics import elapsed_ms
from .types import RetrievedChunk


@dataclass(frozen=True)
class Retrieval:
    # Only hits at or above the threshold, best first, at most top_k.
    kept: list[RetrievedChunk]
    # The best similarity seen, whether or not it passed the threshold.
    top_score: float | None
    embedding_time_ms: int
    retrieval_time_ms: int


async def retrieve(
    *,
    course_id: int,
    profile: str,
    embedding_model: str,
    query_instruction: str | None,
    question: str,
    threshold: float,
    top_k: int,
) -> Retrieval:
    start = time.perf_counter()
    vector = await infinity.embed_query(embedding_model, question, query_instruction)
    embedding_ms = elapsed_ms(start)

    start = time.perf_counter()
    hits = await vector_store.query(course_id, profile, vector, top_k)
    retrieval_ms = elapsed_ms(start)

    hits.sort(key=lambda h: h.similarity_score, reverse=True)
    kept = [h for h in hits if h.similarity_score >= threshold]
    return Retrieval(
        kept=kept,
        top_score=hits[0].similarity_score if hits else None,
        embedding_time_ms=embedding_ms,
        retrieval_time_ms=retrieval_ms,
    )
