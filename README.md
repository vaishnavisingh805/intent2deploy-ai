# Intent2Deploy AI

**From Developer Intent to Verified, Delivery-Ready Software Change**

A course project (CSE 4011 — Intelligent Developer Tools and AI DevOps
Workflows) that turns a natural-language developer intent into a
validated, multi-stage, human-supervised AI software delivery workflow:

```
Intent → Repository Indexing/RAG → LLM Plan → Human Approval →
Code Change Proposal → Human Approval → Test Generation →
Sandboxed Validation (syntax/lint/type-check/tests/build) →
Independent Test Trust Verification (coverage, mutation, regression,
property tests) → Chaos Engineering (real fault injection) →
Failure Diagnosis/Bounded Repair → Production Readiness →
CI/CD Delivery Gate → Human-Approved Commit/Push → Final Report
```

## Problem

AI coding assistants typically automate one slice of the developer
workflow (autocomplete, or a single generated function) without a
coordinated, auditable pipeline spanning retrieval, planning, code
generation, testing, independent verification, and delivery — and
without a clear model of when a human needs to look at the output
before it goes anywhere real. A deeper problem sits underneath that:
when the same model writes both the implementation and its tests, a
green test suite can mean nothing more than "the tests agree with the
bug." Passing tests alone are not evidence of correctness.

## Solution

Intent2Deploy AI is not "an AI that writes code." It is an **AI-
orchestrated software delivery workflow**: intent understanding +
repository intelligence (RAG) + prompt-engineered LLM planning +
structured code generation + AI-assisted testing + sandboxed validation
+ **independent, evidence-based verification of that testing** +
**real chaos-engineering experiments** + bounded failure recovery +
**CI/CD pipeline stages, build artifacts, and a delivery gate** + human
oversight at every consequential step + measurement — coordinated by an
explicit workflow state machine. See `docs/architecture.md` and
`docs/FINAL_PROJECT_REPORT.md` for the full design and results.

## Key features

- **Real hybrid RAG**: code-aware chunking (AST for Python), semantic +
  BM25 + path + symbol retrieval, with an explainable "why this file"
  reason for every result. `docs/rag.md`
- **Structured, evidence-grounded LLM planning**: the plan can only
  reference files that were actually retrieved.
- **Diff-based code generation**: never "rewrite the repo" — structured,
  file-scoped unified diffs, safety-limited (max files/lines changed),
  shown to a human before anything touches disk.
- **Mandatory human approval checkpoints** at every consequential step:
  Plan, Diff, Commit, and any externally-visible action (push, PR) — the
  system never bypasses or silently satisfies one of these.
- **Sandboxed validation**: isolated per-workflow workspace, allowlisted
  commands only — syntax, lint, type-check, unit tests, coverage,
  security scan, Docker build, and artifact re-verification.
- **Test Trust Engine**: an evidence-based gate that does not just read
  "tests passed." It measures changed-line/branch coverage, runs real
  AST-based mutation testing (are injected defects actually detected?),
  classifies per-test regressions against a real baseline run,
  generates Hypothesis property tests, and runs deterministic
  test-quality checks (no assertion, tautological assertion, mocking
  the code under test) — then combines all of it into a PASS/WARN/BLOCK
  decision with every metric's formula, source, and availability shown,
  never a single opaque confidence score. `docs/production-engineering-transformation.md`
- **Chaos Engineering**: real, safely-scoped fault injection (process
  kill, burst load, dependency unavailability/latency) against a
  running instance of the workflow's own change, with baseline/fault/
  recovery HTTP measurements — not a static pattern scan. Production is
  unconditionally excluded from the safety envelope.
- **CI/CD delivery pipeline**: dependency install, static analysis,
  type-check, tests+coverage, security scan, Docker build, and
  independent artifact re-verification (`docker inspect`, never a
  placeholder digest), feeding a 5-state delivery gate
  (READY / READY_WITH_WARNINGS / BLOCKED / INCONCLUSIVE / NOT_RUN) that
  wraps — never duplicates — the production-readiness assessment.
  `docs/cicd-production-delivery-engineering.md`
- **Environment configuration validation**: per-environment, read-only
  checks; production is unconditionally blocked from this build, and a
  missing live-mode credential is reported as `NOT_CONFIGURED`, never
  silently downgraded to mock.
