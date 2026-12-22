# `frontend/student/`

The student-facing React app: browse and search the board, ask questions, read threads and post answers or follow-ups. Stack: React 18, TypeScript, Vite, React Router 6, Tailwind CSS 3, `lucide-react` icons. There are no tests in this app; `npm run build` runs `tsc -b`, and CI runs `tsc --noEmit`.

## Running

| Command (from the repo root) | Effect |
|---|---|
| `npm run dev:student` | Vite dev server on port 5173; proxies `/api` to the backend on `localhost:8000` |
| `npm run build` | Type-checks and builds all three apps; this app builds with base path `/student/` into `dist/`, which Nginx serves at `/student/` |

In dev the app is served at `/`; in production builds it is served under `/student/`. `BrowserRouter` uses `import.meta.env.BASE_URL` as its `basename`, so routes work in both.

## Structure

```
src/
├── main.tsx                  React entry point
├── App.tsx                   Router, auth guard, page layout
├── index.css                 Tailwind directives and the dark body background
├── lib/
│   ├── api.ts                fetch wrapper for /api
│   ├── CourseContext.tsx     Course list and selected course
│   ├── types.ts              TypeScript mirrors of the API schemas
│   └── utils.ts              cn() class-name helper
├── components/ui/            Small presentational components
│   └── badge, button, card, input, textarea
└── pages/
    ├── LoginPage.tsx
    ├── QuestionsPage.tsx
    ├── AskQuestionPage.tsx
    └── QuestionDetailPage.tsx
```

## `lib/`

- **`api.ts`** exposes `api.get/post/put/patch/delete`. Every request sends `Content-Type: application/json`, `X-App-Surface: student` and the bearer token from `localStorage["token"]`. On a non-2xx response it throws an `Error` whose message is the body's `message` field, or `HTTP <status>`. The `student` surface header makes the backend treat the caller as a student even if their account is staff or admin (see `backend/app/common/README.md`).
- **`CourseContext.tsx`** holds the courses the user can access (`GET /courses/mine`) and the selected `courseId`, persisted in `localStorage["course_id"]`. `refresh()` must be called after login and logout because the provider stays mounted across those navigations. If the stored course is no longer available it falls back to the first one.
- **`types.ts`** hand-written interfaces matching `backend/app/schemas/qa.py` (`MyCourse`, `Category`, `QuestionSummary`, `QuestionDetail`, `Post`, `AuthorSummary`). They are not generated, so schema changes must be mirrored by hand. `Post.author_role` is currently `'STUDENT' | 'STAFF'`.

## `App.tsx` — routing and layout

`CourseProvider` wraps the routes. Routes:

| Path | Page | Notes |
|---|---|---|
| `/login` | `LoginPage` | public |
| `/questions` | `QuestionsPage` | inside `RequireAuth` and `Layout` |
| `/questions/new` | `AskQuestionPage` | same |
| `/questions/:questionId` | `QuestionDetailPage` | same |
| `*` | redirect to `/questions` | |

`RequireAuth` only checks that a token exists in `localStorage`; the server enforces validity. `Layout` renders the header (course name, a course selector when the user has more than one course, logout) and an `<Outlet />`. Logout removes the token, calls `refresh()` to clear course state and navigates to `/login`.

## Pages

- **`LoginPage`**: username and password sign-in (`POST /auth/login`), plus a development-only netid box that calls `/auth/login` with `{netid}` and then `/auth/exchange-temp`. Both store the access token and call `refresh()`.
- **`QuestionsPage`**: search box, category filter and open/closed filter; refetches `GET /courses/{id}/questions` with the matching query parameters whenever one changes. Each row shows title, a green check when `has_accepted_answer`, author, reply count, status and category badges.
- **`AskQuestionPage`**: title, body and category chips. Requires at least one category. Posts to `/courses/{id}/questions` and navigates to the new thread. If the course has no categories it tells the student to ask staff.
- **`QuestionDetailPage`**: loads the thread, shows the question and each post with an author-role badge (`Course Staff` or `Student`), a kind badge (`Answer` or `Follow-up`), and a "Verified by staff" marker on the accepted post (accepted posts also get a green border). Open threads show a post form with an Answer/Follow-up toggle (default Follow-up). The page replaces its state with the `QuestionDetail` the backend returns. Closed threads show a notice instead of the form. Students cannot accept or close; those controls exist only in the staff app.

## `components/ui/`

Shared building blocks written in the shadcn style: `Button` (variants `default`, `outline`, `ghost`, `destructive`; sizes `sm`, `md`, `lg`), `Card` / `CardHeader` / `CardContent`, `Badge` (`default`, `success`, `warning`, `outline`), `Input`, `Textarea`. They merge classes with `cn()` (`clsx` + `tailwind-merge`).

## Styling today

Styling is plain Tailwind palette utilities (`slate-*`, `indigo-*`, `emerald-*`, `red-*`) used directly in components and pages, over a hard-coded dark background in `index.css`. `tailwind.config.ts` has no custom colors and there is no theme switching. There is no semantic token layer yet.

## Notes for future changes

- The staff and admin apps are separate packages with their own copies of `ui/`, `lib/api.ts`, `utils.ts` and Tailwind config. This app and the staff app have near-identical `LoginPage`, `QuestionsPage`, `AskQuestionPage`, `CourseContext` and `types.ts`; a change here usually has a counterpart there.
- Auth is a bearer token in `localStorage`, attached by `api.ts`; it is not read from the cookie the backend also accepts.
