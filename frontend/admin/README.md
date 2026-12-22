# `frontend/admin/`

The admin React app: create and edit courses, import rosters and staff lists, manage user accounts, and grant or revoke per-course access. It does not touch the Q&A board itself. Stack: React 18, TypeScript, Vite, React Router 6, Tailwind CSS 3, `lucide-react` icons. No tests; `npm run build` runs `tsc -b`, and CI runs `tsc --noEmit`.

## Running

| Command (from the repo root) | Effect |
|---|---|
| `npm run dev:admin` | Vite dev server (usually port 5175); proxies `/api` to the backend on `localhost:8000` |
| `npm run build` | Builds all three apps; this one builds with base path `/admin/` into `dist/`, served by Nginx at `/admin/` |

## Structure

```
src/
├── main.tsx                 React entry point
├── App.tsx                  Router, auth guard, sidebar layout with nav and theme toggle
├── index.css                Tailwind directives and the light/dark colour tokens
├── lib/
│   ├── api.ts               fetch wrapper for /api, plus postForm() for CSV uploads
│   ├── theme.ts / useTheme.ts   Theme resolution, persistence and the React hook
│   └── utils.ts             cn() class-name helper
├── components/
│   ├── ThemeToggle.tsx
│   └── ui/                  badge, button, card, input, textarea
└── pages/
    ├── LoginPage.tsx
    ├── CoursesPage.tsx
    ├── RosterPage.tsx
    ├── UsersPage.tsx
    └── UserDetailPage.tsx
```

There is no `CourseContext` and no `types.ts`: admin pages are not scoped to one selected course, and each page declares the small interfaces it needs inline.

## `lib/api.ts`

`api.get/post/put/patch/delete` send JSON with the bearer token from `localStorage["token"]`. `api.postForm(path, form)` sends a multipart body for the CSV uploads. Unlike the student and staff apps it sends no `X-App-Surface` header: every admin route is guarded by `require_admin` (global `ADMIN` role) on the backend, so the app needs no role clamping.

## Routing (`App.tsx`)

| Path | Page | Backend calls |
|---|---|---|
| `/login` | `LoginPage` | `POST /auth/login` with username and password (no netid login here) |
| `/courses` | `CoursesPage` | `GET/POST /admin/courses`, `PUT /admin/courses/{id}` (inline edit of name and semester) |
| `/courses/:courseId/roster` | `RosterPage` | `GET /admin/courses/{id}/roster` and `/staff`; CSV uploads to `POST .../roster` and `POST .../staff`; `PATCH .../roster/{roster_id}` to activate or deactivate a student |
| `/users` | `UsersPage` | `GET/POST /admin/users` (create a local account with username, password and role) |
| `/users/:userId` | `UserDetailPage` | `GET /admin/users/{id}`, `POST .../course-access` (grant or change role), `DELETE .../course-access/{course_id}` |
| `*` | redirect to `/courses` | |

`RequireAdmin` only checks that a token exists. A signed-in non-admin sees every request fail with 403, because the backend enforces the role.

## Behaviour worth knowing

- **Roster vs. staff upload.** A roster upload (Canvas gradebook CSV) only records expected students; their `STUDENT` access appears when they next log in. A staff upload (`netid,full_name,email`) creates accounts and grants `STAFF` immediately. `RosterPage` shows the summary each upload returns (roster: imported / updated / deactivated; staff: accounts created / access granted / already staff; plus per-row errors). Re-uploading a roster deactivates students no longer in the file.
- **Admins are staff everywhere.** Granting an admin course access is unnecessary; the backend treats a global `ADMIN` as `STAFF` in every course.
- **The `grader` account** is created by backend startup from `GRADER_PASSWORD_HASH` and appears in the users list. Leave it alone: course staff use it to grade the deployment.

## Styling

Same token system as the other apps: CSS variables in `index.css` for light and dark, mapped to semantic Tailwind colours in `tailwind.config.ts`, which replaces the default palette. The theme follows the OS until the toggle is used; the choice is stored in `localStorage["qna-theme"]`, shared with the student and staff apps.
