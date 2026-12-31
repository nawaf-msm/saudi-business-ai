# Showcase route fix

Problem: `/showcase.html` returned FastAPI 404 on the live site. The merged
documentation did not leave a `public/` directory in the repository root
listing, and FastAPI had no `/showcase.html` route, while `vercel.json`
rewrites every path to `/api/index`.

Fix (minimal, no other routing change):
- Added `public/showcase.html` (project showcase page).
- Added `GET /showcase.html` in `app.py` serving that file.
- `vercel.json`: kept the catch-all rewrite to `/api/index` unchanged and
  added `includeFiles: public/showcase.html` to the `api/index.py`
  function so the file is bundled into the serverless function.

Tests: `tests/test_showcase_route.py` (3 tests: showcase 200 + content,
`/` and `/api/health` still 200, vercel config). Full suite: 230 passed.

Upload set: `app.py`, `vercel.json`, `public/showcase.html`,
`tests/test_showcase_route.py`, `SHOWCASE-ROUTE-FIX.md`.
After deploy verify: `/showcase.html`, `/`, `/api/health`, prices.
