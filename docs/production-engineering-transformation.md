# Production Engineering Transformation — Engineering Report

This records one increment of work on Intent2Deploy AI: making the
platform's claims about AI-generated code *verifiable*, and replacing a
statically-simulated resilience story with chaos experiments that
actually run.

Scope was set deliberately. The two highest-priority areas
(trustworthy testing, real chaos engineering) were implemented to depth
with real execution and real tests, rather than touching every area
shallowly. Sections 19 and 20 state plainly what was not done.

---

## 1. Existing architecture findings

A full audit preceded any change. Capabilities were traced UI → API →
service → actual execution → stored evidence, rather than inferred from
the presence of an endpoint or a dashboard card.

### Genuinely implemented and executing

| Capability | Evidence |
|---|---|
| Workflow state machine | Explicit `ALLOWED_TRANSITIONS`; any unlisted transition raises |
| Repository indexing + hybrid RAG | ChromaDB, AST-aware chunking, semantic + BM25 + path + symbol retrieval |
| Guardrail engine | 8 categories, ~60 definitions, each evaluation persisted with evidence |
| Sandboxed execution | Per-workflow workspace, command allowlist, dangerous-token blocking, timeouts |
| Validation pipeline | Real `py_compile`, `ruff`, `pytest`, optional Docker build |
| **Production verification** | `validation/production.py` genuinely boots the app (container or uvicorn) and tests it over HTTP: smoke, OpenAPI-derived API contract, hostile input, concurrent load with p95 budget, restart/recovery |
| Git + GitHub delivery | Real feature branches, PRs, Actions polling, merge, release flow |
| Approval checkpoints | Plan / diff / commit / push / PR / merge, all persisted |
| Additive SQLite migration | `init_db` adds missing columns on existing databases |

The production-verification module was the most important finding: it is
a real, reusable harness for a *running* service (`RunningApp` —
start/stop/health/logs, loopback-only, resource-limited). The chaos work
in this increment is built on it rather than beside it.

### Simulated, thin, or missing

| Gap | What was actually there |
|---|---|
| Chaos engineering | `chaos/engine.py` greps source text for resilience patterns (`idempotency_key`, `try/except`) and emits PASSED/FAILED. No process is started, no fault injected. Honestly self-labelled as simulation in its docstring, but surfaced in the UI as "Chaos Simulation … PASSED" |
| Regression attribution | `Workflow.baseline_tests_passed` — a single boolean. Cannot distinguish "my change broke this test" from "this test already failed" |
| Test provenance | None. A model-generated test and a repository test were indistinguishable |
| Coverage | Not measured anywhere. An "import-level" proxy in the insights engine, explicitly documented as not line coverage |
| Mutation testing | Absent |
| Property-based testing | Absent (`hypothesis` not installed) |
| Test-quality assessment | Absent. A generated test counted purely by existing |
| Stage statuses | `PipelineStageStatus` had no `NOT_RUN`, `TIMED_OUT` or `ERROR`; a timeout was reported as `failed`, so "ran and failed" and "produced no result" collapsed together |

### Pre-existing defects found and fixed

1. **`production.py:port_released` false negative.** The probe bound the
   port *without* `SO_REUSEADDR`, while every real server binds with it.
   On macOS/BSD a closed listener lingers in `TIME_WAIT` for ~60s, so the
   probe failed and `prod_recovery` reported **FAILED** while the app was
   demonstrably restarting on that very port. Two tests were failing at
   baseline because of this. Fixed, and both now pass.

2. **Orphaned uncommitted work.** `backend/app/services/insights/`,
   `planner/plan_revision.py`, `planner/feedback_rules.py` and six
   frontend components reference `Plan.is_current`, `Plan.parent_plan_id`,
   `PlanRevisionOutput`, `collection_stats` and type exports that do not
   exist — their backing model/schema/API changes were reverted. This
   broke backend test collection entirely and caused **all 105** frontend
   type errors. Per your decision this work was left untouched; only
   `collection_stats` was added (it was genuinely missing and blocked the
   whole suite from collecting).

