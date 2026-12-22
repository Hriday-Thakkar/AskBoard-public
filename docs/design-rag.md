# Design: RAG Auto-Responder for QnA

**Status:** v2 (revised after the Goldfish test; see [Revision log](#19-revision-log)).
**Authors:** Hriday Thakkar, Sehar Randhawa.
**Spec this implements:** `instructions.md` tasks T4, T5, T6 (and the parts of T7 and T9 that depend on them). Grading contract: `rubric.md` R4–R8.

This document is meant to be read cold. Everything a developer needs to build the feature is here: the pieces of the assignment and of the existing codebase that matter are restated in section 2 and Appendices A and B.

---

## 1. Problem

QnA is a Piazza-style board. Students ask questions; staff and peers answer; threads stay open until staff close them. Many incoming questions are answered by material the course already has: the syllabus, the schedule, files in the course repositories, and earlier accepted or closed threads on the same board.

We add an auto-responder:

1. Staff register course material. The system fetches it, splits it into chunks, embeds them and stores them in a vector database, remembering exactly where each chunk came from.
2. When someone posts a new question, the system embeds it and looks for similar chunks. If no chunk is similar enough, it does nothing and the question waits for a human, exactly as today. Otherwise a small local language model writes an answer using only the retrieved text. The answer is posted into the thread, clearly labelled AI-generated, with links back to the sources.
3. Staff accept the AI answer, if it is good, with the same button they use for any answer.
4. A staff-only dry-run endpoint, `POST /api/courses/{course_id}/rag/compare`, lets a provided harness evaluate a baseline configuration and then **five axes** (chunking, embedding model, similarity threshold, system prompt, generation model), changing one axis at a time. At least six configurations are run in total: the baseline, one each for chunking, embedding model, threshold and generation model, and at least two for the system prompt.

Non-goals: streaming answers, multi-turn chat with the AI, re-ranking, hybrid keyword search, automated LLM-as-judge scoring, incremental indexing when a thread is newly accepted (re-sync covers it), multi-worker deployment.

---

## 2. Facts about the existing system this design depends on

| Fact | Where | Consequence |
|---|---|---|
| A thread is a `Question` with ordered `Post` rows; `Post.kind` is `ANSWER` or `FOLLOWUP`. | `backend/app/models/qa.py` | An AI answer is a `Post` with `kind=ANSWER`. |
| `Post.author_user_id` is NOT NULL and a foreign key to `users`. | same | The AI needs a real `User` row. |
| `Post.author_role` is a MySQL enum `('STUDENT','STAFF')`. | same, migration `001` | We add `'AI'` with a new migration. |
| `set_post_accepted` only requires `target.kind == "ANSWER"`, plus the route's `require_course_staff`. At most one accepted post per question. | `services/qa_service.py:272` | Staff acceptance of an AI post works with no new code. |
| `create_post` rejects posts on closed threads. | `services/qa_service.py:241` | The AI post must respect closed threads. |
| `get_db` opens a session per request and commits on exit; it closes after the response. | `database.py` | A background task needs its own session (`AsyncSessionLocal`). |
| `require_course_staff` treats a global `ADMIN` as `STAFF` in every course. A non-member of a course gets **404**, a student on a staff route gets **403**. | `common/dependencies.py` | The harness (which logs in as admin) passes the staff check on `/rag/compare`. |
| The `X-App-Surface: student` header clamps any caller's effective role to `STUDENT`; it can only lower a role. | `common/dependencies.py` | Staff using the student app cannot accept answers. Unchanged. |
| Bootstrap returns early when neither `ADMIN_*` nor `GRADER_PASSWORD_HASH` is set. | `services/bootstrap.py` | The AI user must be ensured on every start, before that early return. |
| `PUT /admin/users/{id}` can change any user's password and `DELETE /admin/users/{id}` deletes any non-admin. | `routers/admin.py` | Both must refuse the AI user (a password would let someone log in as it). |
| There are **no routes to edit or delete a question or a post.** `QuestionSummary` exposes `post_count` and `has_accepted_answer`; there is no "unanswered" status, queue or notification system. | `routers/qa.py`, `schemas/qa.py` | An unaccepted AI post does not mark a question as answered anywhere; edits and deletions need no handling. |
| `read_upload_capped` defaults to 2 MB. | `common/uploads.py` | Ingestion uploads pass a larger explicit cap. |
| nginx prod allows 50 MB bodies and 300 s reads; nginx dev has the 60 s default. | `nginx/*.conf` | Add the same two lines to `nginx.dev.conf`. |
| Both thread pages render any `author_role != 'STAFF'` as "Student". Post bodies render as plain text (`whitespace-pre-wrap`). | `frontend/{student,staff}/src/pages/QuestionDetailPage.tsx` | They must learn about `AI`. Bodies stay plain text. |
| The backend runs as a single `uvicorn` process (one worker). Redis and MySQL are already in Compose. | `docker-compose.yml` | Section 5.2's recovery and semaphores assume one worker. Multi-worker is unsupported. |

---

## 3. Architecture

```
 Browser ──► Nginx :80/:8080 ──► FastAPI backend ──┬─► MySQL        (courses, questions, posts, rag_* metadata)
                                      │            ├─► Redis        (abuse counters)
                                      │            ├─► Infinity     (embeddings, OpenAI-style /embeddings)
                                      │            ├─► ChromaDB     (vectors + chunk metadata)
                                      │            ├─► Ollama       (generation, /api/chat)
                                      │            └─► rag_data vol (source snapshots)
                                      └─ clones repos with the git binary and fetches web pages with httpx
```

Three new containers join the Compose stack. **None publishes a port**, in dev or prod: the backend reaches them over the Compose network, and developers use `docker compose exec` (e.g. `docker compose exec ollama ollama pull qwen2.5:1.5b`). They have no authentication of their own, so network isolation is their protection.

| Service | Image (pin exact tags at build time) | Purpose | Volume |
|---|---|---|---|
| `ollama` | `ollama/ollama` | Generation. Models are pulled explicitly by `scripts/pull_models.sh`; the API never pulls. `OLLAMA_MAX_LOADED_MODELS=1`. | `ollama_data:/root/.ollama` |
| `infinity` | `michaelf34/infinity` (CPU variant) | Embeddings. Command lists one `--model-id` per model from env `INFINITY_MODELS`. Downloads models from Hugging Face on first start. | `infinity_cache` (HF cache path) |
| `chroma` | `chromadb/chroma` | Vector store. | `chroma_data` (data path) |
| backend | existing | Gains `git`, `chromadb-client`, `beautifulsoup4`, `lxml`, `pypdf`, `psutil`; volume `rag_data:/data/rag`. | `rag_data` |

- **Version pinning:** `chromadb-client` must equal the `chroma` server version. Pin both in the same commit.
- **Healthchecks:** `ollama` (`ollama list`), `chroma` (heartbeat endpoint), `infinity` (its health endpoint, with a long `start_period` of several minutes for the first model download). The backend does **not** `depends_on` them: the board must work with these services down.
- **Verify before coding:** exact image tags, Infinity's request shape (`POST /embeddings` with `model` and `input`), Chroma's API version, and that each image has an arm64 build (developers on Apple Silicon). If an image lacks arm64, use `platform: linux/amd64` (slow) for that service locally.
- **Event-loop rule:** the backend is async. `chromadb-client`, `pypdf`, BeautifulSoup, zip handling and file I/O are blocking, so they run through `asyncio.to_thread`; git runs through `asyncio.create_subprocess_exec`.
- **Memory plan (deployment VM: 16 GB).** Approximate, to be replaced with `docker stats` measurements in the write-up:

| Component | Approx. RAM |
|---|---|
| Ollama, one loaded model (`qwen2.5:1.5b` ≈ 2 GB; `qwen2.5:3b` ≈ 3.5 GB; only one is loaded at a time) | 2–3.5 GB |
| Infinity with MiniLM | ≈ 0.5 GB |
| Infinity with `gte-Qwen2-1.5B-instruct` (1.5 B parameters at 32-bit) | ≈ 6–7 GB |
| Chroma, backend, MySQL, Redis, nginx | ≈ 3 GB |
| **Total with every model served** | **≈ 12–14 GB** |

  Grading re-runs the harness against the deployment, so all embedding models used by any profile must stay served during grading. If memory is tight: keep `OLLAMA_MAX_LOADED_MODELS=1`, then reduce `INFINITY_MODELS` outside the grading window. Developer machines need Docker Desktop memory raised to about 12 GB or must omit the large model locally.

---

## 4. Data model

### 4.1 Changes to existing tables (migration `003_ai_posts`, owner Sehar)

| Table | Change |
|---|---|
| `posts` | `author_role` enum becomes `('STUDENT','STAFF','AI')` (MySQL `ALTER TABLE ... MODIFY`). New `citations JSON NULL`. New `ai_metadata JSON NULL`. |
| `questions` | New `ai_answer_status ENUM('NONE','PENDING','POSTED','SKIPPED','FAILED') NOT NULL DEFAULT 'NONE'`. Existing rows stay `NONE`. |
| `users` | One new row, created by bootstrap on every start (not by the migration): `username='ai-assistant'`, `display_name='Course AI Assistant'`, `role='USER'`, `password_hash=NULL`. |

`downgrade` first deletes AI posts, then reverts the enum (a revert would otherwise fail once `'AI'` rows exist).

`ai_metadata` is `{"model","profile","threshold","top_score"}` for transparency and the write-up. `citations` is defined in section 6.3.

### 4.2 New tables (migration `002_rag_ingestion`, owner Hriday)

```
rag_resources
  id PK
  course_id FK courses(id) ON DELETE CASCADE
  resource_type ENUM('syllabus','schedule','repository','historical_qa')
  source_kind   ENUM('url','upload','board')       -- 'board' only for historical_qa
  name          VARCHAR(255)
  source_url    VARCHAR(2048) NULL                 -- url: the URL to fetch; upload: optional citation base override; board: NULL
  snapshot_revision VARCHAR(64) NULL               -- sha256 of the snapshot contents; for repositories the git commit sha
  last_fetched_at DATETIME NULL
  created_by_user_id FK users(id)                  -- same naming style as questions.closed_by_user_id
  created_at DATETIME
  UNIQUE (course_id, resource_type, name)          -- one historical_qa row per course is enforced by the name 'Board history'

rag_ingestion_profiles
  id PK
  course_id FK courses(id) ON DELETE CASCADE
  name          VARCHAR(31)   -- regex ^[a-z0-9]([a-z0-9-]{0,29}[a-z0-9])$ (2-31 chars, must END alphanumeric)
  embedding_model VARCHAR(255)
  query_instruction TEXT NULL                      -- prefix applied to QUERIES only (see 7.3)
  chunking      JSON                               -- per-chunk-type config (8.2)
  created_at DATETIME
  UNIQUE (course_id, name)                         -- profiles are IMMUTABLE once created

rag_ingestions                                      -- one row per (resource, profile)
  id PK
  resource_id FK rag_resources(id) ON DELETE CASCADE
  profile_id  FK rag_ingestion_profiles(id) ON DELETE CASCADE
  status ENUM('PENDING','RUNNING','DONE','FAILED')
  generation INT                                   -- increments on every run (see 4.4)
  source_revision VARCHAR(64) NULL                 -- the snapshot_revision this ingestion was built from
  chunk_count INT
  error TEXT NULL
  started_at, finished_at DATETIME NULL
  UNIQUE (resource_id, profile_id)
```

- **Resource types versus chunk types.** A `repository` resource yields chunks typed `repo_markdown` (from `.md`) or `repo_pdf` (from `.pdf`). `syllabus`, `schedule` and `historical_qa` chunks keep their resource type. Chunking config is keyed by **chunk type** (five keys).
- A profile row is immutable. Requesting an existing name with a different embedding model, query instruction or chunking is a 409.
- **Stale:** an ingestion is stale when `rag_ingestions.source_revision != rag_resources.snapshot_revision`. The staff UI shows a "stale" badge.
- **One ingestion at a time per (resource, profile):** starting a run is a conditional `UPDATE ... SET status='PENDING' WHERE status NOT IN ('PENDING','RUNNING')`; if it matches no row, the API returns 409.

### 4.3 Source snapshots

Every ingestion reads from a snapshot on the `rag_data` volume, never from the network or the live database:

```
/data/rag/{resource_id}/current/
   web page / upload : the HTML file(s), or the .md/.pdf files, as fetched or uploaded
   repository        : only the .md and .pdf files, original relative paths
   historical_qa     : threads.json — a list of {thread_id, title, body, answer_text, updated_at}
```

Why: comparing profiles is only meaningful if they are built from the same bytes. A URL that changed, or a thread that was accepted, between two profile ingestions would confound chunking with content. Fetching (or, for the board, re-reading the database) happens only on `refetch=true` or the first ingestion.

- Writes are atomic: build `current.tmp-<uuid>/`, then swap with directory renames, then remove the old one. An in-process `asyncio.Lock` per resource prevents an ingestion reading while a refetch writes.
- `snapshot_revision` = sha256 over the snapshot's files (sorted paths + bytes); for repositories also the `git rev-parse HEAD` value, recorded separately as `commit_sha` in chunk metadata.
- Quota: a snapshot over 300 MB is rejected. Deleting a resource removes its directory.
- **Historical Q&A threads** that qualify: the question has an accepted post **or** `status = CLOSED`. `answer_text` is the accepted post's body; if none is accepted, the bodies of `ANSWER` posts joined with a separator, **excluding AI posts that no human accepted** (feedback-loop guard). A qualifying thread with no usable answer text is omitted.

### 4.4 Vector store layout

- **One Chroma collection per (course, profile):** `c{course_id}__{profile_name}`, cosine distance (`hnsw:space = cosine`), so `similarity = 1 - distance`. A separate collection per profile is required by the spec and is technically necessary because embedding models differ in vector dimension.
- Chunk **id**: `{resource_id}:{source_path}:{chunk_index}:g{generation}` (empty `source_path` for non-repo). Chunk **document** is the text. Embeddings are computed by us through Infinity and passed in.
- **Safe re-ingestion (no window with an empty index):** a run allocates `generation = previous + 1`; upserts all new chunks with that generation in their ids and metadata; only after every batch succeeds does it delete the resource's chunks whose `generation != new`. If anything fails, it deletes the chunks with `generation == new` and leaves the old ones untouched. During the brief overlap a query may see both generations of a chunk (duplicate results); it never sees an empty index.
- **Reconciliation:** `GET /resources` reports, per ingestion, `indexed_chunks` = the live count in Chroma for that resource and profile next to the MySQL `chunk_count`. A mismatch (e.g. after losing `chroma_data`) shows as "needs re-ingest".

---

## 5. Thread integration: how an AI answer fits the thread model

### 5.1 Representation

An AI answer is a normal `Post`:

| Field | Value |
|---|---|
| `author_user_id` | the `ai-assistant` user |
| `author_role` | `'AI'` |
| `kind` | `'ANSWER'`, so the existing accept path applies unchanged |
| `body` | the model's answer text, trimmed; rendered as plain text everywhere |
| `citations` | list of citation objects, primary first (6.3) |
| `ai_metadata` | model, profile, threshold, top score |
| `is_accepted` | `false`. The post is visible immediately; acceptance is a later staff action, never a gate. |

**Rejected:** a separate `ai_answers` table (needs its own accept path and UI merge); a new `kind` `AI_ANSWER` (accept requires `ANSWER`; `kind` models the discussion role, not the author); a nullable `author_user_id` (breaks every serializer that dereferences `post.author`).

### 5.2 Lifecycle (background task with explicit status)

```
POST /courses/{id}/questions
  1. create_question (existing code); commit
  2. auto-answer is "usable" if RAG_AUTO_ANSWER_ENABLED and the default profile exists for the course and has at
     least one DONE ingestion with chunk_count > 0   (a plain DB check)
       usable     → ai_answer_status='PENDING'; commit; schedule run_auto_answer(question_id, course_id) as a BackgroundTask
       not usable → leave 'NONE'
  3. return the QuestionDetail immediately

run_auto_answer  (own AsyncSessionLocal session; never raises; total time limit 300 s)
  a. in-process queue bound: more than RAG_MAX_QUEUE (10) tasks queued or running → SKIPPED
  b. per-user abuse check (Redis, 5.4); over limit → SKIPPED
  c. wait for the generation semaphore (max 120 s, else FAILED)
  d. result = pipeline.run(compose(title, body), course, defaults)        -- 7.3
  e. not matched                          → UPDATE status='SKIPPED'
  f. matched → create_ai_post, one transaction:
       UPDATE questions SET ai_answer_status='POSTED' WHERE id=? AND ai_answer_status='PENDING'   (if 0 rows: stop)
       INSERT post (role AI, kind ANSWER, citations, ai_metadata)
       if the thread is CLOSED → SKIPPED, no post
  g. any exception → UPDATE status='FAILED', structured log with ids only, no post
```

- **Startup recovery:** on startup (single worker) every question still `PENDING` is set to `FAILED`, since the restart killed its task.
- **Manual retry / backfill:** staff can call `POST /courses/{id}/questions/{qid}/ai-answer` for a question in `NONE`, `SKIPPED` or `FAILED` that has no AI post; it follows the same path from step b. This is how pre-existing questions are backfilled and how FAILED ones are retried.
- **Kill switch:** `RAG_AUTO_ANSWER_ENABLED=false` (environment) disables auto-answer everywhere; per course, deleting the default profile (or never creating it) disables it there.

### 5.3 Which questions trigger it

Every new question in a course where auto-answer is usable. The question text is `title + "\n" + body`, truncated to 2000 characters. The schema has no private or anonymous questions and no edit or delete routes (section 2), so no other cases exist. A thread reopened later does not re-run the AI.

### 5.4 Access control, safety and abuse control

- The AI post is created by a service function, not a route, so it bypasses `require_course_member`; it is read through the normal member-guarded GET. The accept route is unchanged (`require_course_staff`).
- `ai-assistant` cannot be deleted, edited or given a password: `DELETE` and `PUT /admin/users/{id}` return 409 for it.
- **Per-user limit:** at most `RAG_MAX_AUTO_ANSWERS_PER_USER_PER_HOUR` (10) auto-answers per asking user, a fixed window: Redis key `rag:auto:{user_id}:{YYYYMMDDHH}`, `INCR` with a 3600 s expiry. If Redis errors, the check **fails open** (and logs); the process-wide generation semaphore and queue bound still cap load.
- **Generation concurrency:** a process-wide `asyncio.Semaphore(1)` serializes auto-answer generations. `/rag/compare` has its own `Semaphore(2)` (protects the VM; the harness is sequential so it never waits).
- **Honest labeling:** the AI post shows "AI-generated, not reviewed by course staff yet" until accepted. Sources are labelled "Sources retrieved for this answer", not "sources used", because the model's answer is not verified against them.
- **Refusals are posted.** If the model replies that the context is insufficient, that reply is still posted. The spec says a matched question gets a posted, cited answer, and the threshold is the only confidence gate. A refusal filter is rejected for v2; revisit if evidence shows it is needed.
- **Feedback-loop guard** and the privacy position are in 4.3 and 8.1: only human-reviewed AI text is ever indexed, and everything ingested is visible to every member of that course through answers and citations (so staff must not register material they would not show students). Indexes are per course; nothing crosses courses.

### 5.5 API and UI changes

- `PostResponse` gains `citations` and `ai_metadata`; `author_role` may be `'AI'`. `QuestionDetail` gains `ai_answer_status`. `frontend/*/src/lib/types.ts` mirrors them by hand.
- Both thread pages: a post with `author_role == 'AI'` shows an **AI-generated** badge, the not-reviewed note (or "Verified by staff" once accepted), the post body as plain text, and the citation list. The staff accept button is unchanged (its label stays "Mark verified"; the API route is `.../accept`).
- **Student app:** while `ai_answer_status == 'PENDING'` the thread page shows "Checking course materials…" and re-fetches the thread every 3 s for up to 120 s. After that it stops polling; a late post appears on the next page load. `NONE`, `SKIPPED`, `FAILED` show nothing extra.
- **Staff app:** the thread header also shows a status chip: `PENDING` "AI checking…", `SKIPPED` "AI: no confident match", `FAILED` "AI: error", and a **Retry AI answer** button for `NONE`/`SKIPPED`/`FAILED` threads with no AI post.

---

## 6. Citation data model

Every chunk stores *primitives*. The clickable URL is built at answer time by `services/rag/citations.py`, so a link format can change without re-ingesting.

### 6.1 Chunk metadata (stored in Chroma; values are flat str/int/float/bool as Chroma requires)

| Key | Type | Meaning |
|---|---|---|
| `course_id` | int | |
| `resource_id` | int | `rag_resources.id` |
| `resource_type` | str | chunk type: `syllabus`, `schedule`, `repo_markdown`, `repo_pdf`, `historical_qa` |
| `source_url` | str | File-level URL **without any fragment** (6.2) |
| `source_path` | str | Path within the repo (`''` otherwise) |
| `citation_kind` | str | `text_fragment`, `line_range`, `page`, `thread` |
| `section` | str | Heading text the chunk sits under (`''` if none) |
| `text_fragment` | str | Snippet for Text Fragment links (`''` if not applicable) |
| `line_start`, `line_end` | int | 1-based inclusive; `-1` if not applicable |
| `page`, `page_end` | int | 1-based; `-1` if not applicable |
| `thread_id` | int | `Question.id` for Q&A, else `-1` |
| `commit_sha` | str | repo commit of the snapshot, else `''` |
| `chunk_index`, `generation` | int | position within `(resource, source_path)`; ingestion run |
| `profile` | str | profile name |

### 6.2 What `source_url` is

| Resource | `source_url` |
|---|---|
| Syllabus / schedule, fetched | the final URL after redirects |
| Syllabus / schedule, uploaded | the staff-supplied `source_url` override if given, else the upload's file name |
| Repository, cloned | `{repo_web_url}/-/blob/{commit_sha}/{source_path}` (`repo_web_url` = clone URL without `.git` and credentials) |
| Repository, uploaded zip or file | `{override base}/{source_path}`; base = the staff-supplied `source_url`, else the zip's file name stem |
| Historical Q&A | `/student/questions/{thread_id}` (a display/identity string; the UI links in-app, see 6.3) |

- **Zip layout:** if every zip member shares one top-level directory, it is stripped; `source_path` is relative to it.
- **Harness compatibility:** the harness decides a retrieval hit by checking `expected_source in chunk.source_url` (Appendix B). To ingest `eval/sample_data` the staff therefore upload with override bases so stored sources read `eval/sample_data/web/syllabus.html` and `eval/sample_data/repo/p1-side-scroller/instructions.md`: zip the *contents* of `eval/sample_data/repo` and set the override base to `eval/sample_data/repo`.
- Only GitLab-style repository URLs get permalinks (`/-/blob/`, `/-/raw/`); repositories are restricted to the allow-listed hosts (8.1), which are GitLab.

### 6.3 Building the citation (answer time)

A citation object (stored in `posts.citations`, returned in `PostResponse`):

```
{ "kind": "text_fragment|line_range|page|thread",
  "label": str, "url": str|null, "thread_id": int|null,
  "resource_type": str, "score": float, "clickable": bool }
```

| `citation_kind` | URL built | Label example |
|---|---|---|
| `text_fragment` | `source_url + "#:~:text=" + percent_encode(text_fragment)`; if `text_fragment` is empty, just `source_url` | `Syllabus — Late Policy` |
| `line_range` | GitLab blob URL: `source_url + "?plain=1#L{start}-{end}"` (the plain view makes line anchors work for markdown); otherwise `source_url + "#L{start}-{end}"` | `p2-buzzer/docs/realtime.md, lines 12–30` |
| `page` | GitLab: replace `/-/blob/` with `/-/raw/`, append `#page={page}`; otherwise `source_url + "#page={page}"` | `lecture-10/slides.pdf, p. 7` |
| `thread` | `url = null`, `thread_id` set; the UI renders an in-app link to `/questions/{thread_id}` within whichever app the viewer is in | `Earlier thread: <title>` |

- `clickable` is true when `url` is an absolute `http(s)` URL, or when `kind == 'thread'`. Otherwise (uploaded files with no real URL) the UI shows the label as plain text.
- **Safe rendering:** the UI only ever sets `href` to a URL whose scheme is `http` or `https` (or an in-app path it builds itself), and renders labels as text. Post bodies are plain text.
- **Percent-encoding** of text fragments escapes `-`, `&` and `,`.
- **Text fragment snippet** (chosen at ingestion, HTML chunk types only): the first complete sentence of the chunk's first block of text (after the heading) that has at least 4 words, whitespace-normalized, cut at a word boundary at ≤ 100 characters. If no such sentence exists, `text_fragment` is empty and the link opens the page without a highlight. Text Fragments cannot match across block elements and browsers without support ignore them; both are accepted limitations.
- **Dedupe and cap:** citations are deduplicated by (`source_url`, location) and capped at 3. The primary citation is the highest-scoring kept chunk.
- *The GitLab URL forms (`?plain=1`, `/-/raw/`, `#page=`) must be tried by hand in a browser during implementation; if one fails, the fix is confined to `citations.py`.*

---

## 7. Service architecture and request flows

### 7.1 Backend module layout (new code under `backend/app/`)

```
config.py                         + RAG settings (section 10)
models/rag.py                     RagResource, RagIngestionProfile, RagIngestion
models/qa.py                      Post: citations, ai_metadata, 'AI' role; Question: ai_answer_status
schemas/rag_ingestion.py          resource / profile / ingest models
schemas/rag_compare.py            compare request + response
schemas/qa.py                     Citation; PostResponse / QuestionDetail additions
routers/rag_ingestion.py          staff routes: resources, profiles, ingest
routers/rag_query.py              /rag/compare, /rag/health
routers/qa.py                     create_question schedules the auto-answer; POST .../ai-answer retry route
routers/admin.py                  refuse edit/delete of the AI user
common/exceptions.py              + BadRequestError (400), ServiceUnavailableError (503)
services/bootstrap.py             ensure the ai-assistant user on every start
services/qa_service.py            create_ai_post, status updates, serializers
services/rag/
  types.py                        dataclasses in 7.2
  clients/infinity.py             embed_documents, embed_query, list_models
  clients/chroma.py               thin wrapper around chromadb-client (via to_thread)
  clients/ollama.py               chat, list_models
  vector_store.py                 collection naming, upsert_chunks, delete_resource, count, query
  retrieval.py                    embed question, query, threshold filter
  prompt.py                       tagged-context prompt builder + escaping
  citations.py                    metadata -> Citation (6.3)
  pipeline.py                     run(...) — the ONE function used by auto-answer and compare
  auto_answer.py                  run_auto_answer (5.2), abuse control
  metrics.py                      timers + CPU sampler
  ingestion/
    safe_url.py                   SSRF guard (8.1)
    fetchers.py                   fetch_web, clone_repo, unpack_zip, snapshot read/write
    chunkers/{html,markdown,pdf,qa,sliding,semantic}.py
    profiles.py                   presets, embedding-model defaults, profile validation
    ingest_service.py             snapshot -> chunk -> embed -> store; run bookkeeping
backend/scripts/rag_score_report.py   prints the top-k similarity scores per question per profile (14.3)
```

### 7.2 Contracts between the two halves

```python
Metadata = dict[str, str | int | float | bool]       # keys exactly as in 6.1

@dataclass(frozen=True)
class Chunk:
    id: str                    # "{resource_id}:{source_path}:{chunk_index}:g{generation}"
    text: str
    metadata: Metadata

@dataclass(frozen=True)
class RetrievedChunk:
    id: str
    resource_type: str
    source_url: str            # = metadata["source_url"]
    similarity_score: float    # 1 - cosine distance
    text: str
    metadata: Metadata

@dataclass(frozen=True)
class Metrics:
    embedding_time_ms: int
    retrieval_time_ms: int
    generation_time_ms: int    # 0 when nothing matched
    cpu_percent: float

@dataclass(frozen=True)
class RagResult:
    matched: bool
    retrieved_chunks: list[RetrievedChunk]     # only chunks >= threshold, at most TOP_K, best first
    answer: str | None
    citations: list[dict]                       # 6.3; empty when not matched
    metrics: Metrics
    profile: str; model: str; threshold: float; top_score: float | None
```

```
vector_store.upsert_chunks(course_id, profile, chunks: list[Chunk], embeddings: list[list[float]]) -> None
vector_store.delete_resource(course_id, profile, resource_id, *, generation_ne=None, generation_eq=None) -> None
vector_store.count(course_id, profile, resource_id) -> int
vector_store.drop_collection(course_id, profile) -> None            # used when a profile is deleted
vector_store.query(course_id, profile, vector: list[float], n: int) -> list[RetrievedChunk]   # similarity filled in, unfiltered
infinity.embed_documents(model: str, texts: list[str]) -> list[list[float]]
infinity.embed_query(model: str, text: str, instruction: str | None) -> list[float]
pipeline.run(question: str, course_id: int, profile: str, threshold: float, system_prompt: str,
             generation_model: str) -> RagResult
```

`pipeline.run` takes a single, already-composed question string. Auto-answer composes `title + "\n" + body` (≤ 2000 chars); `/compare` receives the string as is.

### 7.3 Request flow A — ingestion (staff)

```
Staff UI ─POST /rag/resources (URL) or /rag/resources/upload (file)──► validate, store rag_resources row (no fetch yet)
Staff UI ─POST /rag/resources/{id}/ingest {profile, refetch?, preset?, embedding_model?, query_instruction?}──► 202 (PENDING)
   background task (per (resource, profile), 4.2 guard):
     1. if refetch or no snapshot yet: fetch -> atomic snapshot -> update snapshot_revision
     2. resolve or create the profile (immutable; creation needs a preset; embedding_model optional)
     3. read the snapshot -> structure-aware split by type -> fallback chunker -> list[Chunk]
     4. embed with Infinity in batches of 32
     5. generation-versioned upsert; delete old generation (4.4)
     6. mark DONE (chunk_count, source_revision) or FAILED (error)
Staff UI polls GET /rag/resources every 3 s while any ingestion is PENDING/RUNNING.
```

- **`historical_qa`** is a per-course resource named `Board history` with `source_kind='board'`. It is created lazily the first time a profile is created, by `ingest-all`, or by `POST /resources {resource_type:"historical_qa"}`. Creating a profile automatically queues its ingestion, because Q&A is embedded with every profile's model even though chunking does not change it.
- **Profile creation rules.** `profile` is the name. `preset` (`sliding-window` | `type-tailored`) selects the chunking config and is required when the name is new. `embedding_model` defaults to the preset's model and must be a model Infinity currently serves (`GET /models`), else 422. `query_instruction` defaults from a built-in map keyed by model id (`profiles.py`: MiniLM none; the gte-Qwen2 and BGE families use the instruction prefix documented on their Hugging Face cards — verify the exact strings) and may be overridden explicitly. Example: `{"profile":"embedding-alt","preset":"sliding-window","embedding_model":"Alibaba-NLP/gte-Qwen2-1.5B-instruct"}`. If the name exists, any supplied config field must equal the stored value, else 409.

### 7.4 Request flow B — answering (shared pipeline)

```
t0: query_text = question (profile.query_instruction is prefixed to QUERIES only)
embed : vec = Infinity.embed_query(profile.embedding_model, query_text, instruction)          -> embedding_time_ms
search: hits = Chroma.query(collection(course, profile), vec, n_results=TOP_K)               -> retrieval_time_ms
filter: keep hits with similarity >= threshold
none kept -> RagResult(matched=False, retrieved_chunks=[], answer=None)
check : generation_model must be in Ollama /api/tags, else BadRequestError (400)
build : prompt (7.5)
gen   : Ollama.chat(model, system_prompt, prompt, stream=false,
                    options={temperature:0, seed:0, num_ctx:4096, num_predict:400}, keep_alive="10m")  -> generation_time_ms
return RagResult(matched=True, ...)
```

- `retrieved_chunks` contains **only chunks at or above the threshold**; this is what lets the threshold axis change the harness's retrieval-hit rate.
- Embedding and retrieval use the **profile's** model. The generation model never sees vectors.
- `temperature: 0` and a fixed `seed` make a re-run by the grader as close as possible to the committed report.
- Timeouts (httpx): Infinity `INFINITY_TIMEOUT_SECONDS` per request (600 s; see v2.5), Chroma 30 s, Ollama 240 s (under nginx's 300 s). One retry on connection errors for Infinity and Chroma; no other retries.
- Auto-answer path = `pipeline.run` with the global defaults (section 10) followed by `create_ai_post`.

### 7.5 Prompt construction

```
SYSTEM: {system_prompt}                      # baseline = the guardrail in Appendix B, verbatim
USER:
<context>
<syllabus source="{source_url}" section="{section}"> …chunk text… </syllabus>
<repo_markdown source="…" lines="12-30"> … </repo_markdown>
<repo_pdf source="…" page="7"> … </repo_pdf>
<schedule …> … </schedule>
<historical_qa source="…"> … </historical_qa>
</context>
<question>{question}</question>
```

- Tag name = the chunk's `resource_type`.
- **Escaping:** `&` and `<` are replaced by `&amp;` and `&lt;` in chunk text, in attribute values and in the question, so neither retrieved content nor a student's question can close a tag or open a fake one.
- **Budget:** each chunk's text is truncated to 1500 characters in the prompt; the question to 2000; with `TOP_K = 4` the prompt stays well inside `num_ctx = 4096` (the system prompt is not at risk of being dropped).
- Known limitation: embedding models truncate long inputs silently (MiniLM at 256 tokens). Q&A chunks are never split (spec), so very long threads are embedded from their beginning only.
- Prompt-injection hardening beyond escaping is exactly what axis 4 measures, so the baseline prompt stays the plain guardrail.

### 7.6 Request flow C — compare (dry run)

```
POST /api/courses/{course_id}/rag/compare       (require_course_staff)
 body: { question, ingestion_profile, similarity_threshold, system_prompt, generation_model }
 1. validate (0 <= threshold <= 1; question <= 2000 chars; system_prompt <= 4000 chars)
 2. profile = lookup by (course_id, name) -> 404 if absent (never creates, never ingests)
 3. result = pipeline.run(...)   <- same function as auto-answer
 4. return { matched, retrieved_chunks:[{resource_type, source_url, similarity_score, text}],
             answer|null, metrics:{embedding_time_ms, retrieval_time_ms, generation_time_ms, cpu_percent} }
```

- **Dry-run guarantee:** the handler writes nothing. It reads the profile row and calls the pipeline, which only reads Chroma and calls Infinity/Ollama. No `Question`, no `Post`, no Chroma write. A test asserts question and post counts are unchanged around a call.
- Errors: unknown profile 404; model not pulled 400 naming the model (never a silent fallback); Infinity/Chroma/Ollama unreachable 503; validation 422.
- `cpu_percent` is **host-wide** CPU utilization averaged over the request by sampling `psutil.cpu_percent` every ~200 ms in a background coroutine (the work happens in the Ollama and Infinity containers, so the backend process's own CPU is meaningless). It includes unrelated load, so measure runs on an otherwise idle stack with auto-answer traffic stopped. `generation_time_ms` is 0 when nothing matched.

---

## 8. Ingestion and chunking

### 8.1 Fetching and its security

- **Web pages (syllabus, schedule):** `httpx` GET, redirects followed **manually** (at most 5), 15 s timeout, 5 MB cap, content type must be HTML. If the extracted visible text is under 200 characters (JavaScript-rendered or login-walled pages), ingestion FAILS with "no readable text"; staff use the upload fallback for such pages.
- **SSRF guard (`safe_url.py`), applied to the initial URL and every redirect hop:** scheme must be `http`/`https`; resolve the host **once**, reject if any address is loopback, private (RFC 1918), link-local (including the cloud metadata address `169.254.169.254`) or unspecified, then connect to that checked IP (pinned) with the original `Host`/SNI so DNS rebinding cannot swap the address between check and use.
- **Repositories:** allowed hosts are `RAG_GIT_HOSTS` (default: `GITLAB_HOST`). The URL must be `https` on one of them. Hosts on this list are trusted by name and are exempt from the private-address check (the campus GitLab may sit on a private range), but never from the loopback/link-local/metadata rejection, and redirects off the list are refused. Cloning runs `git -c protocol.allow=never -c protocol.https.allow=always -c http.followRedirects=false clone --depth 1 --single-branch --no-recurse-submodules <url> <tmp>` through `asyncio.create_subprocess_exec` (list arguments, no shell), 120 s timeout, `GIT_TERMINAL_PROMPT=0`. After cloning, a total size over 300 MB aborts. Only `*.md` and `*.pdf` files under 25 MB are copied to the snapshot (skipping `.git`; Git LFS pointer files fail to parse and are skipped with a warning). `git rev-parse HEAD` gives `commit_sha`.
- **GitLab token:** environment variable `GITLAB_ACCESS_TOKEN` (set in `.env`; `.env.template` carries an empty placeholder; never a CI/CD variable, never in the database). It is attached **only when the clone host equals `GITLAB_HOST`**, and is passed to git through the process environment (git's `GIT_CONFIG_*` variables for the HTTP auth header), never in argv or the URL, and scrubbed from logged error text. Operational guidance: create it as a read-only (`read_repository`) project or group access token scoped to the course repositories.
- **Authorization consequence:** any course staff member can register a repository the token can read, and its `.md`/`.pdf` text can then appear in answers to everyone in that course. This is accepted and documented, not prevented.
- **Uploads:** HTML for syllabus/schedule; for repositories a `.zip` or a single `.md`/`.pdf`. Size cap 25 MB (`read_upload_capped(file, max_bytes=...)`). Zip handling rejects absolute paths and `..` components (zip-slip), caps member count (2000) and total uncompressed size (150 MB, zip-bomb guard), keeps only `.md`/`.pdf`. The optional form field `source_url` is the citation override of 6.2.
- **Parsing limits:** PDFs are parsed with `pypdf` inside `to_thread`, capped at 500 pages; a PDF with no extractable text in any page fails with "no extractable text (scanned?)".

### 8.2 Chunking: two layers

**Layer 1 — structure-aware splitting (fixed; not an experiment axis):**

| Chunk type | Structural split | Location data |
|---|---|---|
| `syllabus`, `schedule` | Parse HTML (BeautifulSoup); drop `script`, `style`, `nav`, `header`, `footer`, `form`, `noscript`; split at `h2`/`h3` headings. Each chunk's text starts with its heading, prefixed with the parent `h2` for `h3` sections (e.g. `Week 3 — Tue: Lecture 4 …`), which keeps schedule dates attached to events. | `section`, `text_fragment` |
| `repo_markdown` | Split at ATX headings of level 1–3 (deeper headings stay inside their section), ignoring `#` lines inside fenced code blocks; text before the first heading is its own section. | `line_start`/`line_end`, `section` |
| `repo_pdf` | **No structure.** The whole PDF is one unstructured long passage; every word carries the page it came from. | `page`, `page_end` |
| `historical_qa` | One chunk per qualifying thread. Never split. | `thread_id` |

Fixed rule: a section under 15 words (e.g. a heading with no body) is merged into the following section.

**Layer 2 — fallback chunker (configurable; this is axis 1).** It runs on any layer-1 section longer than `chunk_size` words, and on the entire PDF passage. Config per chunk type, stored in `rag_ingestion_profiles.chunking`:

```json
{
  "syllabus":      { "strategy": "sliding_window", "chunk_size": 160, "chunk_overlap": 40 },
  "schedule":      { "strategy": "sliding_window", "chunk_size": 160, "chunk_overlap": 40 },
  "repo_markdown": { "strategy": "sliding_window", "chunk_size": 160, "chunk_overlap": 40 },
  "repo_pdf":      { "strategy": "sliding_window", "chunk_size": 160, "chunk_overlap": 40 },
  "historical_qa": null
}
```

A semantic entry has the form:

```json
{ "strategy": "semantic", "similarity_threshold": 0.5, "max_chunk_size": 180, "fallback_overlap": 30 }
```

- **Size unit:** `chunk_size`, `chunk_overlap`, `max_chunk_size` count whitespace-delimited **words**, a documented stand-in for tokens. The baseline 160 words (roughly 200–210 wordpieces) stays under the 256-token input limit of `all-MiniLM-L6-v2`; longer input is silently truncated and its tail would be invisible to retrieval. *Verify the limit on the model card.*
- **Sliding window:** windows of `chunk_size` words advancing by `chunk_size − chunk_overlap`, computed over `(word, line)` pairs (markdown) or `(word, page)` pairs (PDF) so each chunk reports exact `line_start`/`line_end` or `page`/`page_end`.
- **Semantic chunker:**
  1. Split the passage into units: sentences by `(?<=[.!?])\s+` **and** newlines; units under 4 words are merged into the next unit.
  2. Embed every unit with the profile's embedding model (one Infinity call per batch of 32).
  3. Grow a span from the first unit: add the next unit while its cosine similarity to the span's running centroid (mean of unit vectors) is ≥ `similarity_threshold`; otherwise close the span and start a new one.
  4. A span with more than `max_chunk_size` words is **not truncated**: the sliding-window chunker (`chunk_size = max_chunk_size`, `chunk_overlap = fallback_overlap`) is applied to that span only.
  The cost is one embedding per unit at ingestion time.

**Presets** (code constants in `profiles.py`):

| Profile | Embedding model | Chunking |
|---|---|---|
| `sliding-window` (**baseline**) | `sentence-transformers/all-MiniLM-L6-v2` | the all-sliding-window JSON above, identical for every type |
| `type-tailored` | `sentence-transformers/all-MiniLM-L6-v2` | `syllabus`: semantic (threshold 0.5, cap 180, overlap 30). `schedule`: sliding window 120 / 30 (short, event-per-entry text where tight windows keep date and event together). `repo_markdown`: sliding window 180 / 60 (long requirement lists and tables; extra overlap protects a row from being cut across a boundary). `repo_pdf`: semantic (threshold 0.45, cap 180, overlap 30) (slide text is fragmentary lines; similarity groups lines that belong to one slide topic, and spans may cross pages). `historical_qa`: none. |
| `embedding-alt` (created by staff, not a preset) | `Alibaba-NLP/gte-Qwen2-1.5B-instruct` (verify the id on its model card) | same as `sliding-window` |

The `type-tailored` values are the starting hypotheses. They may be tuned during the T6 work; any change is recorded in the revision log below, and the final choices plus the evidence go into each member's T10 write-up. **What axis 1 can and cannot show:** because layer 1 is shared, the two profiles differ only on oversized sections and on PDFs. The write-up must state that.

### 8.3 Re-sync, profiles, ingest-all

- **Re-sync** = `POST /rag/resources/{id}/ingest` with `refetch=true` on an existing resource (URL: re-fetch; board: re-read threads; upload: use `PUT .../upload` to replace the file). The resource row survives; other profiles for it become stale until re-ingested.
- **New profile** = the same call with a new profile name. The existing profile's collection is untouched.
- `POST /rag/ingest-all {profile, ...}` ingests every resource of the course into one profile (including Q&A), so building the three comparison profiles takes three calls made in one sitting.

---

## 9. Configuration: ingestion time versus query time

| Knob | Decided at | Lives in | Changing it |
|---|---|---|---|
| Chunking configuration (per chunk type) | **Ingestion** | `rag_ingestion_profiles.chunking` | New profile + ingest |
| Embedding model (+ its query instruction) | **Ingestion** | `rag_ingestion_profiles` | New profile + ingest |
| Similarity threshold | **Query** | `/rag/compare` body; global default for auto-answer | Per request |
| System prompt text | **Query** | `/rag/compare` body (literal text); global default | Per request |
| Generation model | **Query** | `/rag/compare` body; global default | Per request (must be pulled) |
| `TOP_K`, structural splitting, `num_ctx`, `num_predict` | Fixed | settings / code | Not experiment axes |

`/rag/compare` accepts only `ingestion_profile` (the *name* of something already ingested) for the two ingestion-time axes. There is no field through which a request could pretend to swap chunking or embedding after the fact.

The T6 experiment maps onto this: baseline = (`sliding-window`, default threshold, baseline prompt, `qwen2.5:1.5b`). Axis 1 changes the profile to `type-tailored`; axis 2 to `embedding-alt`; axis 3 the threshold; axis 4 the prompt (at least two alternatives); axis 5 the model (e.g. `qwen2.5:3b`; verify the tag in the Ollama library). `eval/configs.json` encodes it; the harness is not modified.

---

## 10. Settings (added to `config.py`; environment-overridable)

| Setting | Default | Purpose |
|---|---|---|
| `INFINITY_URL`, `OLLAMA_URL`, `CHROMA_URL` | Compose service URLs | Endpoints |
| `INFINITY_MODELS` | MiniLM, gte-Qwen2-1.5B | Models Infinity serves (read by Compose) |
| `RAG_AUTO_ANSWER_ENABLED` | `true` | Global kill switch |
| `RAG_DEFAULT_PROFILE` | `sliding-window` | Profile used by auto-answer |
| `RAG_SIMILARITY_THRESHOLD` | `0.40` | Chosen from the tuning set (14.3, `eval/tuning_report.md`) |
| `RAG_GENERATION_MODEL` | `qwen2.5:1.5b` | |
| `RAG_SYSTEM_PROMPT` | baseline guardrail, verbatim (Appendix B) | |
| `RAG_TOP_K` | `4` | |
| `RAG_MAX_AUTO_ANSWERS_PER_USER_PER_HOUR` | `10` | |
| `RAG_MAX_QUEUE` | `10` | Queued + running auto-answers |
| `RAG_DATA_DIR` | `/data/rag` | Snapshots |
| `RAG_GIT_HOSTS` | `GITLAB_HOST` | Repositories may only come from these hosts |
| `GITLAB_HOST` | `git.doit.wisc.edu` | The only host that receives the token |
| `GITLAB_ACCESS_TOKEN` | empty | Runtime secret for cloning; never committed |

---

## 11. API surface

All routes are under `/api/courses/{course_id}`. Resource lookups always match **both** `id` and `course_id`; an id from another course is a 404.

### 11.1 Authorization matrix

| Caller | Every `/rag/*` route and `POST .../ai-answer` | Existing board routes |
|---|---|---|
| Unauthenticated | 401 | 401 |
| Non-member of the course | 404 | 404 |
| Course student (or staff using the student app) | 403 | unchanged |
| Course staff / global admin | allowed | unchanged |

### 11.2 Routes

| Method & path | Request | Success | Errors |
|---|---|---|---|
| `GET /rag/resources` | — | 200 `[ResourceOut]` | |
| `POST /rag/resources` | `{resource_type, name, source_url}` (`source_url` required for syllabus/schedule/repository, forbidden for historical_qa) | 201 `ResourceOut` | 409 duplicate name or URL; 422 invalid or blocked URL |
| `POST /rag/resources/upload` | multipart `resource_type`, `name`, `file`, optional `source_url` | 201 `ResourceOut` | 413 too large; 422 bad type, bad zip |
| `PUT /rag/resources/{id}/upload` | multipart `file`, optional `source_url` | 200 `ResourceOut` | 404; 409 if an ingestion is running; 413; 422 |
| `DELETE /rag/resources/{id}` | — | 204 (removes chunks in every profile, rows, snapshot) | 404; 409 if an ingestion is running |
| `POST /rag/resources/{id}/ingest` | `{profile, refetch=false, preset?, embedding_model?, query_instruction?}` | 202 `IngestionOut` | 404; 409 already running or profile config mismatch; 422 unknown preset, model not served, preset missing for a new profile |
| `POST /rag/ingest-all` | same body | 202 `{ingestions:[IngestionOut]}` | same |
| `GET /rag/profiles` | — | 200 `[ProfileOut]` (name, embedding_model, query_instruction, chunking, collection, resources_ingested) | |
| `DELETE /rag/profiles/{name}` | — | 204 (drops the Chroma collection and ingestion rows) | 404; 409 if an ingestion is running |
| `POST /rag/compare` | section 7.6 | 200 | 404, 400, 503, 422 |
| `GET /rag/health` | — | 200 `{infinity:{ok,models[]}, chroma:{ok}, ollama:{ok,models[]}, default_profile}` | |
| `POST /questions/{qid}/ai-answer` | — | 202 | 404; 409 if an AI post exists or status is `PENDING` |

`ResourceOut`: `{id, course_id, resource_type, source_kind, name, source_url, snapshot_revision, last_fetched_at, ingestions:[IngestionOut]}`. `IngestionOut`: `{profile, status, generation, chunk_count, indexed_chunks, stale, error, started_at, finished_at}`. Lists are small and unpaginated. Error bodies use the existing `{"error","message"}` shape (`{"error":"VALIDATION_ERROR","detail":[…]}` for 422).

---

## 12. UI specification (staff app unless noted)

- **Resources page** (`/resources`, nav link "Resources"): a *Register* form (type select, name, URL) and an *Upload* form (type, name, file, optional "Source URL — what this file stands in for"). A table with one row per resource: name, type, source, last fetched, and one chip per profile showing status, chunk count, a "stale" badge and a "needs re-ingest" badge (indexed ≠ recorded). Row actions: **Ingest into profile** (profile name input or select, preset select for new names, embedding model select filled from `/rag/health`), **Re-sync** (refetch), **Delete**. A *Profiles* panel lists profiles with delete. The page polls every 3 s while any ingestion is `PENDING`/`RUNNING`.
- **Compare page** (`/compare`): question textarea, profile select, threshold number input, system prompt textarea (pre-filled with the baseline), generation model select from `/rag/health`. Result card: matched badge, answer, retrieved chunks (score, source, text), and the four metrics.
- **Thread pages** (student + staff): as in 5.5.
- All new surfaces use the theme tokens introduced by T8.

---

## 13. Files touched

| Area | File | Change | Owner |
|---|---|---|---|
| Compose | `docker-compose.yml` | + `ollama`, `infinity`, `chroma`, volumes, healthchecks; backend env + `rag_data` | Sehar |
| Compose | `docker-compose.prod.yml` (new) | base services; RAG services with named volumes, no published ports | Hriday (base), Sehar (RAG) |
| Config | `.env.template` | + service URLs, `GITLAB_HOST`, `GITLAB_ACCESS_TOKEN=` (empty), RAG settings | Sehar |
| Config | `nginx/nginx.dev.conf` | + `proxy_read_timeout`, `client_max_body_size` | Hriday |
| Backend image | `backend/Dockerfile`, `requirements.txt` | + `git`; + `chromadb-client`, `beautifulsoup4`, `lxml`, `pypdf`, `psutil` | Sehar |
| Migrations | `002_rag_ingestion.py`, `003_ai_posts.py`; `models/__init__.py`, `migrations/env.py` imports | section 4; chain 002 → 003 (single head) | Hriday, Sehar |
| Models | `models/rag.py`, `models/qa.py` | section 4 | Hriday / Sehar |
| Schemas | `schemas/rag_ingestion.py`, `rag_compare.py`, `qa.py` | sections 11, 5.5 | Hriday / Sehar |
| Routers | `routers/rag_ingestion.py`, `rag_query.py`, `qa.py`, `admin.py`, `main.py` | | Hriday / Sehar |
| Services | `services/rag/**`, `bootstrap.py`, `qa_service.py`, `common/exceptions.py` | section 7 | per 7.1 |
| Scripts | `scripts/pull_models.sh`, `backend/scripts/rag_score_report.py` | | Sehar |
| Frontend | `frontend/{student,staff}/src/lib/types.ts`, `pages/QuestionDetailPage.tsx`, copy of a `CitationList` component | AI label, citations, polling, status chip | Sehar |
| Frontend | `frontend/staff/src/pages/ResourcesPage.tsx`, `App.tsx` nav | | Hriday |
| Frontend | `frontend/staff/src/pages/ComparePage.tsx` | | Sehar |
| Tests | `tests/integration/test_rag_ingestion.py`, `test_rag_answers.py`, `test_rag_compare.py`; `tests/unit/test_chunkers.py`, `test_safe_url.py`, `test_citations.py`, `test_prompt.py` | section 14 | Hriday / Sehar |
| Eval | `eval/configs.json`, `eval/tuning_questions.json`, `eval/report.json`, `eval/report.md` | 14.3 | Sehar |
| CI/Deploy | `.gitlab-ci.yml`, `DEPLOYMENT_URL.txt` | T9 | Hriday |
| Docs | `docs/design-rag.md`, `docs/<netid>.md`, `docs/ui/*` | | both |

Existing tests are only extended; no existing assertion is removed or weakened.

---

## 14. Verification plan

### 14.1 Unit tests (no Docker; `tests/unit`)

Chunkers: markdown line ranges including fenced code, HTML boilerplate stripping and small-section merging, PDF page assignment from a fixture, sliding-window overlap and boundaries, semantic chunker with a stub embedder including the over-cap fallback. `safe_url`: loopback, RFC 1918, link-local, metadata IP, redirect-to-private, allow-listed git host. `citations`: all four kinds, dedupe, `clickable`, scheme filtering. `prompt`: tag/question/attribute escaping.

### 14.2 Integration tests (live stack)

Tests that only need MySQL (permissions, validation, duplicate names, profile immutability, SSRF rejection, zip-slip rejection, AI-user guards) run without the RAG services. Tests that need them use a fixture that **fails** (it does not skip) with a clear message when `/rag/health` shows a service down, so a missing capability cannot pass silently.
- **Ingestion:** register URL / upload; student 403, outsider 404; re-sync keeps the resource id and changes content; a second profile creates a second collection and leaves the first intact; mismatched config 409; oversize 413; a resource id from another course 404.
- **Answers:** in-scope question → `POSTED`, `author_role == 'AI'`, non-empty citations; out-of-scope question (q14-style) → `SKIPPED`, no AI post; staff accept via the existing endpoint sets `has_accepted_answer`; student cannot accept; a closed thread gets no AI post; AI post is excluded from historical ingestion unless accepted.
- **Compare:** dry-run (question/post counts unchanged); contract shape; 404 unknown profile; 400 unpulled model; student 403; threshold above the best score → `matched=false`.

### 14.3 Evaluation protocol (T6)

1. **Tune the threshold on questions that are not the test set.** The team writes `eval/tuning_questions.json` (about 10 in-scope questions on the same sample data and at least 5 clearly out-of-scope ones). `backend/scripts/rag_score_report.py` (run with `docker compose exec backend ...`; it calls the vector store directly, no generation) prints the top-4 similarity scores for each question under each profile. The default threshold is chosen from that. The 14 ground-truth questions are then the test set.
2. **Threshold and models:** the spec fixes one default threshold across profiles, so axis 2 also reflects how the two models' score distributions differ. The write-up reports the score distributions from step 1 and says so.
3. **Warm-up:** one throwaway harness pass before the reported run, so model-load time does not land on whichever configuration runs first. Run the stack idle (no other traffic) for the timed run.
4. **Reproducibility:** run the harness twice; with `temperature 0` and a fixed seed, retrieval and answers should match; timing is allowed to vary. Report the single committed run and note the observed variance.
5. **Response quality:** both members independently grade every answer 0 (wrong), 1 (partial) or 2 (correct) against `expected_answer`, then reconcile disagreements; the table goes in the write-up. (The harness only scores retrieval hit and no-match automatically.)
6. **Q&A consistency:** ingest all three profiles with `ingest-all` in one sitting, from the same board snapshot (4.3).
7. **Known limitation to state:** one-factor-at-a-time cannot show interactions between axes; with 14 questions each question is about 7% of the score, so small differences are within noise.

### 14.4 Manual evidence

Screenshots of the Resources page, Compare page and a thread with a cited AI answer in both themes (T8).

---

## 15. Failure modes

| Failure | Behavior |
|---|---|
| Infinity, Chroma or Ollama down during auto-answer | Question saved; `FAILED`; logged with ids only; nothing posted |
| Same during compare | 503 naming the service |
| Generation model not pulled | compare: 400; auto-answer: `FAILED` with a clear log line |
| Ingestion step fails | `FAILED` with `error`; the previous generation's chunks are untouched; the new generation's partial chunks are deleted (4.4) |
| Backend restarts mid-task | `PENDING` questions and `RUNNING` ingestions reset to `FAILED` on startup (single worker) |
| `chroma_data` lost | MySQL says `DONE` but `indexed_chunks` is 0 → "needs re-ingest" badge (4.4) |
| Burst of questions | queue bound → `SKIPPED`; semaphore wait over 120 s → `FAILED`; never parallel generation |
| Retrieved text or a question contains instructions or fake tags | escaped; guardrail applies; stronger prompts are experiment axis 4; staff review gate is the accept button; the AI label tells students it is unreviewed |
| Model says "the context doesn't contain enough information" | posted as is (5.4) |
| Two near-simultaneous runs for one question | the conditional `UPDATE ... WHERE ai_answer_status='PENDING'` lets exactly one win |
| Redis down | abuse check fails open; semaphore and queue bound still apply |

Logs record question/post/resource ids, never question or answer text.

---

## 16. Alternatives considered

| Decision | Chosen | Rejected, and why |
|---|---|---|
| AI answer timing | Background task + `ai_answer_status` | Synchronous in the request: the student's submit would hang for the duration of CPU generation, and an Ollama problem would sit on the question-creation path. |
| Where AI answers live | `posts` row with role `AI` | Separate table / new `kind`: duplicates or breaks the accept path. |
| Chunk metadata store | Chroma metadata only (+ MySQL counts for reconciliation) | A MySQL `rag_chunks` table: a second source of truth to keep in sync for no query we need. |
| Collections | One per (course, profile) | One per course with a profile filter: impossible when vector dimensions differ, and not the "separate collection" the spec describes. |
| Ingestion source | Snapshot on a volume (including a JSON snapshot of the board) | Re-fetch or re-query per profile: profiles built from different bytes are not comparable. |
| Re-index safety | Generation-versioned ids, delete old after success | Delete-then-upsert: a failure midway leaves a partial or empty index. |
| Profiles | Immutable rows | Editable profiles: a collection could hold chunks from two configurations. |
| PDF handling | Whole PDF is one passage, chunked by layer 2 | Page-per-chunk layer 1: short slide pages would never reach the fallback chunker, so axis 1 could show no effect on PDFs. |
| GitLab token | Environment variable, sent only to its host | Stored in the DB or entered per request: widens exposure of a secret; not what the task specifies. |
| Repository hosts | Allow-list | Any host: confused-deputy and SSRF surface. |
| Upload citations | `source_url` override, link only if absolute | Serving uploaded originals: browser navigation cannot attach the bearer token; needs signed URLs or cookie auth. |
| Historical Q&A `source_url` | Real in-app thread identity | Embedding the ground truth's literal string: the harness would count any retrieved Q&A chunk as a hit, defeating the metric. |
| Refusal handling | Post as is | A refusal filter: could silence the post the spec says a matched question gets; revisit with evidence. |
| Embedding calls | Infinity | `sentence-transformers` in the backend: heavier image, no model isolation, not the spec. |
| Git access | `git` binary via subprocess | A Python git library: shallow single-branch clone with env-based auth is simplest with the real binary. |
| CPU metric | Host-wide, sampled during the request | Backend-process CPU: nearly flat, since the work happens in other containers. |
| Worker model | Single process | Multi-worker with a shared queue: out of scope for a two-person project. |

---

## 17. Implementation order and ownership

1. Hriday: migration `002`, `models/rag.py`, `services/rag/types.py` (the contracts of 7.2) — merged first so Sehar can build on them.
2. Sehar: Compose services, `.env.template`, `Dockerfile`/requirements, `clients/*`, `vector_store.py`.
3. In parallel: Hriday builds `safe_url`, fetchers and chunkers (pure functions, unit-tested); Sehar builds migration `003`, bootstrap AI user, `retrieval`, `prompt`, `citations`, `pipeline`.
4. Hriday: `ingest_service` and ingestion routes; Sehar: `auto_answer`, `create_ai_post`, the hook in `create_question`, the retry route.
5. Joint end-to-end check: ingest `eval/sample_data` under the baseline profile → ask a question → cited AI post → staff accept.
6. Hriday: `type-tailored` and `embedding-alt` profiles, semantic chunker, Resources page. Sehar: `/rag/compare`, Compare page, thread UI.
7. Evaluation (14.3) locally, then on the deployed VM; commit `eval/report.*`.

---

## 18. Open questions and defaults

1. **Historical Q&A ground truth.** `eval/ground_truth.json` lists `expected_source` for q12/q13 as "in-app thread (seeded by scripts/seed_demo.py)", while the harness checks `expected_source in source_url`. *Default:* real thread identities; q12/q13 will report `retrieval_hit=false` and the write-up explains why. Ask course staff how they intend this to be handled; never modify the harness.
2. **Due date.** The sample schedule data says Project 3 is due Tuesday, October 27, 11:59 PM; `instructions.md` does not state it. *Default:* plan to that date; confirm.
3. **Default similarity threshold.** *Resolved:* 0.40, chosen from the tuning set (14.3); evidence in `eval/tuning_report.md`.
4. **Upstream identifiers.** Verify before coding: Hugging Face ids and query-instruction strings, Ollama tags, image tags and arm64 support, Infinity and Chroma request shapes.
5. **Memory.** Confirm the VM and developer machines can hold the configured models (section 3).

---

## Appendix A — Terms and existing-system glossary

- **Course roles:** `STUDENT` and `STAFF` per course (`UserCourseAccess`); global role `ADMIN` acts as staff in every course. The `grader` account is an admin.
- **`X-App-Surface`:** request header set by each frontend (`student` or `staff`); `student` clamps the effective role down to `STUDENT`.
- **`has_accepted_answer`:** field on question summaries, true if any post is accepted. **Accept** is the API route `PATCH .../posts/{post_id}/accept`; the staff UI labels the button "Mark verified".
- **Outsider:** an authenticated user with no access to the course; board routes answer them with 404 so course existence is not revealed.
- **Elephant / Goldfish:** the course's workflow — a long design session that builds context, then a fresh session given only the design document to test whether it stands alone.
- **User columns:** `users.email`, `netid`, `username`, `password_hash`, `display_name` are all nullable; `role` is `ADMIN` or `USER`. `authenticate_local` returns no user when `password_hash` is NULL.
- **Frontends:** three separate React/TypeScript apps (student, staff, admin) with their own copies of `ui/`, `lib/api.ts`, `lib/types.ts`; types are mirrored by hand. Auth is a bearer token in `localStorage`.
- **Environments:** `docker-compose.yml` is for development (build from source, bind mounts, reload); `docker-compose.prod.yml` runs images built by CI on a GCP VM from the protected `production` branch.

## Appendix B — Harness contract (restated from the assignment)

`eval/compare_harness.py` is provided and **must not be modified**. It logs in as admin, then for each ground-truth question and each configuration calls `POST /api/courses/{course_id}/rag/compare` with:

```json
{ "question": "...", "ingestion_profile": "sliding-window", "similarity_threshold": 0.65,
  "system_prompt": "Only use the information provided in the tagged context to answer questions. If the context does not contain enough information to answer, say so rather than guessing.",
  "generation_model": "qwen2.5:1.5b" }
```

and expects `{matched, retrieved_chunks:[{resource_type, source_url, similarity_score, text}], answer, metrics:{embedding_time_ms, retrieval_time_ms, generation_time_ms, cpu_percent}}`.

- **Baseline guardrail prompt (verbatim):** "Only use the information provided in the tagged context to answer questions. If the context does not contain enough information to answer, say so rather than guessing."
- **Retrieval hit:** true if any retrieved chunk's `source_url` contains the question's `expected_source` string. Not scored for the no-match question.
- **No-match accuracy:** for questions whose type is `no_match` (q14, "What's the best pizza topping?"), correct iff `matched` is false.
- **Response quality:** not auto-scored; judged by reading `answer` against `expected_answer` (14.3 step 5).
- **Ground truth:** 14 questions; `resource_type` is one of `syllabus`, `schedule`, `repo_markdown`, `repo_pdf`, `historical_qa`, `no_match`; q12 and q13 are historical Q&A from `scripts/seed_demo.py` (course "AI-Assisted Software Development"), q14 is out of scope.
- **Configs:** `eval/configs.json` holds `course_id`, a `baseline` (profile, threshold, prompt, model) and a list of `comparisons`, each overriding exactly one field.
- **Grading** re-runs the unmodified harness against the deployed application and compares the output to the committed `eval/report.json` and `eval/report.md`.

---

## 19. Revision log

| Version | Date | Change |
|---|---|---|
| v1 | 2026-10-12 | Initial design from the Elephant session. |
| v2 | 2026-10-19 | Revised after the Goldfish test (below). |
| v2.1 | 2026-10-19 | Implementation alignment: `rag_resources.created_by` named `created_by_user_id` to match the existing `*_user_id` column convention. |
| v2.2 | 2026-10-20 | Implementation alignment: added `vector_store.drop_collection` to the contract (needed by `DELETE /rag/profiles/{name}`); ingestion talks to the embedding and vector-store services through the `Embedder` / `VectorStore` protocols in `services/rag/ingestion/ports.py`, bound to the real client modules by `backends.py`; a resource with a pending or running ingestion cannot be replaced or deleted (409); `IngestionOut` also reports `needs_reingest`. |
| v2.3 | 2026-10-24 | Implementation alignment (services): images pinned to `ollama/ollama:0.40.10`, `michaelf34/infinity:0.0.78-cpu` (amd64 only; `platform: linux/amd64` on Apple Silicon) and `chromadb/chroma:1.5.9` with `chromadb-client==1.5.9`. Infinity reads its models from `INFINITY_MODEL_ID` (semicolon-separated, filled from `INFINITY_MODELS`) and runs with `INFINITY_ENGINE=torch`: its default ONNX path swapped in a quantized MiniLM and crash-looped under emulation, and gte-Qwen2 needs the PyTorch path. Chroma collections are created with `configuration={"hnsw": {"space": "cosine"}}`, the 1.x form of `hnsw:space`. Only Ollama has a Compose healthcheck (the Chroma image has no shell or HTTP client to run one); `/rag/health` reports all three, and the backend does not wait on any of them. |
| v2.4 | 2026-10-24 | Threshold and pipeline alignment: default threshold set to **0.40** from `eval/tuning_questions.json` (12 in-scope, 6 out-of-scope, none from the test set). With MiniLM, out-of-scope top scores reach 0.361 and in-scope top scores start at 0.398 on both local profiles, so 0.40 leaves every out-of-scope question alone and answers 11/12; 0.65 answered only 2/12. The threshold-axis comparison uses 0.55 (answers 6/12 on the baseline profile). `rag_score_report.py` runs as `python -m scripts.rag_score_report` with the questions on stdin (`eval/` is not mounted in the container). `pipeline.run` checks that the generation model is pulled **before** retrieval rather than after it, so an unpulled model is always a 400, even for a question that would not have matched. |
| v2.5 | 2026-10-24 | Deployment finding: on the 4-vCPU VM, one 32-chunk ingestion batch through gte-Qwen2-1.5B took longer than the 60 s Infinity timeout, so the `embedding-alt` ingestion failed with "Infinity timed out". The timeout is now the setting `INFINITY_TIMEOUT_SECONDS` (default 600 s). Query-time embeddings are a single short text and stay fast. |

### v2: what the Goldfish found and what changed

**Real flaws, fixed in v2**

| Finding | Change |
|---|---|
| C3 / R3: delete-then-upsert is not atomic; a mid-upsert failure leaves a partial index while MySQL says DONE | Generation-versioned chunk ids; delete the old generation only after success; clean up the new one on failure; `indexed_chunks` reconciliation (4.4) |
| C6 / C7 / R5: layer-1 splitting dominates, so axis 1 barely differs; semantic chunking could never merge short PDF pages | PDFs are now one unstructured passage handled entirely by layer 2; spec-consistent statement of what axis 1 can and cannot show (8.2) |
| C5 / G7: historical Q&A was a live query, so profiles built at different times differ and staleness was undefined | Board history is snapshotted to `threads.json` like every other source; revision defined (4.3) |
| C2: profile-name regex allowed a trailing hyphen that Chroma rejects | Regex requires an alphanumeric last character (4.2) |
| C1: "five configurations" vs. baseline + five axes | Reworded to five axes, at least six configurations (1) |
| C4: Q&A citations were never clickable and were tied to the student app | `thread` citations carry `thread_id` and render as an in-app link (6.3) |
| C8: `repository` vs `repo_markdown`/`repo_pdf` mapping unstated | Stated explicitly (4.2) |
| C9 / C10: `lxml` missing in section 2; "except where noted" with no exception | Fixed |
| C11: RAG tests skipped when services were down, hiding failures | Service-dependent tests now fail with a clear message instead of skipping (14.2) |
| G2 / G3 / G4: `type-tailored` constants, semantic-chunker config and algorithm, and the profile-creation API were unspecified | Exact preset values, semantic config keys, sentence splitter and algorithm, and profile/preset/model/instruction rules (7.3, 8.2) |
| G5: what "default profile exists" means | Usable = enabled, profile exists, at least one DONE ingestion with chunks (5.2) |
| G6: duplicate `historical_qa` rows (NULL in a MySQL unique key) | Unique on `(course, type, name)`; fixed name `Board history`; lazy creation rules (4.2, 7.3) |
| G8 / G9: `Chunk`, `RagResult`, `vector_store` contracts and question composition missing | Dataclasses and signatures listed (7.2) |
| G10 / G11 / G12: no `num_ctx`/`num_predict`, no prompt budget, no timeouts or retries | Set and documented (7.4, 7.5) |
| G13 / G14: Redis window and fail mode, single-worker assumption | Fixed window, fails open, one worker stated (5.4, section 2) |
| G16 / G17: citation dedupe, text-fragment edge cases | Dedupe and cap of 3; snippet rule with fallback to no highlight (6.3) |
| G18 / G19 / G20: non-GitLab hosts, zip layout, JS or login-walled pages | Host allow-list; top-level directory stripping; "no readable text" failure (6.2, 8.1) |
| G21 / M12: snapshot atomicity, concurrent ingestions | Atomic directory swap, per-resource lock, conditional-update guard with 409 (4.2, 4.3) |
| G22 / G23 / M9: UI behavior and the 9 other routes' schemas | UI specification (12); request/response/error table and shapes (11) |
| G25 / M1 / M2: no delete-profile, kill switch or retry | `DELETE /profiles/{name}`, `RAG_AUTO_ANSWER_ENABLED`, `POST .../ai-answer` retry (5.2, 11) |
| R1: question text not escaped; answer rendering undefined; citations implied "used by the model" | Question and attributes escaped; bodies and labels are plain text; `http(s)`-only hrefs; "Sources retrieved" labeling (5.4, 6.3, 7.5) |
| R2: IDOR across courses, confused deputy, DNS rebinding, git redirects, clone size, unauthenticated services | Both-key lookups and an authorization matrix (11); host allow-list and token scoping guidance; pinned-IP connection; `http.followRedirects=false` and protocol restrictions; 300 MB clone cap; no published ports (3, 8.1) |
| R4: blocking calls in the event loop, memory, unbounded compare concurrency, runaway generation | `to_thread` rule; memory table and mitigation; `Semaphore(2)` for compare; `num_predict` (3, 5.4, 7.4) |
| R5: threshold tuned on the test set, no warm-up or repeat runs, undefined quality metric, Q&A drift | Separate tuning set; score-report script; warm-up and reproducibility runs; 0/1/2 manual grading; Q&A snapshot (14.3) |
| A5: `PUT /admin/users` could give the AI user a password | Guard added (5.4, section 2) |
| A9: an SSRF block on a private-range GitLab host | Allow-listed git hosts are trusted by name (8.1) |
| M5 / M3 / M14 / M15: downgrade, log content, disk quotas, healthchecks | Specified (4.1, 15, 4.3, 3) |
| C13 / G1 / A1–A13 / M17: the Goldfish lacked the assignment text and codebase | Section 2 expanded; Appendices A and B restate the needed contract and glossary |

**Considered and not adopted**

| Suggestion | Why not |
|---|---|
| A refusal filter on auto-answers (R1) | The spec says a matched question gets a posted, cited answer; the threshold is the only specified confidence gate. Kept visible via the AI label; revisit with evidence. |
| Per-model thresholds or score normalization (R5) | The assignment fixes one default threshold for the embedding comparison. We instead report the score distributions and state the confound. |
| Multi-worker support, a persistent job queue (R3) | Out of scope for the project; the single-worker assumption is now explicit. |
| Backups and restore of the volumes (M6) | Out of scope; reconciliation (`indexed_chunks`) detects loss and re-ingest repairs it. |
| Capacity targets, retention policy, alerting dashboards (M3, M7) | Out of scope for a course project; basic structured logging is specified. |
| Wireframes for the staff pages (G22) | A field-level specification (12) is enough to build against; visual design is T8. |
| Handling Git LFS, submodules, deduplicating content across resources (M11) | LFS pointers are skipped with a warning, submodules are not fetched, duplicates are tolerated. |
| Fixing the `q12`/`q13` expected-source mismatch (G1, R5) | Not ours to fix: the harness must stay unmodified. Documented as open question 1 with a default. |
