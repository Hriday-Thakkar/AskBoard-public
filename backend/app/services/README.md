# `backend/app/services/`

Business logic. Routers in `routers/` validate input and check access, then call functions here. Services take an `AsyncSession` (and the acting `User` where it matters), raise `QnaError` subclasses from `common/exceptions.py` for anything the caller did wrong, and usually `flush()` rather than `commit()`: the router or `get_db` commits at the end of the request. The exceptions are code that runs outside a request (`bootstrap.py`, background ingestion), which opens its own session with `AsyncSessionLocal`.

## Files

| File | Used by | Purpose |
|---|---|---|
| `auth_service.py` | `routers/auth.py`, `common/dependencies.py` | Password hashing, RS256 JWTs, user lookup, SSO account creation, roster sync at login |
| `roster_service.py` | `routers/admin.py` | Parse a Canvas gradebook CSV (or JSON rows) into `CourseRoster` entries |
| `staff_service.py` | `routers/admin.py` | Parse a `netid,full_name,email` CSV and grant `STAFF` immediately |
| `qa_service.py` | `routers/qa.py` | Categories, questions, posts, accept, close/reopen, and the JSON serializers for threads |
| `bootstrap.py` | `main.py` lifespan | Create the first admin and keep the `grader` account in sync at startup |
| `rag/` | `routers/rag_ingestion.py` | The RAG feature: shared types, and (in `rag/ingestion/`) fetching, chunking and indexing course material |

## `auth_service.py`

- `hash_password` / `verify_password` use passlib bcrypt (bcrypt is pinned below 4.0 in `requirements.txt` for passlib compatibility).
- Tokens are RS256 JWTs with a `type` claim: `access`, `refresh` or `temp` (the short-lived token handed back by the SSO callback and the dev netid login, exchanged for a real access token). If `JWT_PRIVATE_KEY` / `JWT_PUBLIC_KEY` are blank, `_ensure_auto_keys` generates an in-memory key pair, so tokens stop working after a restart.
- `get_or_create_user_by_netid` is the SSO path; it then calls `_sync_roster_course_access`, which turns every active `CourseRoster` row for that netid into a `STUDENT` grant. This is why a roster upload does nothing until the student logs in.
- `authenticate_local` returns no user when `password_hash` is NULL, so SSO-only accounts cannot log in with a password.

## `roster_service.py` and `staff_service.py`

Both read CSV text, validate headers, cap the row count (`MAX_ROWS` 1000 and 200) and return a summary with a list of per-row errors rather than failing the whole file on one bad row. The roster result counts `imported` / `updated` / `deactivated` (students missing from a re-upload are deactivated); the staff result counts `accounts_created` / `access_granted` / `already_staff`. The roster parser understands Canvas's export format: it skips the "Points Possible" row, takes the given name from `Last, First` as the display name, and takes the netid from `SIS Login ID`. Roster rows only record expected students; the staff import creates accounts and `STAFF` grants straight away and is idempotent.

## `qa_service.py`

- **Loading:** `_get_question` loads a question with author, categories, posts and post authors in one go (`selectinload`), always filtered by `course_id`, and uses `populate_existing` so a second load in the same request sees writes made by the first.
- **Rules it enforces:** a question's category ids must belong to the course; posting to a `CLOSED` thread is a 409; only `ANSWER` posts can be accepted, and accepting one clears any other accepted post on the question; closing a closed thread (or reopening an open one) is a 409.
- **Serializers:** `serialize_question_summary` / `serialize_question_detail` / `serialize_post` build the dicts that match `schemas/qa.py`. Summaries compute `post_count` and `has_accepted_answer` from the loaded posts.
- `create_post` takes `author_role` from the caller (the router passes the member's effective course role), so the role is snapshotted at post time.

## `bootstrap.py`

Runs once per process start. It creates an admin from `ADMIN_USERNAME` / `ADMIN_PASSWORD` if no admin other than `grader` exists, and creates or updates the `grader` admin from `GRADER_PASSWORD_HASH` (base64 of a bcrypt hash, applied every start). On a fresh database it loops, logging `admin_bootstrap_waiting_for_schema`, until `alembic upgrade head` has run. It returns early when neither variable is set, so anything that must happen on every start has to go before that return.

## `rag/`

- **`types.py`**: the dataclasses shared between ingestion and answering (`Chunk`, `RetrievedChunk`, `Metrics`, `RagResult`), the resource/chunk type names and the profile-name pattern. These are the contract in `docs/design-rag.md` section 7.2; change the document first.
- **`ingestion/`**: turning a registered resource into vectors.
  - `safe_url.py`: SSRF guard. Only `http(s)`, resolves the host once, rejects private/loopback/link-local addresses, and pins the connection to the checked IP. Git hosts on `RAG_GIT_HOSTS` are trusted by name.
  - `fetchers.py`: fetch a web page (manual redirects, size cap, HTML only), shallow-clone a repository with the `git` binary (token sent only to `GITLAB_HOST`, via environment, never argv), unpack an uploaded zip with zip-slip and size guards.
  - `snapshots.py`: write each source to `{RAG_DATA_DIR}/{resource_id}/current/` atomically (build in a temp dir, swap with renames). Every ingestion reads the snapshot, not the network, so different profiles are built from the same bytes.
  - `board.py`: read qualifying board threads (accepted or closed) for the historical Q&A snapshot.
  - `chunkers/`: two layers. Layer 1 is structure-aware and fixed: `html.py` (strip page chrome, split at `h2`/`h3`, keep a Text Fragment snippet), `markdown.py` (split at headings 1–3, record line ranges), `pdf.py` (whole PDF as one passage, each word tagged with its page), `qa.py` (one chunk per thread, never split; unaccepted AI posts excluded). Layer 2 (`fallback.py`) is the configurable part: `sliding.py` (fixed window with overlap) or `semantic.py` (merge similar sentences, with a size cap that falls back to a sliding window). `passage.py` keeps each word's line/page so any chunk can report its exact location; `common.py` builds chunk ids and metadata.
  - `profiles.py`: the two chunking presets (`sliding-window`, `type-tailored`), per-model query instructions, and profile creation. Profiles are immutable: reusing a name with different settings is a 409.
  - `ports.py` / `backends.py`: ingestion talks to the embedding service and vector store only through the `Embedder` and `VectorStore` protocols. `backends.py` binds them to `rag/clients/infinity.py` and `rag/vector_store.py` at request time and returns a 503 if those modules are missing, so the board keeps working without the RAG services.
  - `ingest_service.py`: the orchestration: register or upload a resource, claim an ingestion (one at a time per resource and profile), refresh the snapshot, chunk, embed in batches, upsert the new generation, delete the old one; on failure, delete only the new generation. `recover_stuck_ingestions` fails anything left `RUNNING` by a restart.

The answering half (embedding a question, retrieval, prompt, generation, citations, the AI post and `/rag/compare`) is specified in `docs/design-rag.md` sections 5–7 and lives alongside these files under `rag/`.
