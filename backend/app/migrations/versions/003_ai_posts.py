"""AI-generated posts — 'AI' author role, citations and metadata on posts, auto-answer status on questions

Revision ID: 003
Revises: 002
Create Date: 2026-10-24

See docs/design-rag.md section 4.1. The `ai-assistant` user itself is created
by startup bootstrap, not here, so a fresh database and an upgraded one end up
the same way.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "003"
down_revision: Union[str, None] = "002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_ROLES = sa.Enum("STUDENT", "STAFF", name="post_author_role")
NEW_ROLES = sa.Enum("STUDENT", "STAFF", "AI", name="post_author_role")
AI_STATUS = sa.Enum(
    "NONE", "PENDING", "POSTED", "SKIPPED", "FAILED", name="ai_answer_status"
)


def upgrade() -> None:
    op.alter_column(
        "posts",
        "author_role",
        existing_type=OLD_ROLES,
        type_=NEW_ROLES,
        existing_nullable=False,
    )
    op.add_column("posts", sa.Column("citations", sa.JSON, nullable=True))
    op.add_column("posts", sa.Column("ai_metadata", sa.JSON, nullable=True))
    op.add_column(
        "questions",
        sa.Column(
            "ai_answer_status",
            AI_STATUS,
            nullable=False,
            server_default="NONE",
        ),
    )


def downgrade() -> None:
    # Reverting the enum fails while any 'AI' rows exist, so remove them first.
    op.execute("DELETE FROM posts WHERE author_role = 'AI'")
    op.drop_column("questions", "ai_answer_status")
    op.drop_column("posts", "ai_metadata")
    op.drop_column("posts", "citations")
    op.alter_column(
        "posts",
        "author_role",
        existing_type=NEW_ROLES,
        type_=OLD_ROLES,
        existing_nullable=False,
    )
