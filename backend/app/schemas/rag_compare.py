"""
Request and response bodies for `POST /api/courses/{course_id}/rag/compare`.

This contract is fixed by the assignment (instructions.md T6) because the
provided harness, eval/compare_harness.py, drives it. Do not rename fields.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1, max_length=2000)
    # The name of an already-ingested profile: chunking and embedding model are
    # decided at ingestion time, so this is the only way to choose them here.
    ingestion_profile: str = Field(..., min_length=1, max_length=31)
    similarity_threshold: float = Field(..., ge=0.0, le=1.0)
    # The literal system prompt for this call, not a label.
    system_prompt: str = Field(..., min_length=1, max_length=4000)
    # An Ollama tag that is already pulled; never pulled or substituted.
    generation_model: str = Field(..., min_length=1, max_length=255)


class CompareChunk(BaseModel):
    resource_type: str
    source_url: str
    similarity_score: float
    text: str


class CompareMetrics(BaseModel):
    embedding_time_ms: int
    retrieval_time_ms: int
    generation_time_ms: int
    cpu_percent: float


class CompareResponse(BaseModel):
    matched: bool
    retrieved_chunks: list[CompareChunk]
    answer: str | None
    metrics: CompareMetrics


class ServiceHealth(BaseModel):
    ok: bool
    models: list[str] = []


class RagHealth(BaseModel):
    infinity: ServiceHealth
    chroma: ServiceHealth
    ollama: ServiceHealth
    default_profile: str