- **Bounded, human-approved repair loop** (max 2 attempts, never
  infinite).
- **Real Git integration** and optional GitHub Actions CI/CD — both
  Intent2Deploy's own meta-CI and a generated `ci.yml` for the target
  repository — clearly distinguishing LOCAL VALIDATION from GITHUB
  ACTIONS VALIDATION.
- **A 21-task ground-truth benchmark + evaluation runner** producing
  real, non-fabricated metrics, including Test Trust / Chaos /
  readiness / delivery-gate outcomes per task — see
  `docs/EXPERIMENTAL_EVALUATION.md` and the Benchmark section below.
- **Mock mode** (`LLM_MODE=mock`, default): the entire pipeline is
  demonstrable without any API key — retrieval, planning, code
  generation, validation, Test Trust, and Chaos Engineering are all
  real; only the generative LLM call is a deterministic,
  retrieval-grounded stand-in, clearly labeled in the UI. See
  `docs/responsible-ai.md` and `docs/ai-testing-tools.md`.

## Architecture

```
backend/    FastAPI + SQLModel/SQLite + LangChain + ChromaDB
  app/services/verification/   Test Trust: coverage, mutation, regression, property tests, gate
  app/services/chaos/          real fault-injection experiments + safety envelope
  app/services/validation/     sandboxed CI-style pipeline stages
  app/services/delivery_gate.py, environment_config.py   CI/CD delivery gate + env checks
  app/services/readiness/      production-readiness composite decision
frontend/   React + Vite + TypeScript (TestTrustPanel, ChaosPanel, DeliveryPanel, ...)
demo-repository/   ShopFlow — a SQLite-backed FastAPI e-commerce fixture, used for the demo + benchmark
evaluation/  21-task benchmark + results (evaluation/tasks/, evaluation/results/)
docs/       architecture, RAG, prompt engineering, responsible AI, evaluation,
            Test Trust/Chaos/CI-CD engineering reports, demo script, course alignment
scripts/    setup_demo.sh, run_evaluation.py
.github/workflows/ai-devops.yml   Intent2Deploy's own meta-CI: lint, test, build, benchmark
```

Full diagram and component table: `docs/architecture.md`. Full design
rationale for the reliability/delivery layers:
`docs/production-engineering-transformation.md` and
`docs/cicd-production-delivery-engineering.md`.

## Running with Docker (Local Dockerized Prototype)

This is a **local prototype**, not a production deployment — SQLite,
ChromaDB, and mock-mode-by-default, all running on your machine via
Docker Compose.

```bash
cp .env.example .env
docker compose up --build
```

Then open:

- Frontend: http://localhost:5173
- Backend: http://localhost:8000
- API docs: http://localhost:8000/docs
- Health check: http://localhost:8000/api/health

**Mock mode is the default** (`LLM_MODE=mock` in `.env.example`) — the full
pipeline (indexing, RAG, planning, codegen, tests, Test Trust, Chaos,
guardrails) runs with no API key. To use a live LLM, edit `.env` before
`docker compose up --build`:

```env
LLM_MODE=live
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
```

**Repository input:** a local path (mounted read-only via the
`demo-repository` bind mount, or any host path you index the same way
outside Docker) or a public `https://github.com/<owner>/<repo>` URL, cloned
server-side into the backend's persisted volume — never a token, never
client-side.

