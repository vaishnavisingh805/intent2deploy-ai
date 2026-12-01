# Intent2Deploy AI — Final Project Report

CSE 4011 — Intelligent Developer Tools and AI DevOps Workflows

This report documents the completed state of Intent2Deploy AI: the
problem it addresses, its architecture, the methodology behind its
reliability layers, and the measured results of its evaluation
benchmark. Every number in this document was produced by actually
running the system on this build (`LLM_MODE=mock`, no external
dependencies) and is reproducible with the commands in `docs/setup.md`
and `docs/EXPERIMENTAL_EVALUATION.md`.

## 1. Problem statement

AI coding assistants typically automate one slice of the developer
workflow — autocomplete, or a single generated function — without a
coordinated, auditable pipeline spanning retrieval, planning, code
generation, testing, independent verification, and delivery. Two
specific gaps motivate this project:

1. **No human-in-the-loop guarantee.** Most AI coding tools can act
   without a mandatory checkpoint before a consequential action (a
   commit, a push, a deploy).
2. **No independence between implementation and verification.** When
   the same model writes the code *and* its tests, a green test suite
   can mean nothing more than "the tests agree with the bug." Passing
   tests are not, by themselves, evidence of correctness or of
   production readiness.

## 2. Objectives

1. Turn a natural-language developer intent into a concrete, diff-based
   code change against a real (or newly initialized) repository.
2. Keep every consequential step gated by an explicit, auditable human
   approval — never bypassed, never silently satisfied.
3. Verify that change with evidence that is independent of the model
   that wrote it: measured coverage, mutation testing, regression
   comparison against a real baseline, and property-based testing.
4. Evaluate resilience with real, safely-scoped fault injection, not a
   static checklist.
5. Carry a verified change through CI-style pipeline stages, a build
   artifact, and a delivery gate before it is eligible for any
   deployment action.
6. Measure all of the above honestly, on a real benchmark, and report
   limitations rather than hide them.

## 3. Architecture

```
Intent → Repository Indexing/RAG → LLM Plan → Human Approval (Plan) →
Code Change Proposal → Human Approval (Diff) → Test Generation →
Sandboxed Validation (syntax/lint/type-check/unit tests/coverage/
security/Docker build/artifact verification) →
Test Trust Evidence Gate (coverage, mutation, regression, property
tests, test quality) → Chaos Engineering (risk-tiered, real fault
injection) → Bounded Repair Loop (max 2 attempts) →
Production Readiness Assessment → CI/CD Delivery Gate →
Human Approval (Commit) → Git Commit → Human Approval (Push/PR) →
GitHub Actions CI → Final Report + Evidence Trace
```

| Layer | Technology | Location |
|---|---|---|
| API | FastAPI, Pydantic | `backend/app/api/` |
| Persistence | SQLModel over SQLite | `backend/app/models/` |
| Repository indexing / RAG | LangChain splitters + AST/regex chunking, hybrid semantic+BM25+path+symbol retrieval | `backend/app/services/rag/` |
| Planning | Structured JSON plan, evidence-validated against retrieval | `backend/app/services/planner/` |
| Code generation | Structured diff proposals, safety-limited | `backend/app/services/codegen/` |
| Sandboxed validation | Isolated workspace, allowlisted commands, CI-style stages | `backend/app/services/validation/` |
| **Test Trust Engine** | Coverage (coverage.py), AST mutation testing, regression classification, Hypothesis property tests, deterministic test-quality rules, evidence gate | `backend/app/services/verification/` |
| **Chaos Engineering** | Real in-process fault injection, baseline/fault/recovery HTTP measurement, safety envelope | `backend/app/services/chaos/` |
| **CI/CD delivery** | Build artifacts (real `docker inspect` digests), environment config validation, 5-state delivery gate | `backend/app/services/delivery_gate.py`, `environment_config.py`, `validation/pipeline.py` |
| Production readiness | Composite decision wrapping guardrails, risks, Test Trust, Chaos | `backend/app/services/readiness/` |
| Guardrails | 8-category control plane (Security, Infrastructure, CI/CD, Deployment, Cost, AI/LLM, Input, Output) | `backend/app/services/guardrails/` |
| Git / GitHub | GitPython + PyGithub, gated by approval; generates a target-repo `ci.yml` | `backend/app/services/git/`, `github/` |
| Orchestration | Workflow state machine + audit trail | `backend/app/services/orchestrator.py`, `state_machine.py` |
| Evaluation | 21-task ground-truth benchmark + runner | `evaluation/`, `scripts/run_evaluation.py` |
| Frontend | React + Vite + TypeScript | `frontend/src/` |

