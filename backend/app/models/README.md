# `backend/app/models/`

SQLAlchemy 2.0 ORM models (typed `Mapped[...]` columns) for every MySQL table. All models inherit `Base` from `database.py`. `__init__.py` imports every model so Alembic's `env.py` sees the full metadata; a new model file must be added there too. The schema itself is created by the migrations in `backend/app/migrations/versions/`, not by `create_all`, so a column change needs a migration as well as a model edit.

## Files

| File | Tables | What they hold |
|---|---|---|
| `user.py` | `users` | Every account: local (username + bcrypt hash), SSO (netid/email) or both |
| `course.py` | `courses`, `course_rosters`, `user_course_access` | Courses, the imported gradebook roster, and the actual per-course login grants |
| `qa.py` | `categories`, `questions`, `question_categories`, `posts` | The board: tags, threads and every post in a thread |
| `rag.py` | `rag_resources`, `rag_ingestion_profiles`, `rag_ingestions` | Registered RAG source material, named ingestion configurations, and per-(resource, profile) ingestion state |

## `user.py`

`User.id` is a UUID string (36 chars), not an integer; every foreign key to it is `String(36)`. `netid`, `email`, `username`, `password_hash` and `display_name` are all nullable, because an account may be SSO-only (no password) or local-only (no netid). `role` is the **global** role, `ADMIN` or `USER`. Course roles are not stored here.

## `course.py`

- **`Course`**: `name`, `semester`. Deleting a course cascades to its roster, access grants, categories and questions.
- **`CourseRoster`**: one row per student in an imported Canvas gradebook CSV (`netid`, `full_name`, `email`, `is_active`). It is a list of who *should* have access. It grants nothing by itself; access is created when a listed, active netid logs in.
- **`UserCourseAccess`**: the real grant. Composite primary key `(user_id, course_id)`, `role` is `STUDENT` or `STAFF`. A global `ADMIN` needs no row: `common/dependencies.py` treats admins as staff everywhere.

## `qa.py`

- **`Category`**: per-course tag, unique by `(course_id, name)`.
- **`Question`**: the root of a thread. `status` is `OPEN` or `CLOSED`; `closed_at` / `closed_by_user_id` record who closed it. `posts` is ordered by `Post.created_at`.
- **`QuestionCategory`**: the many-to-many link (a question needs at least one category, enforced in the schema, not here).
- **`Post`**: every reply. `kind` is `ANSWER` or `FOLLOWUP`. `author_role` snapshots the poster's course role when they posted, so a badge does not change if their access later changes. `is_accepted`, `accepted_by_user_id`, `accepted_at` record staff verification. "At most one accepted post per question" is enforced in `services/qa_service.set_post_accepted`, not by a database constraint.

Two relationships point at `users` from the same table (`author` and `accepted_by` / `closed_by`), so each relationship names its `foreign_keys` explicitly.

## `rag.py`

Added by migration `002` (see `docs/design-rag.md` section 4.2).

- **`RagResource`**: one registered source in a course: `resource_type` (`syllabus`, `schedule`, `repository`, `historical_qa`), `source_kind` (`url`, `upload`, or `board` for the board's own history), `name`, `source_url`, and `snapshot_revision` (a hash of the snapshot on disk, used to detect stale ingestions). Unique by `(course_id, resource_type, name)`.
- **`RagIngestionProfile`**: a named, immutable configuration: `embedding_model`, optional `query_instruction` (a prefix some embedding models need on queries only), and `chunking` (JSON, one fallback-chunker config per chunk type). One profile maps to one ChromaDB collection, `c{course_id}__{name}`.
- **`RagIngestion`**: state of one resource in one profile: `status` (`PENDING`, `RUNNING`, `DONE`, `FAILED`), `generation` (bumped every run and embedded in chunk ids so a re-ingest can swap in safely), `source_revision`, `chunk_count`, `error`.

The chunk text and vectors are not in MySQL. They live in ChromaDB; these tables only track what was ingested and how.

## Conventions

- Timestamps use `server_default=func.now()`; MySQL `DATETIME` has no time zone, and the code writes UTC.
- Enums are MySQL `ENUM` columns. Adding a value (for example a new `author_role`) needs an `ALTER TABLE ... MODIFY` migration.
- Lookups in services always filter by `course_id` as well as the row id, so ids from another course 404.
