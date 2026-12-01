# CI/CD and Production Delivery Engineering — Engineering Report

This records the third increment of work on Intent2Deploy AI, moving the
platform from *AI-generated code → local validation* toward
*AI-generated code → independent verification → CI pipeline → build
artifact → environment readiness → approval → controlled delivery*.

Builds on the Test Trust Engine and Chaos Engineering integration from
the prior increment (`docs/production-engineering-transformation.md`,
the Reliability Integration Phase report). Nothing here duplicates that
work — the delivery gate wraps the existing readiness assessment; the
CI run history reuses existing `ValidationResult` rows; the frontend
reuses the existing report/panel pattern.

---

## 1. Audit findings (Phase 0)

Git state was clean and matched the end of the prior phase exactly —
safe to proceed without a stop-and-report.

**More already existed than the task's framing assumed:**

| Capability | Actual status |
|---|---|
| `validation/pipeline.py` | Already ran syntax, lint, unit tests, build, Docker build, 6 live-service production checks, security scan — real execution throughout |
| `containerize.py` | Already generated a per-target-repo `.github/workflows/docker.yml` (build → run → health-check → production-check → restart) as a real proposed change |
| `preview.py` | **A complete local zero-downtime deployment system already existed**: blue-green release, hot standby, watchdog-driven healing, rollback, loopback-only, secrets stripped from the child process environment. Not a stub — a working deployment adapter in everything but name. |
| `.github/workflows/ai-devops.yml` | Exists, but is Intent2Deploy's **own** meta-CI (tests Intent2Deploy itself) — not CI for a generated change |
| CICD-01…09 guardrails | Real, including the Test Trust Gate from the prior phase |

**Confirmed gaps, by reading the code, not assumed:**

- No `dependency_install` or `type_check` stage anywhere in the pipeline.
- No build-artifact model — a Docker image got tagged, but nothing recorded a hash, size, or run association; nothing re-inspected it.
- `Environment` had no `CI`/`PREVIEW` value.
- No centralized configuration-readiness service (each subsystem checked its own prerequisite correctly, but there was nowhere to ask "is environment X actually usable, and why not" in one place).
- `preview.start()` deployed unconditionally on a human's click — it never consulted Test Trust, chaos, or readiness evidence.
- No 5-state delivery gate — `ProductionReadinessAssessment` only has 3 states and cannot express "no evidence yet" (`INCONCLUSIVE`) distinctly from "never evaluated" (`NOT_RUN`).
- No pipeline-run history view — the data existed in `ValidationResult`, grouped by `attempt`, but nothing aggregated it as "runs."

**Plan:** extend the existing pipeline with two genuinely new stages plus artifact persistence; add two small, additive services (`environment_config.py`, `delivery_gate.py` — the second wrapping, never replacing, `readiness.assess()`); wire the gate into the one real deployment action (`preview_start`) with an explicit, audited override; extend the existing Docker-file-injection point with one more generated workflow; extend `reporting.py` and the already-built frontend panels. No new orchestration system, no cloud adapters, no Kubernetes.

---

## 2–4. What was implemented

### New pipeline stages (`validation/pipeline.py`)

| Stage | What it does | Gating? |
|---|---|---|
| `dependency_install` | Node: real `npm ci`/`npm install` (workspace-local, safe). Python: `pip install --dry-run -r requirements.txt` — **not** a real install | **Yes** |
| `type_check` | `mypy` against the changed Python files | No (advisory, matching `lint`) |
| `artifact_verification` | `docker inspect` to re-confirm the image `docker_build` just built | Yes |

**The Python dependency-install decision is the one design choice in this
phase that most needed justification, and is backed by a concrete
measurement:** this sandbox has no per-workflow virtualenv — the "python3"
every stage runs is `sys.executable`, the backend's own shared
interpreter (`validation/sandbox.py`). A real `pip install` would mutate
an environment every concurrent and future workflow also runs in. `pip
install --dry-run` is a real command with a real exit code and real
dependency-resolution output — measured at 0.35s against the demo
repository, confirming every declared constraint is satisfiable — without
ever touching the shared environment. Node is different and gets a real
install: `node_modules` lives inside that one-off workspace copy, so it
cannot affect anything else.

### `BuildArtifact` and `DeliveryGateAssessment` (new tables)