---

## 2–4. What was implemented, and the new execution flow

Two new packages, both additive. No existing module was replaced.

```
backend/app/services/verification/     Test Trust framework (Part 3/4)
  testrun.py        real pytest execution, parsed per test case
  diff_lines.py     which source lines the change actually touched
  coverage_map.py   changed-line / changed-branch coverage (coverage.py)
  regression.py     BASELINE vs POST_CHANGE classification
  quality.py        deterministic AST analysis of generated tests
  mutation.py       AST mutation engine (ast-mutation-v1)
  properties.py     generated Hypothesis property tests
  acceptance.py     criteria from intent + requirement→test tracing
  gate.py           evidence-based policy gate
  service.py        orchestration + persistence
  report.py         the full evidence view for the API/UI

backend/app/services/chaos/
  safety.py         the safety envelope, checked before anything breaks
  measurement.py    real reliability metrics per phase
  shim.py           in-process fault injector (sitecustomize + control file)
  experiments.py    four executable experiments with full lifecycle
  service.py        catalog, execution, persistence, history
  engine.py         (unchanged) the earlier static resilience scan
```

### New execution flow

```mermaid
flowchart TD
    A[Developer Intent] --> B[Repository RAG]
    B --> C[Plan + Risk Analysis]
    C --> D{Human approval:<br/>plan}
    D -->|approved| E[Code Generation]
    E --> F{Human approval:<br/>diff}

    F -->|approved| G[Isolated workspace<br/>+ feature branch]
    G --> H[["BASELINE test run<br/>every test recorded individually"]]
    H --> I[Apply patch]
    I --> J[Test Generation]

    J --> K[Generate property tests<br/>Hypothesis, independent oracle]
    K --> L[["POST-CHANGE run under coverage.py"]]
    L --> M[Regression classification<br/>regression vs pre-existing]
    L --> N[Changed-line + branch coverage]
    L --> O[AST test-quality analysis]
    L --> P[Requirement → test tracing]
    M & N & O & P --> Q[["Mutation testing<br/>isolated copy of the workspace"]]

    Q --> R{{"Test Trust gate<br/>policy by risk tier"}}
    R -->|BLOCK| S[Blocked: evidence insufficient<br/>reasons + what is unverified]
    R -->|PASS / WARN| T[Chaos experiments<br/>baseline → fault → recovery]
    T --> U[Production readiness gate]
    U --> V{Human approval:<br/>commit}
    V --> W[Commit → PR → CI → release]

    style H fill:#e8f0fe,stroke:#4285f4
    style L fill:#e8f0fe,stroke:#4285f4
    style Q fill:#e8f0fe,stroke:#4285f4
    style R fill:#fce8e6,stroke:#d93025
    style T fill:#e6f4ea,stroke:#137333
```

---

## 5. CI/CD functionality

This increment did **not** add new CI/CD integration — the existing
GitHub delivery path (branch → PR → Actions polling → merge → release)
was already real, and Priority 3 was deliberately deferred. What changed
is that the pipeline now reports honestly:

- `ExecutionStatus` adds `NOT_RUN`, `TIMED_OUT`, `ERROR`, `NOT_SUPPORTED`
  alongside `PASSED`/`FAILED`/`BLOCKED`/`SKIPPED`/`RUNNING`, with
  `PASSING_EXECUTION_STATUSES` and `INCONCLUSIVE_EXECUTION_STATUSES` so a
  new status can never silently start counting as a pass.
- Two new pipeline stages, **Test Trust** and **Chaos Experiments**, both
  derived from persisted rows only.
- New guardrail **CICD-09 Test Trust Gate**, which feeds the production
  readiness decision: a blocked gate makes the release `NOT_READY` with a
  stated reason.

---

## 6. The testing trust framework

The problem: one model writes the implementation *and* the tests, so a
green suite can mean "the tests agree with a bug".