Full diagram: `docs/architecture.md`. Safety-critical invariants (no
untrusted LLM output, no path escape, no unlisted command, no mutation
before Diff approval, no push before an explicit approval) are
unchanged from the original design and are enforced centrally, not
per-feature.

## 4. Methodology

### 4.1 Test Trust Engine

The core premise: a single "tests passed / failed" signal is
insufficient when the test-writer and the code-writer are the same
model. The gate instead combines independently-sourced metrics, each
carrying its own formula, source, and availability:

- **Changed-line / changed-branch coverage** (`coverage.py`, branch
  mode) — restricted to application code; CI/Docker scaffolding is
  excluded so it cannot dilute the signal.
- **Mutation testing** (`ast-mutation-v1`) — small, realistic defects
  (comparison/arithmetic operator swaps) injected on changed lines only,
  run in an isolated workspace copy, budgeted (24 mutants /
  420s wall-clock default). KILLED / SURVIVED / NOT_COVERED /
  NOT_VIABLE / TIMED_OUT, never collapsed into a single pass/fail.
- **Regression classification** — a real baseline test run (captured at
  Diff-approval time) compared per-test against the post-change run;
  pre-existing failures are excluded from the "regression" count.
- **Property-based testing** (Hypothesis) — generated for module-level
  functions matching a known template (quantity-returning, idempotent,
  or serialise/deserialise); explicitly reported as inapplicable when
  no such construct exists, not silently skipped.
- **Deterministic test-quality rules** (AST-based) — no-assertion,
  constant-assertion, tautological-assertion, and mocks-the-target-under-test
  findings on generated tests, independent of any LLM judgment.

A metric that could not be measured is `available=False` with a
`reason` — never defaulted to 0% (reads as a real bad measurement) or
100% (reads as a pass). Three risk tiers (`standard` / `elevated` /
`critical`, decided by which files changed) set thresholds; `critical`
additionally requires independent evidence (a test not written by the
implementing model) and blocks outright on any unmeasured metric.

### 4.2 Chaos Engineering

Distinct from a static resilience checklist: four experiments
(process-kill, burst-load, dependency-unavailable, dependency-latency)
actually run against a live instance of the workflow's own change,
inside a safety envelope that unconditionally excludes production and
caps blast radius/duration/concurrency. Each experiment measures three
real windows — baseline, fault, recovery — via HTTP against the running
service, and reports CONFIRMED / VIOLATED / INCONCLUSIVE against its
stated hypothesis, with the measurements that produced the verdict.
Chaos only runs for `elevated`/`critical`-tier changes (standard-tier
changes are not resilience-tested, by design — a cheap, low-risk change
does not warrant fault injection).

### 4.3 CI/CD and delivery

The sandboxed validation pipeline was extended with `dependency_install`
(real `npm ci` for Node; `pip install --dry-run` for Python — a real
install was rejected because this sandbox shares one Python interpreter
across concurrent workflows, and a real install would corrupt it for
others), `type_check` (mypy), and `artifact_verification` (an
independent `docker inspect` re-read of the image just built — a
`BuildArtifact` row is persisted only when both the build and this
re-inspection succeed; there is no placeholder digest anywhere in the
code path). `environment_config.py` performs read-only, per-environment
checks (workspace writability, LLM provider configuration, GitHub
token, Docker availability, staging branch) and unconditionally blocks
production. `delivery_gate.py` combines readiness + environment config
+ artifact evidence into a 5-state decision
(READY / READY_WITH_WARNINGS / BLOCKED / INCONCLUSIVE / NOT_RUN),
wrapping the existing readiness assessment rather than recomputing it.