`_persist_build_artifact()` creates a row **only** when `docker_build`
passed **and** `artifact_verification` independently re-inspected the
image — the digest comes from that re-inspection, never from the build
command's exit code alone. Verified with 5 unit tests (Docker is not
available on this machine, so these isolate the persistence logic with
fakes shaped exactly like real stage results): a failed build creates no
artifact; a build that passed but could not be verified creates no
artifact; a repository with no `docker_build` stage at all creates no
artifact; and a re-validated attempt replaces *only* its own artifact,
never a different attempt's.

Both tables were verified against a **copy of this repository's real,
pre-existing `intent2deploy.db`** (not only a fresh database) — all 10
tables from the prior phase were already in it; this phase's
`buildartifact` and `deliverygateassessment` were added cleanly with
every existing row and table untouched.

---

## 5. Environment configuration (Phase 3)

`app/services/environment_config.py` — read-only, no side effects,
checked for every non-production `Environment` value: workspace
writability, LLM-provider/key consistency, GitHub token presence,
Docker reachability, staging-branch configuration. `Environment` gained
two values: `CI` (a workflow execution context, added to
`ALLOWED_EXECUTION_ENVIRONMENTS`) and `PREVIEW` (a deployment-target
label — `workflow.environment` is never set to it; `preview.py` always
deploys the staging branch).

Verified live, against this machine's actual configuration:

```
local/sandbox/test: READY (mock mode — no credential needed)
ci/staging/preview/production-simulation: NOT_CONFIGURED — Docker's engine isn't running
staging/preview: NOT_CONFIGURED — GITHUB_TOKEN/OWNER/REPO are not all set
production: BLOCKED — unconditional, not configuration-dependent
```

And the specific claim the phase is built around — **production
configuration never silently falls back to mock** — verified directly:
setting `LLM_MODE=live` with no `ANTHROPIC_API_KEY` reports
`NOT_CONFIGURED` with the exact missing variable named, before any
workflow would ever start.

---

## 6. The delivery gate (Phase 6)

`app/services/delivery_gate.py` wraps — never duplicates —
`readiness.assess()`, adding the two things readiness does not itself
hold (environment configuration, build-artifact evidence) and
re-expressing the result in the requested 5-state vocabulary:
`READY` / `READY_WITH_WARNINGS` / `BLOCKED` / `INCONCLUSIVE` / `NOT_RUN`.

`INCONCLUSIVE` is distinct from a clean `READY_WITH_WARNINGS`: it fires
specifically when validation never ran at all (no evidence exists yet),
which is a different claim from "real evidence exists, with warnings."

Wired into `run_validation` as a new follow-up
(`run_delivery_gate`, same `_run_follow_up` safety wrapper every other
analysis step already uses), and consulted for real before the one real
deployment action this platform has: `preview_start()` now refuses a
`BLOCKED` gate with a 400 and the actual reasons, unless the caller
passes `override_delivery_gate=true` — recorded as a new, dedicated
audit event (`DELIVERY_GATE_OVERRIDDEN`), never a silent bypass.

**A real regression was found and fixed here.** `delivery.merge()`
already auto-starts a staging preview after a successful merge. Wiring
the gate into `preview_start` made that automatic follow-up refuse, too
— breaking an existing, passing test. The fix is a considered design
choice, not a reversion: the merge call that triggers this follow-up
already required an explicit human approval moments earlier, so that
approval is treated as satisfying the gate's override for *this one*
automatic continuation; a direct, standalone `/preview/start` call from
a developer — a separate, deliberate action — keeps the strict default.
Both behaviors are now covered by tests.

---

## 7. Pipeline observability (Phase 7)

`reporting.build_ci_pipeline_runs()` — one entry per validation attempt,
built entirely from `ValidationResult`/`DeliveryGateAssessment`/
`BuildArtifact` rows already persisted elsewhere. Reused in three places
so it can never disagree with itself: embedded in `build_report()`
(`trace["ci_pipeline_runs"]`, and in `trace["stages"]`), and exposed
directly at `GET /workflows/{id}/ci/runs`. Verified live, through HTTP,
that both routes return byte-identical data for the same point in time.

---

## 8. GitHub Actions (Phase 2)

`containerize.ci_workflow_yaml()` generates `.github/workflows/ci.yml`
for the **target** repository — lint, type-check, test-with-coverage,
security scan — distinct from the pre-existing `docker.yml` (build +
live container checks). Wired into the same, already-tested injection
point (`_docker_plan_files`/`_append_docker_changes`) that adds Docker
files on first containerization, rather than a new, separate code path.

