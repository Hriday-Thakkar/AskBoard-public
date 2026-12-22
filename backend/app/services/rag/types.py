"""
Shared data contracts for the RAG feature (docs/design-rag.md sections 6.1 and 7.2).

These types are the interface between ingestion (chunkers, ingest service) and
the answering pipeline (retrieval, compare, auto-answer). Change them only by
updating the design document first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Chroma metadata values must be flat scalars; keys are listed in the design
# document, section 6.1.
Metadata = dict[str, str | int | float | bool]

# Resource types staff register, and the chunk types they produce. A
# `repository` resource yields `repo_markdown` and `repo_pdf` chunks.
RESOURCE_TYPES = ("syllabus", "schedule", "repository", "historical_qa")
CHUNK_TYPES = ("syllabus", "schedule", "repo_markdown", "repo_pdf", "historical_qa")
CITATION_KINDS = ("text_fragment", "line_range", "page", "thread")

# Profile names become part of the Chroma collection name, which must start
# and end with an alphanumeric character: 2-31 chars, lowercase.
PROFILE_NAME_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]{0,29}[a-z0-9])$")


@dataclass(frozen=True)
class Chunk:
    """One embeddable piece of source text plus the metadata needed to cite it."""

    id: str  # "{resource_id}:{source_path}:{chunk_index}:g{generation}"
    text: str
    metadata: Metadata


@dataclass(frozen=True)
class RetrievedChunk:
    """A chunk returned from a similarity search, with its score."""

    id: str
    resource_type: str
    source_url: str  # = metadata["source_url"], file-level, no fragment
    similarity_score: float  # 1 - cosine distance
    text: str
    metadata: Metadata


@dataclass(frozen=True)
class Metrics:
    embedding_time_ms: int
    retrieval_time_ms: int
    generation_time_ms: int  # 0 when nothing matched
    cpu_percent: float


@dataclass(frozen=True)
class RagResult:
    matched: bool
    # Only chunks at or above the threshold, at most TOP_K, best first.
    retrieved_chunks: list[RetrievedChunk]
    answer: str | None
    # Citation objects as defined in design section 6.3; empty when not matched.
    citations: list[dict]
    metrics: Metrics
    profile: str
    model: str
    threshold: float
    top_score: float | None