**Provenance (3.1).** Every test is recorded with its origin, derived
from facts (which test files existed before the change; which this
workflow generated), never guessed. `INDEPENDENT_PROVENANCES` marks the
origins that are independent of the implementing model: repository tests,
human-written tests, property tests, contract tests.

**Test quality (3.2).** Twelve deterministic AST rules, each explaining
what it proves. Verified against a deliberately "agreeable" suite:

| Rule | Caught |
|---|---|
| `TQ-NO-ASSERTION` | executes code, asserts nothing |
| `TQ-TRIVIAL-ASSERTION` | `assert True` |
| `TQ-TAUTOLOGY` | `assert value == value` |
| `TQ-OVERLY-PERMISSIVE` | `is not None`; `status_code in (200, 201, 400, 422)` |
| `TQ-MOCKS-TARGET` | patches the very function under test |
| `TQ-NO-TARGET-REFERENCE` | never imports the changed code |
| `TQ-IMPLEMENTATION-DETAIL` | asserts on `_private` / mock call counts |
| `TQ-REDUNDANT` | same assertions as an existing repository test |

No model is asked to rate its own tests. The `advisory` flag exists for
optional LLM signals, and the gate never lets an advisory finding alone
decide anything.

**Layered oracles (3.3).** Baseline run (A), generated tests (B),
deterministic criteria from intent (C), property-based tests (D),
mutation testing (E), regression comparison (F).

**Requirement tracing (Layer C).** Criteria are derived from the intent
and the approved plan. "Prevent duplicate payment requests" yields,
among others, *"Repeating the same request with the same idempotency key
does not create a second record."* A criterion is `PASSED` only when a
linked test actually ran and passed. The linking heuristic (token
overlap) is labelled as a heuristic everywhere it appears.

---

## 7. Mutation testing

In-house AST engine (`ast-mutation-v1`), chosen over `mutmut` because
mutation must be confined to *the changed lines* and must run in a
throwaway workspace — control `mutmut` does not give.

Seven operators: comparison swap, boundary shift, boolean flip, logical
swap, arithmetic swap, removed validation (`raise` → `pass`), replaced
return value. Statuses: `KILLED`, `SURVIVED`, `NOT_COVERED`,
`NOT_VIABLE`, `TIMED_OUT`.

**Measured on a controlled target** (a discount function with validation,
a boundary and arithmetic):

| Test suite | Tests | Suite result | Mutation score | Undetected defects |
|---|---|---|---|---|
| Weak (`assert result is not None`) | 1 | **green** | **0.067** | 14 |
| Strong (exact values, boundaries, error paths) | 6 | green | **0.933** | 1 |

The weak suite is green and would have passed every gate the platform
previously had. Among the 14 defects it misses: *the validation that
rejects an out-of-range percentage removed*, and *`-` changed to `+` so
the discount is added to the total*.

`mutation_score` is `killed / (killed + survived)` and is `None` — never
0 — when that denominator is zero. `NOT_COVERED` mutants are excluded
from the score and reported separately, because "the tests missed a
defect" and "no test executes that line at all" are different findings.

### A correctness bug found in this engine

Mutant verdicts were initially **non-deterministic** (score oscillating
0.80 / 0.87 / 0.93). Cause: CPython validates a cached `.pyc` against the
source's size and its mtime *in whole seconds*. Mutants are written to
the same path within the same second, and an operator swap such as
`a * b` → `a / b` leaves the file byte-for-byte the same length — so the
stale bytecode looked valid, **the mutated code never ran, the suite
passed, and the mutant was reported SURVIVED**. A mutation tool that
reports undetected defects that were never actually tested is worse than
no tool. Fixed by disabling bytecode caching for mutant runs and
excluding `__pycache__` from the mutation workspace; verdicts are now
identical across runs, covered by a regression test.

---

## 8. The Test Trust gate

