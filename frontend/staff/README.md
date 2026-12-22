# `frontend/staff/`

The course-staff React app: everything students can do (browse, search, ask, post), plus managing categories, verifying ("accepting") answers, closing and reopening threads, and registering course material for the RAG pipeline. Stack: React 18, TypeScript, Vite, React Router 6, Tailwind CSS 3, `lucide-react` icons. No tests; `npm run build` runs `tsc -b`, and CI runs `tsc --noEmit`.

## Running

| Command (from the repo root) | Effect |
|---|---|
| `npm run dev:staff` | Vite dev server (usually port 5174); proxies `/api` to the backend on `localhost:8000` |
| `npm run build` | Builds all three apps; this one builds with base path `/staff/` into `dist/`, which Nginx serves at `/staff/` |

`BrowserRouter` uses `import.meta.env.BASE_URL` as its `basename`, so the same routes work at `/` in dev and under `/staff/` in production.

## Structure

```
src/
├── main.tsx                 React entry point
├── App.tsx                  Router, auth guard, sidebar layout with nav and theme toggle
├── index.css                Tailwind directives and the light/dark colour tokens (CSS variables)
├── lib/
│   ├── api.ts               fetch wrapper for /api (JSON and multipart uploads)
│   ├── CourseContext.tsx    Course list and selected course
│   ├── types.ts             TypeScript mirrors of the API schemas (board + RAG ingestion)
│   ├── theme.ts / useTheme.ts   Theme resolution, persistence and the React hook
│   └── utils.ts             cn() class-name helper
├── components/
│   ├── ThemeToggle.tsx      Sun/moon button
│   └── ui/                  badge, button, card, input, select, textarea
└── pages/
    ├── LoginPage.tsx
    ├── QuestionsPage.tsx
    ├── AskQuestionPage.tsx
    ├── QuestionDetailPage.tsx
    ├── CategoriesPage.tsx
    └── ResourcesPage.tsx
```

## `lib/`

- **`api.ts`**: `api.get/post/put/patch/delete` send JSON; `api.upload(path, form, method)` sends a `FormData` body and lets the browser set the multipart boundary. Every request carries `X-App-Surface: staff` and the bearer token from `localStorage["token"]`. Errors become an `Error` whose message is the backend's `message`, or for a 422 the first validation problem (`field: msg`). The surface header never grants anything: the backend resolves the caller's real course role and only ever clamps it down (a staff member using the *student* app is treated as a student).
- **`CourseContext.tsx`**: same as the student app: `GET /courses/mine`, selected course in `localStorage["course_id"]`, `refresh()` after login/logout. Admins see every course as `STAFF`.
- **`types.ts`**: hand-written mirrors of `backend/app/schemas/qa.py` and `schemas/rag_ingestion.py` (`RagResource`, `IngestionStatus`, `RagProfile`, `IngestRequest`). Not generated: a schema change must be copied here by hand.
- **`theme.ts` / `useTheme.ts`**: the theme is `light` or `dark`. With no saved choice it follows `prefers-color-scheme`; the toggle writes `localStorage["qna-theme"]` and sets `<html data-theme>`. The key is shared by all three apps (same origin), and the hook listens for `storage` events so a change in another tab applies here.

## Routing and layout (`App.tsx`)

| Path | Page |
|---|---|
| `/login` | `LoginPage` (public) |
| `/questions` | `QuestionsPage` |
| `/questions/new` | `AskQuestionPage` |
| `/questions/:questionId` | `QuestionDetailPage` |
| `/categories` | `CategoriesPage` |
| `/resources` | `ResourcesPage` |
| `*` | redirect to `/questions` |

`RequireAuth` only checks that a token exists; the backend rejects a non-staff caller on staff routes (403) and a non-member (404). The layout has a sidebar with the course selector, nav links, theme toggle and logout.

## Pages

- **`LoginPage`, `QuestionsPage`, `AskQuestionPage`**: near-copies of the student app's pages (search, category and status filters; ask with at least one category).
- **`QuestionDetailPage`**: the thread, plus the staff controls: a **Close thread / Reopen** button (`POST .../close` or `/reopen`) and, on every `ANSWER` post, a **Mark verified / Verified** toggle (`PATCH .../posts/{id}/accept`). The backend enforces one accepted answer per question, so verifying one un-verifies the previous. Posts show the author, a `Course Staff` / `Student` badge from `author_role`, and the kind. Every mutation returns the full `QuestionDetail`, which replaces the page state.
- **`CategoriesPage`**: list, create and delete the course's categories.
- **`ResourcesPage`**: the RAG ingestion UI (T4). Register a syllabus/schedule/repository by URL, or upload a file or zip with an optional "source URL" the citation should point to; one row per resource with a chip per profile (status, chunk count, stale / needs re-ingest badges); actions to ingest into a profile (new names need a preset), re-sync (refetch the source), replace an upload, delete; a profiles panel; and an "ingest all" form. It polls every 3 s while any ingestion is `PENDING` or `RUNNING`.

## Styling

All colours come from semantic tokens: CSS variables in `index.css` (one set for light, one for dark) exposed as Tailwind colours in `tailwind.config.ts` (`canvas`, `surface`, `line`, `fg`, `accent`, `success`, `warning`, `danger`, `ring`). The config *replaces* Tailwind's default palette, so a raw utility such as `text-slate-100` compiles to nothing; new UI must use the token classes.

## Notes for changes

- The student and admin apps are separate packages with their own copies of `ui/`, `api.ts`, `types.ts` and the Tailwind config. Board pages here have student-app counterparts; a change to thread rendering usually needs both.
- Post bodies are rendered as plain text (`whitespace-pre-wrap`), never as HTML.
