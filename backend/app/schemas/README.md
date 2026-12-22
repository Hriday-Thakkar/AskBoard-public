# `backend/app/schemas/`

Pydantic models that define the JSON shapes going in and out of the API. They are the contract between the routers and the frontends' `types.ts` files. They hold no behavior beyond validation; ORM models live in `models/`, and rows are turned into response dicts by the services.

## Files

| File | Used by | Contents |
|---|---|---|
| `auth.py` | `routers/auth.py` | `LoginRequest`, `TokenResponse`, `TempTokenResponse`, `RefreshResponse` |
| `admin.py` | `routers/admin.py` | Courses, roster, staff import, local users, course-access grants |
| `qa.py` | `routers/qa.py` | Categories, questions, posts, course picker |

## Conventions

- **Request models** set `model_config = ConfigDict(extra="forbid")`, so unknown fields are rejected with a 422 instead of being ignored.
- **Response models** that are built from ORM objects set `from_attributes=True` (`CourseResponse`, `CategoryResponse`, `UserResponse`, `RosterEntryResponse`). Models built from hand-assembled dicts (`QuestionSummary`, `QuestionDetail`, `PostResponse`) do not; `qa_service.serialize_*` produce those dicts.
- Constraints live on the fields: `Field(min_length=..., max_length=...)` and regex `pattern=` for enums such as `"^(ANSWER|FOLLOWUP)$"` and `"^(STUDENT|STAFF)$"`. Enum-like values are plain strings here, not Python enums; the database enums are in `models/`.

## `auth.py`

`LoginRequest` accepts either `username` + `password` or a dev-only `netid`. A `model_validator` rejects requests with neither. The backend refuses the `netid` path outside development mode (checked in the router, not here). Token responses carry `access_token` (or `temp_token`) and `token_type: "bearer"`.

## `admin.py`

- `CourseCreate` / `CourseUpdate` / `CourseResponse`
- Roster: `RosterEntryResponse`, `RosterEntryPatch`, `RosterRowIn`, `RosterImportPayload`, `RosterUploadResult` (counts of imported, updated and deactivated rows, plus error strings)
- `StaffUploadResult`: accounts created, access granted, already-staff, errors
- Users: `UserCreate` (username 3-50 chars, `[a-zA-Z0-9_-]`, lowercased by a validator; password 8-72 chars), `UserUpdate`, `UserResponse`, `UserWithAccessResponse` (adds `course_access`)
- `CourseAccessGrant`: `course_id` plus `role` of `STUDENT` or `STAFF`

## `qa.py`

| Model | Notes |
|---|---|
| `CategoryCreate` / `CategoryUpdate` / `CategoryResponse` | name up to 100 chars, description up to 1000 |
| `QuestionCreate` | `title` up to 255, `body` up to 10000, `category_ids` must contain at least one id |
| `QuestionSummary` | list-view item: author, categories, `post_count`, `has_accepted_answer` |
| `QuestionDetail` | full thread: includes `posts: list[PostResponse]`, `closed_by`, `closed_at` |
| `PostCreate` | `kind` is `ANSWER` or `FOLLOWUP`; `body` 1-10000 chars |
| `PostResponse` | includes `author_role`, `is_accepted`, `accepted_by`, `accepted_at` |
| `PostAcceptPatch` | `{"is_accepted": bool}` |
| `AuthorSummary` | `{id, display_name}`, reused wherever a person is shown |
| `MyCourseResponse` | course picker row: `id`, `name`, `semester`, caller's `role` |

`PostResponse.author_role` is a free `str` in the schema, but the database column only allows `STUDENT` or `STAFF` today. The frontend `Post` type mirrors it as `'STUDENT' | 'STAFF'`.

## Keeping things in sync

A change to a response shape here needs matching changes in the service serializer that builds it (`services/qa_service.py`) and in each frontend's `src/lib/types.ts` (`frontend/student`, `frontend/staff`, and `frontend/admin` where relevant).