Deterministic, policy-driven, and explainable. Thirteen metrics, each
carrying its own **formula** and **evidence source**; the UI renders them
and never computes a number.

One invariant runs throughout: **unmeasured is not zero.** A metric that
could not be computed has `value: null`, `available: false` and a reason.
A 0% would read as a real (and bad) measurement; 100% would read as a
pass.

Three risk tiers, chosen by the risk engine and the paths touched — never
by the model that wrote the change:

| | standard | elevated | critical |
|---|---|---|---|
| changed-line coverage | ≥ 60% | ≥ 75% | ≥ 85% |
| mutation score | — | ≥ 50% | ≥ 70% |
| criteria verified | ≥ 50% | ≥ 60% | ≥ 80% |
| independent evidence required | no | no | **yes** |
| mutation verdict required | no | yes | yes |
| unmeasured metric | warn | warn | **block** |

The rule that matters most: at the critical tier, **passing
LLM-generated tests alone cannot satisfy the gate.** A falsified property
invariant blocks at every tier, because a counterexample is a concrete
defect with inputs.

### Verified against the scenario the framework exists for

A live run of a real payment change (mock provider, 76-test demo
repository):

```
decision=BLOCK  trust=UNVERIFIED  tier=critical
tests: 73 baseline recorded, 76 post-change recorded
provenance: 66 EXISTING_REPOSITORY (independent) + 10 LLM_GENERATED
coverage: 16% (6 of 37 changed application lines)
mutation: score 1.0 (3 killed, 0 survived, 2 on untested lines)
criteria: 6 of 7 verified      regressions: 0

[BLOCK] Changed-line coverage >= 85%: is 16% (6 of 37), below the critical threshold
[PASS]  No regressions in existing tests
[PASS]  Mutation score >= 70%: is 100% (3 killed, 0 survived)
[PASS]  Acceptance criteria verified >= 80%: is 86% (6 of 7)
[PASS]  Independent evidence exists (66 independent, 10 generated)
```

And the synthetic case it is designed to catch — a green generated suite
whose tests cannot detect an injected defect — blocks with
`trust_level=UNVERIFIED`, naming the undetected defects and the
unverified criteria.

---

## 9. Chaos experiments that genuinely execute

Four experiments, each following the full lifecycle: identify target →
state hypothesis → check safety envelope → measure steady state → inject
fault → remove fault and verify recovery → evaluate hypothesis against
the numbers → always stop and remove the process.

| Experiment | Fault | Real mechanism |
|---|---|---|
| `CHAOS-PROCESS-KILL` | SIGKILL, no graceful shutdown | Kills the real uvicorn process; measures detection, recovery, availability |
| `CHAOS-BURST-LOAD` | traffic burst far above steady state | Real concurrent HTTP; p50/p95/p99, throughput, error classes |
| `CHAOS-DEPENDENCY-UNAVAILABLE` | dependency raises | In-process injection via `sitecustomize` shim |
| `CHAOS-DEPENDENCY-LATENCY` | dependency becomes slow | Same shim, delay instead of exception |

### The fault injector

The demo target's external dependency is an in-process client with no
network I/O, so an HTTP-level injector would reach nothing. The fault is
therefore applied to the dependency object itself inside the live
process: a generated `sitecustomize.py` (imported automatically by
CPython before the application) wraps the dependency call and consults a
small JSON **control file** on every invocation. A fault window opens and
closes mid-run with no restart, and every injection is journaled.

Verified in a real separate interpreter:

```
[fault disarmed]  CALL SUCCEEDED -> succeeded prov_c4b0d12ee70644f5
[fault ARMED]     CALL RAISED    -> PaymentProviderTimeout: Injected chaos fault
[disarmed again]  CALL SUCCEEDED
journal: {"fault": "unavailable", "at": 1795446989.9}
```

It raises the application's **own** `PaymentProviderTimeout`, so the
experiment exercises the failure path a resilient caller already handles,
not a synthetic error type.

### Measured results (real, from this machine)

