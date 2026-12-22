from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database import Base


class RagResource(Base):
    """
    A piece of course material staff registered for the RAG pipeline: a
    syllabus or schedule page, a course repository, or the board's own
    historical Q&A. The content itself lives in a snapshot on disk and in
    ChromaDB; this row is the registration plus change-tracking metadata.
    See docs/design-rag.md section 4.2.
    """

    __tablename__ = "rag_resources"
    __table_args__ = (
        UniqueConstraint(
            "course_id",
            "resource_type",
            "name",
            name="uq_rag_resource_course_type_name",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    resource_type: Mapped[str] = mapped_column(
        Enum(
            "syllabus",
            "schedule",
            "repository",
            "historical_qa",
            name="rag_resource_type",
        ),
        nullable=False,
    )
    # 'board' is used only by historical_qa, which reads the board's own threads.
    source_kind: Mapped[str] = mapped_column(
        Enum("url", "upload", "board", name="rag_source_kind"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # url: the URL to fetch. upload: optional citation base override.
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # sha256 of the snapshot contents (the git commit sha for repositories).
    snapshot_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    ingestions: Mapped[list[RagIngestion]] = relationship(
        "RagIngestion", back_populates="resource", cascade="all, delete-orphan"
    )


class RagIngestionProfile(Base):
    """
    A named, immutable ingestion configuration: which embedding model and which
    chunking settings produced the chunks in one ChromaDB collection. Ingesting
    under a new profile name yields a separate collection, so several
    configurations can coexist and be compared.
    """

    __tablename__ = "rag_ingestion_profiles"
    __table_args__ = (
        UniqueConstraint("course_id", "name", name="uq_rag_profile_course_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    # Matches ^[a-z0-9]([a-z0-9-]{0,29}[a-z0-9])$ (validated in the service
    # layer): it becomes part of the Chroma collection name, which must end
    # alphanumeric.
    name: Mapped[str] = mapped_column(String(31), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(255), nullable=False)
    # Prefix applied to queries only, for asymmetric embedding models.
    query_instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Per-chunk-type fallback chunker settings (design doc section 8.2).
    chunking: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    ingestions: Mapped[list[RagIngestion]] = relationship(
        "RagIngestion", back_populates="profile", cascade="all, delete-orphan"
    )


class RagIngestion(Base):
    """One row per (resource, profile): the state of that resource's chunks in that profile."""

    __tablename__ = "rag_ingestions"
    __table_args__ = (
        UniqueConstraint("resource_id", "profile_id", name="uq_rag_ingestion_pair"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    resource_id: Mapped[int] = mapped_column(
        ForeignKey("rag_resources.id", ondelete="CASCADE"), nullable=False
    )
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("rag_ingestion_profiles.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        Enum("PENDING", "RUNNING", "DONE", "FAILED", name="rag_ingestion_status"),
        default="PENDING",
        nullable=False,
    )
    # Incremented on every run; chunk ids embed it so a re-ingestion can be
    # swapped in without ever leaving the collection empty.
    generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # The resource's snapshot_revision this ingestion was built from.
    source_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    resource: Mapped[RagResource] = relationship(
        "RagResource", back_populates="ingestions"
    )
    profile: Mapped[RagIngestionProfile] = relationship(
        "RagIngestionProfile", back_populates="ingestions"
    )
