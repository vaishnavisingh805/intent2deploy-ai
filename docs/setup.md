# Setup

## Prerequisites

- Python 3.11+
- Node.js 20+ / npm
- Docker + Docker Compose (optional, for the containerized path)
- Git

No LLM API key is required to run the full application: `LLM_MODE=mock`
(the default) uses a deterministic, retrieval-grounded local provider.

## Option A — Docker Compose (Local Dockerized Prototype)

```bash
cp .env.example .env
docker compose up --build
```

- Backend: http://localhost:8000 (API docs at `/docs`, health at `/api/health`)
- Frontend: http://localhost:5173

This is a local prototype — no CI/CD, no cloud deployment. `docker compose
up --build` starts two containers: `backend` (FastAPI/Uvicorn, health-checked
on `/api/health`) and `frontend` (a production Vite build served statically),
with `frontend` waiting for `backend` to report healthy before starting.

Persisted in the named volume `i2d_data` across restarts and rebuilds: the
SQLite database, ChromaDB index, sandboxed workspaces, and any GitHub
repositories cloned via `POST /api/repositories/clone`. The
`demo-repository/` folder is bind-mounted read/write from the host so it
stays available without rebuilding the image.

- Stop: `docker compose down`
- Rebuild after a code change: `docker compose up --build`
- Remove containers **and** local persisted data: `docker compose down -v`

## Option B — Local (no Docker)

```bash
./scripts/setup_demo.sh
```

or manually:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
pip install -r demo-repository/requirements.txt
cp .env.example .env

cd backend && uvicorn app.main:app --reload --port 8000   # terminal 1

cd frontend && npm install && npm run dev                  # terminal 2
```

Open http://localhost:5173.

## Enabling a live LLM provider

Edit `.env`:

```env
LLM_MODE=live
LLM_PROVIDER=anthropic
MODEL_NAME=claude-sonnet-5
ANTHROPIC_API_KEY=sk-ant-...
```

or for OpenAI:

```env
LLM_MODE=live
LLM_PROVIDER=openai
MODEL_NAME=gpt-4o-mini
OPENAI_API_KEY=sk-...
```

## Enabling GitHub integration (optional)

```env
GITHUB_TOKEN=ghp_...
GITHUB_OWNER=your-github-username
GITHUB_REPO=your-repo-name
```

Without these set, the Push/PR/CI-status actions return a clear
"GitHub integration is unavailable" error rather than failing silently
or fabricating a result — local validation continues to work.

## Running the benchmark

```bash
source .venv/bin/activate
python scripts/run_evaluation.py
```

Results are written to `evaluation/results/run_<timestamp>.json` and a
matching `_summary.md`.

## Running the backend test suite

```bash
cd backend
pytest -q
ruff check app prompts
```

## Running the frontend checks

```bash
cd frontend
npm run lint     # oxlint
npm run build    # tsc -b (type-check) + vite build (production bundle)
```

`npm run build` type-checks the whole `src/` tree before bundling, so a
type error anywhere fails the build, not just `vite build`'s own
transform step — this is the same command CI and a new clone should use,
not `vite build` run directly.

## Troubleshooting

- **`ModuleNotFoundError` for `coverage`, `mypy`, or `hypothesis` when
  running the backend test suite or the evaluation runner.** These are
  declared in `backend/requirements.txt` but only installed into whichever
  virtualenv you last ran `pip install -r backend/requirements.txt` in. If
  you created more than one `.venv` (e.g. one at the repo root from
  `setup_demo.sh`, another under `backend/`), re-run `pip install -r
  backend/requirements.txt` inside the one you actually activate before
  starting `uvicorn` or `pytest` — the sandbox resolves `python3` to
  whichever interpreter started the backend process, not a fixed path.
- **`mypy ...` or `coverage ...` command not found inside a workflow's
  `type_check`/Test Trust stage, visible in the pipeline/report UI.** Same
  cause as above: the live backend process's own virtualenv is missing
  the tool. Stop the backend, `pip install -r backend/requirements.txt`
  into the venv you are about to activate, then restart `uvicorn` from
  that same venv.
- **`npm run build` fails with TypeScript errors you didn't introduce.**
  Check `git status` / file timestamps on the failing file first — this
  repository carries pre-existing, intentionally untouched work-in-progress
  (`InsightsDashboard.tsx`, `StageDetail.tsx`, `StageHoverCard.tsx`, and a
  few related files) that is excluded from the type-check in
  `frontend/tsconfig.app.json` precisely because it is not wired into any
  route and not part of the shipped app; a new, unrelated error elsewhere
  is a real regression and should be fixed.
- **The frontend loads but every page shows a failed-fetch / network
  error.** The backend isn't running, or `VITE_API_BASE_URL` (see
  `frontend/.env.example`) doesn't point at it. Confirm with `curl
  http://127.0.0.1:8000/api/health`.
- **A workflow gets stuck in `VALIDATING` for a long time.** This is
  usually mutation testing or a chaos experiment actually running (both
  have real, bounded timeouts — see `docs/production-engineering-transformation.md`),
  not a hang; poll `GET /api/workflows/{id}` for its current `state`
  rather than assuming failure.
- **Docker-related stages (`docker_build`, `artifact_verification`) show
  `skipped`.** Expected when no Docker daemon is reachable from this
  machine — this is reported honestly as skipped, never as a fabricated
  pass; install/start Docker Desktop (or an equivalent) to exercise them.