`CHAOS-PROCESS-KILL`, outcome **CONFIRMED**:

| Window | Requests | Answered | Unanswered | Availability | p95 |
|---|---|---|---|---|---|
| baseline | 60 | 60 | 0 | 100% | 12.1 ms |
| fault | 60 | 0 | 60 | **0%** | 7.7 ms |
| recovery | 60 | 60 | 0 | 100% | 13.2 ms |

Failure detected in **3 ms**; healthy again **564 ms** after restart.

`CHAOS-BURST-LOAD`, outcome **CONFIRMED**: at 20× concurrency the service
answered all 120 requests with zero server errors; p95 moved 14 ms →
31 ms (×2.14) and returned to 12 ms — degradation, not failure.

### Honest inconclusiveness

Both dependency experiments report **INCONCLUSIVE** against this
repository, and that is the correct answer. The fault is armed and the
injector works, but the demo service exposes its payment dependency only
behind an authenticated multi-step flow (register → login → product →
cart → order → payment), so the read-only measurement workload never
reaches it. The shim journal records **0 injected calls**, so the system
refuses to claim resilience:

> *Inconclusive: the fault was armed on
> `PaymentProviderClient.charge`, but the journal records no injected
> call, so none of the endpoints measured here reached that dependency.*

A 4xx is counted separately from a 5xx throughout, because under a
dependency fault a controlled rejection is often the *correct* behaviour
while a 500 is not.

---

## 10. Safety mechanisms

Checked **before** anything is started or broken (`chaos/safety.py`):

- **Production is refused unconditionally.** `allowed_environments()`
  subtracts production from the configured list, so adding it to
  `CHAOS_ALLOWED_ENVIRONMENTS` has no effect; a second explicit check
  rejects it by name. Both are tested.
- **Loopback only.** The target must resolve to a loopback address.
- **Clamped blast radius.** Duration, concurrency and request ceilings,
  with the clamp recorded and surfaced.
- **Human approval** for high-risk faults (process kill).
- **Kill switch** (`CHAOS_ENABLED=false`) refuses everything.
- **Guaranteed cleanup** in a `finally` block: the process is always
  stopped and removed, the shim always deleted.
- **Abort on non-recovery**: `ABORTED`, never a pass.

Mutation and verification safety: mutation runs only in a throwaway copy
(the original repository is never mutated — tested); coverage data, JUnit
reports and generated property tests are removed before commit (tested);
the command allowlist, timeouts and `extra_env` (which cannot override
`PATH`) are unchanged.

---

## 11. Database migrations

Seven new tables, created by `SQLModel.metadata.create_all`; existing
tables are untouched and `_migrate_add_missing_columns` adds new columns
additively on an existing SQLite database. No table was dropped,
renamed or rewritten.

`TestCaseRecord`, `TestRegression`, `TestQualityFinding`,
`AcceptanceCriterion`, `ChangedLineCoverage`, `MutationRun`, `Mutant`,
`TrustAssessment`, `ChaosRun`, `ChaosMeasurement`.

At the time this was first written, verification used only freshly
created databases (`init_db()` running `create_all` against an empty
file), which does not exercise the additive `ALTER TABLE` path at all —
that claim was stronger than the evidence. Corrected during audit: the
additive migration was run against a COPY of this repository's actual
pre-existing `intent2deploy.db` (11 workflows, 251 guardrail checks,
18 tables, predating these models). All 10 new tables were added, the
existing 18 tables and their row counts (verified: `workflow`=11,
`guardrailcheck`=251) were unchanged, and no table was dropped or
renamed.

---

## 12. Frontend changes

- **`TestTrustPanel.tsx`** — verdict, headline metrics, why the gate
  decided, what is still unverified, provenance split, regression
  attribution, coverage per file, undetected defects, criteria
  traceability, quality findings, and the policy applied. Every metric
  tile expands to show its formula and source; unmeasured renders as
  *"Not measured"* with the reason, never as 0%.
