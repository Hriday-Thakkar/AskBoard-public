"""
Staff RAG query routes (docs/design-rag.md sections 7.6 and 11):

- `POST /courses/{course_id}/rag/compare`: a dry run of the answering pipeline
  for the T6 harness. It reads the profile row and calls `pipeline.run`, which
  only reads ChromaDB and calls Infinity and Ollama. It writes nothing: no
  Question, no Post, no vector-store change.
- `GET /courses/{course_id}/rag/health`: which services are up and which
  models they serve, for the staff UI.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends

from ..common.dependencies import CourseMember, require_course_staff
from ..config import settings
from ..schemas.rag_compare import CompareRequest, CompareResponse, RagHealth
from ..services.rag import pipeline
from ..services.rag.clients import chroma, infinity, ollama

router = APIRouter(prefix="/courses/{course_id}/rag", tags=["rag-query"])
logger = structlog.get_logger()

Staff = Annotated[CourseMember, Depends(require_course_staff)]

# At most two compare runs generate at once, to protect the VM. The harness is
# sequential, so it never waits on this.
_compare_slots = asyncio.Semaphore(2)


@router.post("/compare", response_model=CompareResponse)
async def compare(course_id: int, body: CompareRequest, _: Staff) -> dict:
    async with _compare_slots:
        result = await pipeline.run(
            body.question,
            course_id,
            body.ingestion_profile,
            body.similarity_threshold,
            body.system_prompt,
            body.generation_model,
        )
    logger.info(
        "rag_compare",
        course_id=course_id,
        profile=body.ingestion_profile,
        model=body.generation_model,
        matched=result.matched,
        top_score=result.top_score,
    )
    return {
        "matched": result.matched,
        "retrieved_chunks": [
            {
                "resource_type": c.resource_type,
                "source_url": c.source_url,
                "similarity_score": c.similarity_score,
                "text": c.text,
            }
            for c in result.retrieved_chunks
        ],
        "answer": result.answer,
        "metrics": {
            "embedding_time_ms": result.metrics.embedding_time_ms,
            "retrieval_time_ms": result.metrics.retrieval_time_ms,
            "generation_time_ms": result.metrics.generation_time_ms,
            "cpu_percent": result.metrics.cpu_percent,
        },
    }


@router.get("/health", response_model=RagHealth)
async def health(course_id: int, _: Staff) -> dict:
    infinity_health, chroma_ok, ollama_health = await asyncio.gather(
        infinity.health(), chroma.heartbeat(), ollama.health()
    )
    return {
        "infinity": infinity_health,
        "chroma": {"ok": chroma_ok, "models": []},
        "ollama": ollama_health,
        "default_profile": settings.RAG_DEFAULT_PROFILE,
    }