### 4.4 Benchmark

21 ground-truth tasks (`evaluation/tasks/task_001.json`–`task_021.json`)
against ShopFlow, a SQLite-backed FastAPI e-commerce fixture, covering
feature addition, bug fix, test generation, API modification,
validation/error handling, authentication/security, database/service
change, documentation, regression-sensitive refactor, general
refactoring, reliability improvement, and observability/logging. Each
task specifies `expected_files` (retrieval ground truth) and acceptance
criteria. `scripts/run_evaluation.py` runs the full workflow for every
valid task, auto-approving each human checkpoint (since this is an
unattended run — every approval still increments the same
`human_intervention_count` metric a supervised run would produce), and
now also validates every candidate task file before running it: a
malformed or unrelated file (e.g. a stray non-benchmark JSON file that
happened to match the glob pattern) is skipped and reported by name and
reason rather than crashing the run.

## 5. Results

### 5.1 Backend test suite

```
435 total, 408 passed, 27 failed
backend lint (ruff check app prompts): all checks passed
```

The 27 failures are confined entirely to one pre-existing, untracked,
in-progress feature (plan revision + insights) that predates this
project's reliability-engineering phases and was deliberately left
untouched rather than restored or deleted (see
`docs/FINAL_COMPLETION_REPORT.md`). No test outside those three files
fails.

### 5.2 Demo repository

```
73 passed (pristine ShopFlow fixture, pytest -q)
```

### 5.3 Frontend

```
lint:        0 errors, 13 warnings (oxlint; pre-existing React-hooks style warnings)
build:       vite build succeeds — 493.84 kB (137.21 kB gzip)
type-check:  105 errors, all in 3 files belonging to the same orphaned
             in-progress feature above (InsightsDashboard.tsx,
             StageDetail.tsx, StageHoverCard.tsx) — not reachable from
             the shipped UI
```

### 5.4 Benchmark (21 valid tasks; `task_022.json` correctly rejected as
not a benchmark task — see §5.5)

```
Tasks run:              21 / 21
Completed:               7  (33%)
Validation failed:       2  (task_012, task_016)
Did not reach validation: 12  (mock-mode codegen gap — see below)
Regression rate:        10%  (2/21 — exactly the 2 VALIDATION_FAILED tasks)
```

The 2 regressions are real and were correctly caught, not shipped:
task_012 and task_016 (both payment-retry/idempotency changes) each
break 13 pre-existing payment/refund/notification tests in the pristine
suite — the pipeline's own regression check identified this and
blocked the workflow before any commit approval was reached.

**Reliability evidence**, recorded only for the 9 tasks that reached
validation:

| Field | Distribution |
|---|---|
| Test Trust decision | BLOCK: 9 |
| Trust level | UNVERIFIED: 9 |
| Readiness | NOT_READY: 9 |
| Delivery gate | BLOCKED: 9 |
| Chaos | RAN: 9 (3 experiments each; 1 CONFIRMED, 2 INCONCLUSIVE in the representative task_001 run — no VIOLATED outcome observed) |

Evidence availability: 9/21 (43%) tasks produced any reliability
evidence; the other 12/21 are honestly recorded as `NOT_AVAILABLE`
(never assumed PASS) because the workflow never reached validation.

**Why every measured task is BLOCK/NOT_READY/BLOCKED:** all 9 fall in
the `elevated` or `critical` risk tier (ShopFlow's benchmark
concentrates on auth/order/payment code), and both tiers require
independent evidence or a mutation verdict a single-pass mock-mode
codegen run cannot supply on its own. This is the gate enforcing its
designed policy against this task set, not a miscalibration — but it
also means this run alone cannot demonstrate a PASS/READY outcome; that
requires `LLM_MODE=live` with enough iterations (or repair) to produce
genuinely independent passing evidence.

### 5.5 Benchmark runner robustness