- **`ChaosPanel.tsx`** — safety envelope stated up front, experiment
  catalog with risk and state, run controls (with an explicit
  confirmation for the process-kill fault), and per-run
  baseline/fault/recovery tables plus hypothesis outcome, recovery
  timings, evidence, safety limits applied, reproducibility metadata
  (branch@sha) and the service log excerpt.
- Two new pipeline stages wired into the existing stage dispatcher.
- No synthetic graphs, no hardcoded PASS. Faults the platform cannot
  inject are listed with the reason rather than hidden.

My new frontend files add **zero** type errors and zero new lint
findings. The two `set-state-in-effect` warnings they produce match the
identical pre-existing pattern in seven other places in this codebase.

---

## 13–14. Files and APIs

**New backend:** 11 `verification/` modules, 5 `chaos/` modules,
2 test suites. **New frontend:** 2 components.
**Modified (all additive):** `models/enums.py`, `models/models.py`,
`core/config.py`, `api/workflows.py`, `schemas/api.py`,
`services/orchestrator.py` (2 hooks), `services/pipeline_view.py`,
`services/guardrails/engine.py`, `services/readiness/engine.py`,
`services/validation/production.py` (bug fix),
`services/validation/sandbox.py` (optional `extra_env`),
`services/rag/vectorstore.py` (`collection_stats`), `requirements.txt`,
`pytest.ini`, `tests/conftest.py`.

**New endpoints** — no existing endpoint changed:

```
GET  /api/workflows/{id}/test-trust
GET  /api/workflows/{id}/chaos/experiments
GET  /api/workflows/{id}/chaos/experiments/runs
POST /api/workflows/{id}/chaos/experiments/run
```

The executable-chaos routes are namespaced under `/chaos/experiments`
because `POST /chaos/run` already serves the older **static** scan.
Registering a second route on that path silently shadowed it (first
registration wins), so running an experiment returned the static scan's
output. Found in live testing, fixed, and covered by a test that asserts
no `(method, path)` pair is registered twice anywhere in the app.

**New dependencies** (two, both load-bearing): `coverage==7.12.0` for
real changed-line/branch measurement, `hypothesis==6.148.4` for property
tests whose inputs are derived independently of the implementation.

---

## 15–17. Tests executed and results

| | Baseline (before) | Final (after) |
|---|---|---|
| Backend tests | 315 | **372** (+57 new) |
| Passing | 286 | **345** |
| Failing | 29 | **27** |
| Regressions introduced | — | **0** |
| Pre-existing failures fixed | — | **2** |
| Ruff | clean | clean |
| Frontend type errors | 105 | 105 (same 3 orphaned files) |
| Frontend lint | pass | pass |
| Production build | blocked by orphans | blocked by the same orphans |

All 27 remaining failures are the pre-existing orphaned WIP
(`test_plan_revision` 14, `test_plan_revision_api` 2,
`test_pipeline_and_insights` 11), which you chose to leave untouched.

Verified beyond the unit/integration suites:

- Mutation testing on a controlled target (weak vs strong suite) and its
  determinism across repeated runs.
- Real chaos experiments against a live service, including process kill
  and recovery.
- Fault injection proven in a separate interpreter, armed and disarmed.
- A full workflow driven end-to-end through a **live uvicorn server** via
  HTTP on a fresh database — four times, iterating on findings.
- Confirmed no coverage data, JUnit report, property test or chaos shim
  is left in the workspace or reaches the repository; the bundled demo
  repository is byte-for-byte untouched.

The production frontend build was confirmed to succeed with my changes
(487 kB bundle) by temporarily excluding the three orphaned files; that
exclusion was then **reverted** rather than left in, so the build's
pre-existing breakage is not silently hidden.

### Two further bugs found by live testing

