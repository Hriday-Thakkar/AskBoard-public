from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


class CategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field("", max_length=1000)


class CategoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    course_id: int
    name: str
    description: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------


class QuestionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., min_length=1, max_length=255)
    body: str = Field(..., min_length=1, max_length=10000)
    category_ids: list[int] = Field(..., min_length=1)


class AuthorSummary(BaseModel):
    id: str
    display_name: str


class QuestionSummary(BaseModel):
    id: int
    course_id: int
    title: str
    status: str
    author: AuthorSummary
    categories: list[CategoryResponse]
    post_count: int
    has_accepted_answer: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Posts (answers + follow-ups within a question's thread)
# ---------------------------------------------------------------------------


class PostCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(..., pattern="^(ANSWER|FOLLOWUP)$")
    body: str = Field(..., min_length=1, max_length=10000)


class Citation(BaseModel):
    """
    A source retrieved for an AI answer (docs/design-rag.md section 6.3).
    `url` is set only for http(s) sources; a `thread` citation instead carries
    `thread_id` and the app links to that thread itself. `clickable` is false
    for uploads with no real URL, which the UI shows as plain text.
    """

    kind: str  # text_fragment | line_range | page | thread
    label: str
    url: str | None
    thread_id: int | None
    resource_type: str
    score: float
    clickable: bool


class AiMetadata(BaseModel):
    model: str
    profile: str
    threshold: float
    top_score: float | None


class PostResponse(BaseModel):
    id: int
    question_id: int
    author: AuthorSummary
    author_role: str  # STUDENT | STAFF | AI
    kind: str
    body: str
    is_accepted: bool
    accepted_by: AuthorSummary | None
    accepted_at: datetime | None
    created_at: datetime
    # Set on AI posts only.
    citations: list[Citation] | None = None
    ai_metadata: AiMetadata | None = None


class PostAcceptPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_accepted: bool


class QuestionDetail(BaseModel):
    id: int
    course_id: int
    title: str
    body: str
    status: str
    author: AuthorSummary
    categories: list[CategoryResponse]
    posts: list[PostResponse]
    closed_by: AuthorSummary | None
    closed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # NONE | PENDING | POSTED | SKIPPED | FAILED (docs/design-rag.md 5.2)
    ai_answer_status: str


# ---------------------------------------------------------------------------
# Course membership (for the app's course picker)
# ---------------------------------------------------------------------------


class MyCourseResponse(BaseModel):
    id: int
    name: str
    semester: str
    role: str