**What's persisted** (named volume `i2d_data`, survives `docker compose
down` and container restarts/recreates): the SQLite database, ChromaDB
index, sandboxed workflow workspaces, and cloned GitHub repositories.
**What's not persisted** (rebuilt fresh every time): `node_modules`, the
Python environment, `__pycache__`, build caches.

- **Stop:** `docker compose down`
- **Rebuild after a code change:** `docker compose up --build`
- **Wipe all local data and start clean:** `docker compose down -v`

Without Docker: `./scripts/setup_demo.sh`. Full instructions, including
live LLM providers and GitHub integration for push/PR: `docs/setup.md`.

## Demo

Open the frontend, go to **New Workflow**, and click **Run Demo** (or
enter your own intent against `demo-repository`). Step-by-step live
demo script: `docs/demo-script.md`.

## Evaluation / Benchmark

```bash
python scripts/run_evaluation.py
```

21 ground-truth tasks (`evaluation/tasks/task_001.json`–`task_021.json`)
against the ShopFlow demo repository. The runner validates every
candidate task file before running it — a malformed or unrelated file
is skipped and reported by name/reason rather than crashing the run —
and records, per task, Test Trust decision/metrics, Chaos outcomes,
readiness, and the delivery-gate decision alongside the original
completion/retrieval/regression metrics. Methodology and the latest
real run: `docs/EXPERIMENTAL_EVALUATION.md` and
`docs/FINAL_PROJECT_REPORT.md`.

## Test results (this build)

```
backend:            408 passed, 27 failed  (pytest -q; 435 total)
backend lint:       All checks passed (ruff check app prompts)
demo-repository:    73 passed  (pytest -q, pristine ShopFlow fixture)
frontend lint:      0 errors, 13 warnings (oxlint)
frontend build:     vite build succeeds (493.84 kB / 137.21 kB gzip)
frontend type-check: 105 errors, all confined to pre-existing orphaned
                      WIP (InsightsDashboard.tsx, StageDetail.tsx,
                      StageHoverCard.tsx) — not part of this build's
                      shipped UI surface
evaluation benchmark: 21 valid tasks, 7 completed (33%), 9/21 produced
                      Test Trust/Chaos/readiness/delivery-gate evidence
                      (see docs/FINAL_PROJECT_REPORT.md for the full
                      breakdown and why the other 12 did not)
```

The 27 backend test failures all belong to a single pre-existing,
untracked, in-progress feature (plan revision + insights) that was
deliberately left untouched rather than restored or deleted — see
`docs/FINAL_COMPLETION_REPORT.md`. No other backend test fails.

Reproduce any of these yourself — see `docs/setup.md`.

## Limitations (disclosed, not hidden)

- Mock mode's code generation covers a bounded set of intent patterns
  (see `docs/ai-testing-tools.md`); it is not a general-purpose code
  generator. Of the 21 benchmark tasks, mock mode completes 7; the other
  14 either don't match a scripted codegen strategy or are correctly
  blocked by validation/Test Trust after a real regression is detected
  (two tasks' mock-generated changes break 13 existing payment/refund
  tests each — caught, not shipped). A live LLM provider is required
  for arbitrary intents and for the benchmark to reach its full
  evaluative potential.
- Under mock mode, every task that reaches Test Trust lands in the
  `elevated` or `critical` risk tier (ShopFlow's benchmark intentionally
  concentrates on auth/order/payment code), which requires independent
  evidence or a mutation verdict a single-pass mock codegen cannot
  supply — so every measured task in this build's benchmark run is
  `BLOCK`/`NOT_READY`/`BLOCKED`. This is the gate behaving as designed
  against this task set, not a tuning failure, but it also means this
  run alone cannot demonstrate what a passing case looks like; that
  requires `LLM_MODE=live`.
- Docker and the GitHub integration are implemented and unit-tested but
  were not exercised live in this build's environment (no Docker daemon
  / GitHub token available at verification time) — their SKIPPED paths
  are proven live; their success paths are proven at the unit level.
- The vector embedding is a deterministic hashing function, not a
  downloaded transformer model — a documented reproducibility trade-off,
  see `docs/rag.md`.
- Sourcegraph OSS and Sweep.dev are documented integration points, not
  live dependencies of this build — see `docs/sourcegraph.md` and
  `app/services/evaluation/automation_provider.py`.
- The "conventional developer workflow" baseline in `docs/evaluation.md`
  is described methodologically rather than run with real human
  participants (out of scope for this project's resourcing).
- JS/TS chunking is regex-heuristic, not a real parser.
- Passing this benchmark, or any benchmark, is not by itself a claim of
  production readiness — see `docs/FINAL_PROJECT_REPORT.md` §Limitations.

## Course alignment

`docs/course-alignment.md` maps every course requirement (prompt
engineering, semantic search, RAG, GitHub Actions, human oversight,
responsible AI, evaluation, …) to the exact code/doc that satisfies it.
`docs/course-evidence/` holds the project charter, timeline, and
responsibility matrix. Final status and freeze recommendation:
`docs/FINAL_COMPLETION_REPORT.md`.

## License

See `LICENSE`.