1. **A generated property test aborted the entire verification run.**
   `.github/scripts/production_check.py` became the module name
   `.github.scripts.production_check`, and `import .github.scripts...`
   does not parse. One unparseable module makes pytest abort collection
   for the whole session: **all 76 tests never ran**, yet the report
   showed "0 of 235 changed lines covered" and every mutant as
   NOT_COVERED — a fabricated-looking measurement produced by a broken
   run. Three fixes: only importable modules are eligible; the generated
   module must compile or it is discarded; and pytest exit code 2 is now
   `ERROR` (no verdict), which makes coverage and mutation report as
   *unavailable* instead of zero.

2. **A misleading coverage metric.** With that fixed, coverage read 3%
   — because a generated CI helper script contributed 198 of 235
   "changed lines". Coverage now measures *application* code only;
   delivery scaffolding (CI workflows, Dockerfiles, docs) is excluded
   **and named** in the report. The same change then reads 16% of 37
   application lines, which blocks for a reason a developer can act on.
   (A latent bug surfaced here too: `lstrip("./")` strips leading *dot
   characters*, so `.github/...` became `github/...` and the prefix check
   never matched.)

---

## 18. Features requiring external configuration

- **Live LLM** — `LLM_MODE=live` + an API key. Everything above ran in
  mock mode; mock output is labelled as mock throughout and is not
  evidence of model capability.
- **GitHub delivery / Actions** — `GITHUB_TOKEN`, `GITHUB_OWNER`,
  `GITHUB_REPO`.
- **Docker-based validation, container resource limits, and
  resource-pressure chaos** — a running Docker engine. Docker was **not
  available** on this machine, so container builds were skipped (with the
  reason recorded) and resource-pressure chaos reports `NOT_SUPPORTED`.

---

## 19. What remains simulated or unimplemented

Stated plainly, because the point of this work is not to overstate it.

- **The static resilience scan (`chaos/engine.py`) is unchanged** and
  still grep-based. It is retained because the existing UI and report
  depend on it, and it now sits beside the real experiments rather than
  standing in for them. It should eventually be relabelled in the UI as a
  *static scan* or removed in favour of executed experiments.
- **Dependency chaos is INCONCLUSIVE on this repository** (see §9). The
  injector is real; the measurement workload cannot reach the dependency.
- **Network faults** (packet loss, partition) need privileged traffic
  control; **database faults** need a real database server;
  **resource pressure** needs the container runtime. All three report
  `NOT_SUPPORTED` with the reason instead of being faked.
- **Priorities 3–5 were not implemented**: no new CI/CD integration, no
  deployment provider adapters, no scalability work (background job
  queue, workflow locking, cancellation, structured logging with trace
  IDs), and no research benchmark comparing baseline vs guardrailed vs
  verified workflows. Chaos experiments run synchronously, which is sound
  only because the safety envelope bounds them.
- **Requirement→test tracing is a token-overlap heuristic**, labelled as
  such wherever shown. A link means a test *appears* to address a
  criterion.
- **Property generation covers four templates** and only module-level
  functions with annotated scalar parameters; methods needing a
  constructed instance are out of scope.
- **Mutation testing is Python-only**, as is coverage.
- **The orphaned plan-revision/insights WIP remains broken** (27 failing
  tests, 105 frontend type errors, production build blocked).

---

## 20. Limitations and next priorities

**Interpretation limits.** A high mutation score means the tests are
sensitive to the defects *these seven operators* inject on *the changed
lines* — not that the code is correct. Equivalent mutants survive
legitimately (two did on the controlled target: `total <= 0` → `total <= 1`
for integer inputs, and `round(x, 2)` → `round(x, 3)`). Changed-line
coverage says a line executed, not that its behaviour was asserted. The
gate's thresholds are a defensible starting policy, not a validated one —
no experiment has yet shown that 85%/70%/80% is the right boundary.

**Recommended next steps, in order:**

1. Resolve the orphaned WIP (restore it or move it to a branch) so the
   suite and the production build are green.
2. Make the dependency experiments conclusive: an auth bootstrap plus
   static route→dependency reachability, so the workload reaches the
   faulted call.