A file named `task_022.json` exists in `evaluation/tasks/` — an
unrelated document (a traffic-light-simulation config, not a benchmark
task) that happens to match the task-file glob pattern. The runner now
validates required fields (`id`, `title`, `category`, `intent`) before
running any file, so this file is correctly skipped with the reason
`missing or empty required field(s): id, title, category, intent`,
and the run completes and writes its summary normally. Before this
fix, the same file crashed the runner with an unhandled `KeyError`
after all 21 real tasks had already executed, discarding the whole
run's summary.

## 6. Analysis

The benchmark demonstrates the system working as designed, not as
hoped: codegen correctness (33% completion under mock mode, unchanged
by this phase's work) and verification rigor (100% BLOCK rate on risk
tiers that require independent evidence mock mode cannot provide) are
two different axes, and conflating them would overstate what was
measured. The two real regressions caught in §5.4 are the clearest
evidence that the pipeline's regression check does real work: it
stopped two genuinely broken changes before they could reach a human
approval checkpoint. The Test Trust gate's own evidence pipeline was
independently verified (see `docs/FINAL_COMPLETION_REPORT.md` for the
investigation): a missing `coverage` package in one of two project
virtualenvs had been silently zeroing out *all* post-change test-case
evidence (not just coverage) for every task, because coverage
measurement and test-case capture shared one subprocess invocation.
Installing the declared dependency resolved it completely, and this
benchmark run reflects that fix.

## 7. Limitations

- Mock-mode codegen covers a bounded set of intent patterns; 14/21
  benchmark tasks either don't match a scripted strategy or are
  correctly blocked after a detected regression. This is a mock-mode
  ceiling, not a defect in validation, Test Trust, or Chaos.
- No task in this run reached a PASS/READY/non-BLOCKED outcome, so this
  report cannot show what that evidence trail looks like end-to-end;
  only `LLM_MODE=live` can exercise that path meaningfully.
- Docker and the GitHub integration are implemented and covered by unit
  tests but were not exercised live in this environment (no Docker
  daemon / GitHub token available); their SKIPPED paths are proven
  live, their success paths are proven at the unit level only.
- The regression baseline's "passed before this change" framing is
  true in practice (all 73 pristine ShopFlow tests independently
  verified passing) but is derived from test *existence*
  (`pytest --collect-only`), not a fresh pass/fail run on every
  invocation — a latent precision gap in the methodology description,
  not in any reported number in this run.
- Sourcegraph OSS / Sweep.dev remain documented integration points, not
  live dependencies.
- The vector embedding is a deterministic hashing function, not a
  downloaded transformer model (reproducibility trade-off).
- **No benchmark result in this document should be read as a claim of
  production readiness.** The delivery gate's own purpose is to make
  that distinction explicit and evidence-based rather than assumed from
  a passing test run — and in this run, it correctly reports BLOCKED or
  NOT_AVAILABLE for all 21 tasks, never READY.

## 8. Future scope (not implemented in this pass, by design)

- Run the benchmark under `LLM_MODE=live` to observe the gate's
  behavior on independently-verified passing evidence.
- A statistical-confidence layer for chaos experiments (repeated trials
  rather than one run per experiment per workflow).
- Cross-workflow/cross-run aggregation of mutation-score and
  gate-decision trends (currently per-run only).
- A ground-truth precision/recall benchmark for the gate itself (see
  `docs/benchmark-cases.json` — 8 defined SAFE/UNSAFE cases, not yet
  wired to an automated runner).
- Live Docker/GitHub verification once those environments are
  available.

## 9. Conclusion

Intent2Deploy AI implements, and this report evidences, a complete
intent-to-delivery pipeline with independent verification (Test Trust),
real resilience testing (Chaos Engineering), and a CI/CD delivery gate
— all integrated into the actual workflow rather than existing as
standalone dashboards, and all gated by mandatory human approval. The
21-task benchmark, run once on this build with both an evidence-pipeline
bug and a runner-crash bug fixed and verified, shows the system
correctly refusing to call anything "ready" without real, measured
evidence — including catching two genuine regressions before they could
reach a human for approval. See `docs/FINAL_COMPLETION_REPORT.md` for
the project's freeze recommendation.