**Two real bugs found and fixed while building this:**

1. **Bare `on:` is a YAML 1.1 boolean, not a string key.** `yaml.safe_load`
   on the newly-generated template returned `{True: {...}}` instead of
   `{"on": {...}}` — a real, demonstrated parsing hazard for any
   standard YAML tool (GitHub's own parser special-cases it, which is
   exactly why this had gone unnoticed). Found while writing this
   phase's own tests; fixed in **all three** generated-workflow
   templates, including the pre-existing `docker_ci_workflow()`. One
   existing test (`test_containerize.py`) had been written to
   accommodate the bug (`ci[True][...]`) rather than catch it — updated
   to assert the correct, now-fixed behavior.
2. **Missing least-privilege `permissions:`.** Neither generated
   template declared one, meaning each would inherit whatever default
   `GITHUB_TOKEN` permissions the target repository's organization has
   set — potentially broader than needed. Both now explicitly declare
   `contents: read`, the only permission either job needs, verified by
   a dedicated test. (Intent2Deploy's **own** `.github/workflows/ai-devops.yml`
   has the same gap — noted, not fixed: out of this phase's scope.)

Type-checking in the generated workflow is deliberately non-blocking
(`|| true`), matching the local pipeline's own `type_check` stage —
consistency between local and CI behavior was a deliberate choice, not
an oversight.

---

## 9. Scalability and execution safety (Phase 9)

Audited, not rewritten — the existing per-`workflow_id` workspace
isolation, timeout settings, and command allowlist already cover every
new stage, since they all go through the same `run_command`/
`validate_command` path. One finding worth recording: `delete_workflow`'s
cleanup is **generic** — it deletes from any table with a `workflow_id`
column — so every table added across all three phases (including this
one's `BuildArtifact`/`DeliveryGateAssessment`) is cleaned up
automatically, with no code change required. Verified directly: a
workflow with real rows in five evidence tables (including a
hand-constructed `BuildArtifact`, since Docker cannot produce a real one
here) has all five tables empty after deletion.

---

## 10. Tests

```
ORIGINAL baseline (before any of the three increments): 315 tests, 29 failing
FINAL (end of this phase):                              435 tests, 27 failing
Regressions introduced in this phase:                    0 (independently verified against the original baseline)
Pre-existing bugs fixed across all three phases:         2 (both in test_production_validation.py, phase 1)
```

27 remaining failures are the same orphaned plan-revision/insights WIP
identified in the first phase's audit — untouched, unmoved, same
October timestamps as when this work began.

New this phase: `test_environment_config.py` (9), `test_delivery_gate.py`
(11), `test_build_artifacts.py` (5), `test_ci_pipeline_stages.py` (11),
5 new tests in `test_containerize.py`, 2 in `test_reliability_integration_api.py`
extended with 3 CI/CD-specific tests, 1 in `test_feature_branch_workflow.py`,
1 in `test_delete_workflow.py`. Backend lint clean. Frontend: 105
pre-existing type errors (unchanged, all three orphaned files), lint
clean, production build succeeds (493.84 kB).

---

## 11. Security review (Phase 11)

- **Command execution / shell injection**: every new stage goes through
  the existing `run_command`/`validate_command` path — fixed argv,
  `DANGEROUS_TOKENS` scanned before tokenizing, no `shell=True` anywhere.
  No new executable was added to the allowlist; `docker inspect` was
  added to `DOCKER_ALLOWED_SUBCOMMANDS` (read-only metadata only — never
  `run`/`exec`/`rm`).
- **Secret leakage**: `environment_config`'s checks report *that* a key
  is present, never its value. No new code path logs or returns a
  credential.
- **Untrusted repository code**: `mypy` is static-only; `docker inspect`
  only reads metadata of an image the existing, already-reviewed
  `docker build` step produced; `pip install --dry-run` resolves
  third-party PyPI metadata (the same bounded, pre-existing trust
  relationship any `pip install` already carries) and never executes
  the target repository's own code.
- **Approval bypass**: addressed directly above (§6) — every bypass is
  explicit, audited, and justified by a human action that already
  occurred.
- **CI token permissions**: fixed (§8) — both generated target-repo
  workflows now declare least-privilege `contents: read`.
- **One pre-existing, unchanged characteristic flagged, not fixed**:
  `sandbox._sandbox_env()` copies this backend process's full
  environment into subprocess calls, unfiltered. This predates this
  phase (the original `lint`/`unit_tests`/`build` stages already used
  it) and this phase's new stages inherit, rather than introduce, that
  characteristic. Fixing it would change the existing validation
  pipeline's behavior project-wide — outside this phase's scope, and
  flagged here rather than silently left unexamined.

---

## 12. Evaluation (Phase 12)

All six required demonstrations, run live against this repository's
actual demo application, through the real HTTP API, on a fresh database:

**1 — Successful pipeline.** A password-reset change: all 7 real stages
ran (`dependency_install`, `syntax`×2, `lint`, `type_check`,
`unit_tests`, `security`), overall `passed`, workflow reached
`AWAITING_COMMIT_APPROVAL`.

**2 — Pipeline failing because a test fails.** One existing test's
assertion was deliberately mutated (`201` → `599`) in the real isolated
workspace. Result: `unit_tests` `failed`/`exit_code=1`, workflow state
`VALIDATION_FAILED`, delivery gate `BLOCKED` naming the **Regression
Gate** specifically (the test passed on the baseline, fails now — this
is Test Trust Layer F correctly attributing the failure to the change).

**3 — Pipeline blocked by a trust gate, not a test failure.** The
payment/idempotency scenario: every stage passed, `unit_tests` green —
and the Test Trust gate still reports `BLOCK`/`UNVERIFIED` because the
only tests covering this critical-tier change are LLM-generated, and the
delivery gate correctly propagates to `BLOCKED`. This is the exact
scenario the whole Test Trust framework exists to catch.

**4 — Build/artifact workflow.** Docker is not available on this
machine — reported honestly: `docker_build` and `artifact_verification`
both `skipped` with a stated reason, `artifact: null`, never a
placeholder. The persistence logic itself (what happens when Docker
*is* available) is proven separately by the 5 unit tests in §4, since it
cannot be exercised live here.

**5 — A deployment readiness decision.** `NOT_READY`, for the same
reason as #3 — every mock-generated change against this demo repository
lands in the elevated/critical risk tier (it touches auth/order/payment
paths) and mock mode cannot produce independent test evidence for that
tier. This is reported as the honest, structural outcome it is, not
smoothed over: a clean `READY` on this repository would require either
live-LLM-generated independent tests or a standard-tier change, which
mock mode's five scripted strategies cannot produce (see §13).

**6 — A rerun with persisted history.** The failed workflow from #2,
re-validated after fixing the test — mirroring exactly what
`approve_repair` does (increment `repair_attempts`, then re-validate).
Result: **two** distinct, intact pipeline runs — attempt 0 (`failed`,
`unit_tests=failed`) and attempt 1 (`passed`, `unit_tests=passed`) —
neither corrupting the other.

---

## 13. Remaining limitations and what external integration is unverified

- **GitHub integration was exercised with mocked HTTP calls only** (as
  in the prior phase) — no real `GITHUB_TOKEN` was available in this
  environment. The generated workflow YAML was validated for syntax,
  structure and least-privilege permissions, but never actually run on
  GitHub's infrastructure.
- **Docker build/artifact creation was not exercised live** — Docker is
  not running on this machine. The SKIPPED path is proven live; the
  success path is proven only at the unit level, with fakes standing in
  for Docker's own output.
- **Every demonstration against this demo repository in mock mode lands
  in the elevated/critical risk tier and gets BLOCKED or NOT_READY** —
  not a flaw in this phase's work, but a real structural fact worth
  stating plainly: mock mode's five scripted codegen strategies all
  touch auth/order/payment-named files (discovered and documented in the
  prior phase), so a clean `READY` decision on this repository has never
  been demonstrated and would require either a live LLM provider or a
  repository/change that genuinely lands in the standard tier.
- **`approve_commit` remains advisory-only** with respect to the
  delivery gate — consistent with the prior phase's decision and this
  task's own proposed pipeline sequence (which ends at "Readiness
  Decision," not at a new commit-time hard block).
- Priorities beyond what was asked (additional cloud deployment
  adapters, a distributed job queue, Kubernetes) were deliberately not
  built, per the explicit instruction to add only what the system
  actually needs.

What's needed before real production use: a live LLM provider and key,
a real `GITHUB_TOKEN` with appropriate scopes, a running Docker engine,
and calibration of the delivery-gate/readiness thresholds against
real (not mock-generated) changes.
