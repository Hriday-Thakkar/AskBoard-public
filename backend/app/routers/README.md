# `backend/app/routers/`

The HTTP layer. Each file defines a FastAPI `APIRouter`; `main.py` mounts all four under the `/api` prefix. Handlers are thin: they declare the access dependency, validate input through a schema, call a service (or run a small query), and return. Business rules live in `services/`.

## Routers

| File | Prefix | Guard | Purpose |
|---|---|---|---|
| `health.py` | `/api` | none | `GET /health` returns `{"status": "ok"}` |
| `auth.py` | `/api/auth` | mixed | Login, SSO callback, token exchange and refresh, logout |
| `admin.py` | `/api/admin` | `require_admin` (global ADMIN) | Courses, roster, staff import, users, course access |
| `qa.py` | `/api` | `require_course_member` / `require_course_staff` | The board: categories, questions, posts, accept, close/reopen |

Guards come from `common/dependencies.py`; see `common/README.md`.

## `auth.py`

| Endpoint | Behavior |
|---|---|
| `POST /auth/login` | Rate-limited to 5 per 15 minutes. Username + password returns an access token and sets an HttpOnly `refresh_token` cookie scoped to `/api/auth`. In development only, `{netid}` returns a `temp_token` instead. |
| `GET /auth/oauth2-callback` | Campus-SSO landing endpoint behind an OAuth2 proxy. Refuses everything unless `OAUTH2_PROXY_SHARED_SECRET` is set and the `X-Proxy-Shared-Secret` header matches (constant-time compare). Creates or finds the user from `X-Auth-Request-User` and redirects to an allow-listed login page with a temp token in the URL fragment. |
| `POST /auth/exchange-temp` | Rate-limited to 10 per minute. Swaps a `temp` token for an access token plus refresh cookie. |
| `POST /auth/refresh` | Reads the refresh cookie, issues a new access token and rotates the cookie. |
| `POST /auth/logout` | Clears the refresh cookie. |

## `admin.py`

All endpoints require a global ADMIN. Groups:

- **Courses:** `GET/POST /admin/courses`, `GET/PUT /admin/courses/{id}`
- **Roster:** `GET/POST /admin/courses/{id}/roster` (Canvas CSV upload), `POST .../roster/import` (JSON rows), `PATCH .../roster/{roster_id}`. Roster rows only record who is expected; access is granted when a listed netid next logs in.
- **Staff:** `GET/POST /admin/courses/{id}/staff` (CSV of `netid,full_name,email`). This takes effect immediately.
- **Users:** `GET/POST /admin/users`, `GET/PUT/DELETE /admin/users/{id}`. Admin accounts cannot be deleted.
- **Course access:** `POST /admin/users/{id}/course-access` (grant or change role) and `DELETE /admin/users/{id}/course-access/{course_id}`.

CSV uploads go through `common/uploads.read_upload_capped`.

## `qa.py`

All paths are under `/api/courses/{course_id}`, except the course picker.

| Endpoint | Guard | Notes |
|---|---|---|
| `GET /courses/mine` | any user | Courses the caller can access. Admins see every course, as `STAFF`. |
| `GET/POST .../categories` | member / staff | List, create |
| `PATCH/DELETE .../categories/{id}` | staff | |
| `GET .../questions` | member | Filters: `category_id`, `status` (`OPEN`/`CLOSED`), `q` keyword over title and body |
| `POST .../questions` | member | Needs at least one category id that belongs to the course |
| `GET .../questions/{id}` | member | Full thread |
| `POST .../questions/{id}/posts` | member | `kind` is `ANSWER` or `FOLLOWUP`; stores `member.course_role` as `author_role`; 409 if the thread is closed |
| `PATCH .../questions/{id}/posts/{post_id}/accept` | staff | Sets or clears acceptance on an `ANSWER`; at most one accepted post per question; 409 for a `FOLLOWUP` |
| `POST .../questions/{id}/close` and `/reopen` | staff | 409 if already in that state |

The question and post mutation handlers return the whole updated `QuestionDetail`, so the frontends replace their local state with the response.

## Patterns worth knowing

- **Session and commits:** `get_db` (in `database.py`) commits when a request finishes without error and rolls back on an exception. Many handlers also call `await db.commit()` explicitly before building the response; handlers that don't (for example `update_course`, `update_category`, `grant_course_access`) still persist through `get_db`'s commit.
- **Errors:** services raise `QnaError` subclasses and the global handlers format them. Routers don't build error responses.
- **Cross-course safety:** service lookups always filter by both `course_id` and the object id, so a question id from another course returns 404.
- **Where new routes plug in:** a new router file must be imported and mounted in `main.py` with `app.include_router(..., prefix="/api")`.
