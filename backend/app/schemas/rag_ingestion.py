from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ResourceType = Literal["syllabus", "schedule", "repository", "historical_qa"]
PresetName = Literal["sliding-window", "type-tailored"]


class ResourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource_type: ResourceType
    name: str = Field(..., min_length=1, max_length=255)
    # Required for syllabus / schedule / repository, not allowed for historical_qa.
    source_url: str | None = Field(None, max_length=2048)


class IngestRequest(BaseModel):
    """
    Ingest a resource (or, for ingest-all, every resource) into a named profile.
    A new profile name needs a preset; an existing profile's settings are fixed,
    so any config field supplied must match what is stored.
    """

    model_config = ConfigDict(extra="forbid")
    profile: str = Field(..., min_length=1, max_length=64)
    # Re-fetch the source first (URL resources and the board history).
    refetch: bool = False
    preset: PresetName | None = None
    embedding_model: str | None = Field(None, max_length=255)
    query_instruction: str | None = Field(None, max_length=2000)


class IngestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    resource_id: int
    profile: str
    status: str
    generation: int
    chunk_count: int
    # Live count in the vector store; None if the store could not be reached.
    indexed_chunks: int | None = None
    # Built from an older snapshot than the resource's current one.
    stale: bool = False
    # Chunks were stored but the live count disagrees with the recorded one.
    needs_reingest: bool = False
    # A failure message, or a warning about files skipped during a successful run.
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ResourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    course_id: int
    resource_type: str
    source_kind: str
    name: str
    source_url: str | None
    snapshot_revision: str | None
    last_fetched_at: datetime | None
    created_at: datetime
    ingestions: list[IngestionOut] = []


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    name: str
    embedding_model: str
    query_instruction: str | None
    chunking: dict
    collection: str
    resources_ingested: int
    created_at: datetime


class IngestAccepted(BaseModel):
    ingestions: list[IngestionOut]
