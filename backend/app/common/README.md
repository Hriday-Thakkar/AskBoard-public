# `backend/app/common/`

Cross-cutting helpers that every router and service leans on: request authentication and course-scoped authorization, the application's error types, rate limiting, upload size capping and log configuration. Nothing here owns business logic or touches a specific table beyond looking up the caller.

## Files

| File | What it does |
|---|---|
| `dependencies.py` | FastAPI dependencies for auth and course access (see below). |
| `exceptions.py` | `QnaError` hierarchy and the global exception handlers. |
| `rate_limit.py` | The shared `slowapi` `Limiter` instance. |
| `uploads.py` | `read_upload_capped()` for size-bounded file uploads. |
| `logging.py` | `configure_logging()` for `structlog` and stdlib logging. |

## `dependencies.py` — who is calling, and what may they do

The dependencies chain together; routers declare the strongest one they need.

```
_token_from_request ─► get_current_user ─► require_admin
                              │
                              └────────────► require_course_member ─► require_course_staff
```

- **`_token_from_request`** reads the JWT from the `Authorization: Bearer` header, falling back to an `access_token` cookie.
- **`get_current_user`** decodes the token (`services.auth_service.decode_token`), accepts only `token_type` `access` or `temp`, and loads the `User`. Missing or bad tokens raise `UnauthorizedError` (401).
- **`require_admin`** requires `user.role == "ADMIN"` (global role), else 403.
- **`get_refresh_token`** pulls the `refresh_token` cookie for `/auth/refresh`.
- **`require_course_member`** resolves the caller's role *in the course named by the `course_id` path parameter* and returns a `CourseMember(user, course_role)`:
  - A global `ADMIN` is treated as `STAFF` in every course.
  - Anyone else needs a `UserCourseAccess` row for that course. No row means a 404 ("Course N not found"), so a non-member cannot tell whether a course exists.
  - The `X-App-Surface` request header can only *lower* the role: if it is `student`, the effective role is clamped to `STUDENT` even for staff and admins. It can never raise a role. The student app always sends `student`; the staff app sends `staff`.
- **`require_course_staff`** wraps `require_course_member` and requires the effective role to be `STAFF`, else 403.

`CourseMember.course_role` is what gets snapshotted into `Post.author_role` when someone posts.

## `exceptions.py` — error shape

`QnaError(code, message, status_code)` is the base. Subclasses: `NotFoundError` (404), `ForbiddenError` (403), `UnauthorizedError` (401), `ConflictError` (409), `PayloadTooLargeError` (413). Services raise these; they never build HTTP responses.

`register_exception_handlers(app)` (called in `main.py`) installs three handlers:

| Handler | Response body |
|---|---|
| `QnaError` | `{"error": <CODE>, "message": <text>}` with the error's status |
| `RequestValidationError` | `{"error": "VALIDATION_ERROR", "detail": [...]}` with 422 |
| any other `Exception` | `{"error": "INTERNAL_ERROR", "message": "An unexpected error occurred"}` with 500 |

The frontends read `message` from error bodies, so a 422 shows up in the UI as a bare `HTTP 422` (validation errors carry `detail`, not `message`).

## `rate_limit.py`

A single `limiter = Limiter(key_func=_rate_limit_key)`. In development the key is a fresh UUID per request, so limits never fire locally (all traffic shares one Docker IP). Elsewhere the key is the client IP. `main.py` attaches the limiter and `SlowAPIMiddleware`; individual routes opt in with `@limiter.limit(...)` (currently `/auth/login` at 5 per 15 minutes and `/auth/exchange-temp` at 10 per minute).

## `uploads.py`

`read_upload_capped(file, max_bytes=2 MB)` reads an `UploadFile` in 64 KB chunks and raises `PayloadTooLargeError` once the running total passes the cap. It never trusts `Content-Length`. The 2 MB default suits CSV rosters; larger uploads must pass a bigger `max_bytes` explicitly (and nginx separately allows 50 MB request bodies).

## `logging.py`

`configure_logging()` sets up `structlog`: console rendering and DEBUG level in development, JSON rendering and INFO level otherwise (with `uvicorn.access` quieted to WARNING). Called once at import time in `main.py`.

## Who uses this

- Every router imports `Depends(...)` objects from `dependencies.py` (`routers/qa.py` uses `require_course_member` and `require_course_staff`; `routers/admin.py` uses `require_admin`; `routers/auth.py` uses `_token_from_request`, `get_refresh_token`, `limiter`).
- Services import the exception classes.
- `main.py` wires up the handlers, limiter and logging.
