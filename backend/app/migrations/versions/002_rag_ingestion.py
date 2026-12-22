"""RAG ingestion tables — resources, ingestion profiles, per-profile ingestion state

Revision ID: 002
Revises: 001
Create Date: 2026-10-19
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "rag_resources",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "course_id",
            sa.Integer,
            sa.ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "resource_type",
            sa.Enum(
                "syllabus",
                "schedule",
                "repository",
                "historical_qa",
                name="rag_resource_type",
            ),
            nullable=False,
        ),
        sa.Column(
            "source_kind",
            sa.Enum("url", "upload", "board", name="rag_source_kind"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("source_url", sa.String(2048), nullable=True),
        sa.Column("snapshot_revision", sa.String(64), nullable=True),
        sa.Column("last_fetched_at", sa.DateTime, nullable=True),
        sa.Column(
            "created_by_user_id",
            sa.String(36),
            sa.ForeignKey("users.id"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "course_id",
            "resource_type",
            "name",
            name="uq_rag_resource_course_type_name",
        ),
    )

    op.create_table(
        "rag_ingestion_profiles",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "course_id",
            sa.Integer,
            sa.ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(31), nullable=False),
        sa.Column("embedding_model", sa.String(255), nullable=False),
        sa.Column("query_instruction", sa.Text, nullable=True),
        sa.Column("chunking", sa.JSON, nullable=False),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("course_id", "name", name="uq_rag_profile_course_name"),
    )

    op.create_table(
        "rag_ingestions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "resource_id",
            sa.Integer,
            sa.ForeignKey("rag_resources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.Integer,
            sa.ForeignKey("rag_ingestion_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING", "RUNNING", "DONE", "FAILED", name="rag_ingestion_status"
            ),
            nullable=False,
            server_default="PENDING",
        ),
        sa.Column("generation", sa.Integer, nullable=False, server_default="0"),
        sa.Column("source_revision", sa.String(64), nullable=True),
        sa.Column("chunk_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime, nullable=True),
        sa.Column("finished_at", sa.DateTime, nullable=True),
        sa.UniqueConstraint("resource_id", "profile_id", name="uq_rag_ingestion_pair"),
    )


def downgrade() -> None:
    op.drop_table("rag_ingestions")
    op.drop_table("rag_ingestion_profiles")
    op.drop_table("rag_resources")