3. Priority 4 scalability: move mutation, chaos and Docker builds to a
   background job with cancellation and per-stage timeouts, and add
   structured logging with a workflow/stage/trace id.
4. Relabel or retire the static chaos scan in the UI.
5. Priority 5 research benchmark — the framework now produces the raw
   measurements (mutation score, requirement coverage, changed-line
   coverage, regression counts, hypothesis confirmation) that a
   generation-alone vs generation-plus-verification comparison needs.
6. Calibrate the gate thresholds against seeded real defects.

---

## Revised system architecture

```mermaid
flowchart LR
    subgraph UI["React dashboard"]
        P1[Pipeline view]
        P2[Test Trust panel]
        P3[Chaos panel]
    end

    subgraph API["FastAPI"]
        R1[workflows]
        R2[test-trust]
        R3[chaos/experiments]
    end

    subgraph ORCH["Orchestrator + state machine"]
        O1[approval checkpoints]
        O2[guardrail engine<br/>8 categories]
    end

    subgraph KNOW["Repository intelligence"]
        K1[AST chunking]
        K2[ChromaDB + BM25]
    end

    subgraph GEN["Generation"]
        G1[planner]
        G2[codegen]
        G3[test generation]
        G4[provider: mock / Anthropic / OpenAI]
    end

    subgraph VERIFY["Verification — NEW"]
        V1[per-test runner<br/>JUnit + coverage.py]
        V2[regression classifier]
        V3[AST test quality]
        V4[mutation engine]
        V5[Hypothesis properties]
        V6[acceptance criteria]
        V7[["Trust gate<br/>policy by risk tier"]]
    end

    subgraph CHAOS["Chaos — NEW"]
        C1[safety envelope]
        C2[sitecustomize injector]
        C3[phase measurement]
        C4[4 experiments]
    end

    subgraph EXEC["Sandboxed execution"]
        E1[isolated workspace]
        E2[command allowlist]
        E3[RunningApp<br/>loopback only]
    end

    subgraph DELIVER["Delivery"]
        D1[git branch / commit]
        D2[PR + GitHub Actions]
        D3[readiness gate]
    end

    UI --> API --> ORCH
    ORCH --> KNOW & GEN
    ORCH --> VERIFY
    ORCH --> CHAOS
    VERIFY --> EXEC
    CHAOS --> EXEC
    V7 --> D3
    C4 --> D3
    ORCH --> DELIVER
    ORCH --> DB[("SQLite<br/>every result persisted<br/>as evidence")]
    VERIFY --> DB
    CHAOS --> DB

    style VERIFY fill:#e8f0fe,stroke:#4285f4
    style CHAOS fill:#e6f4ea,stroke:#137333
    style V7 fill:#fce8e6,stroke:#d93025
```

---

## Configuration reference

```bash
# Test Trust framework
TEST_TRUST_ENABLED=true
TEST_TRUST_TIMEOUT_SECONDS=600
MUTATION_TESTING_ENABLED=true
MUTATION_MAX_MUTANTS=24
MUTATION_BUDGET_SECONDS=420
MUTATION_PER_MUTANT_TIMEOUT_SECONDS=90
PROPERTY_TESTING_ENABLED=true

# Chaos engineering
CHAOS_ENABLED=true
CHAOS_ALLOWED_ENVIRONMENTS=local,sandbox,test,staging,production-simulation
CHAOS_MAX_DURATION_SECONDS=60
CHAOS_MAX_CONCURRENCY=20
CHAOS_MAX_REQUESTS=400
CHAOS_PHASE_REQUESTS=60
CHAOS_RECOVERY_TIMEOUT_SECONDS=45
CHAOS_REQUIRE_APPROVAL_FOR_HIGH_RISK=true
```

`production` cannot be added to `CHAOS_ALLOWED_ENVIRONMENTS`: the value
is filtered out, and a second check rejects it by name.
