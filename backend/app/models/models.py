"""SQLModel persistence models.

Every workflow stage, retrieved document, plan, proposed change, test
result, approval decision, metric, and audit event is persisted here so
that refreshing the UI never loses workflow state (master spec §8, §30).
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlmodel import Field, SQLModel

from app.models.enums import Environment, WorkflowState


def gen_id() -> str:
    return uuid.uuid4().hex[:12]


def utcnow() -> datetime:
    return datetime.utcnow()


class Project(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    name: str
    created_at: datetime = Field(default_factory=utcnow)


class Repository(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    project_id: str = Field(foreign_key="project.id", index=True)
    source: str  # local path or git URL as provided by the user
    local_path: str  # resolved absolute local path used for indexing/git ops
    indexed_at: datetime | None = None
    file_count: int = 0
    chunk_count: int = 0
    # Indexed files that are actual source code (not docs/config). 0 after a
    # successful index means the repository is empty for code purposes.
    source_file_count: int = 0
    collection_name: str = ""  # Chroma collection name for this repository

    # Repository Manager metadata. Rows created implicitly by a workflow run
    # stay `managed=False` and are not listed as connected repositories.
    managed: bool = False
    name: str = ""
    kind: str = "local"  # local | github | created
    remote_url: str = ""  # credential-free clone URL (GitHub repositories only)
    is_private: bool = False
    status: str = "ready"  # cloning | indexing | ready | error
    status_detail: str = ""
    connected_at: datetime | None = None


class Workflow(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    project_id: str = Field(foreign_key="project.id", index=True)
    repository_id: str = Field(foreign_key="repository.id", index=True)
    intent: str
    base_branch: str = "main"
    branch_name: str = ""
    test_command: str = ""
    build_command: str = ""
    state: WorkflowState = Field(default=WorkflowState.CREATED)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    repair_attempts: int = 0
    human_intervention_count: int = 0
    environment: Environment = Field(default=Environment.SANDBOX)
    baseline_tests_passed: bool | None = None
    # "existing": change an existing codebase. "greenfield": the repository had
    # no usable source code, so the project is designed and generated from scratch.
    project_mode: str = "existing"
    # A revision is a follow-up workflow that fixes a problem a person found
    # after testing this work (normally on staging).
    revision_of: str | None = Field(default=None, index=True)
    revision_note: str = ""
    revision_attachments: str = "[]"  # JSON list of screenshot file names (see app/services/attachments.py)
    revision_addons: str = "[]"  # JSON list of built-in add-on ids this revision applies (app/services/addons)
    # State the workflow was in when it failed (to resume from there), or
    # "INPUT_REFUSED" when the request itself was blocked (not resumable).
    failed_from: str = ""
    greenfield_design_json: str = ""

    # AI/LLM cost tracking (Part 5 — COST guardrails). Token counts are
    # ESTIMATES derived from real prompt/response text length (chars // 4),
    # never invented; LLMUsage.available is False in mock mode because no
    # provider billing API is involved, so these are clearly an estimate,
    # not exact accounting.
    llm_call_count: int = 0
    llm_estimated_tokens: int = 0
    llm_estimated_cost_usd: float = 0.0

    # Generation provenance — set once, at the first LLM call (planning),
    # from the provider actually used for this workflow. This is what lets
    # a report or the UI say, truthfully, "this workflow's plan/diff/tests
    # were produced by <provider>/<model> in live|mock mode" instead of
    # only ever being inferable from the global LLM_MODE setting, which
    # could change between workflows.
    llm_provider: str = ""
    llm_model: str = ""
    llm_generation_mode: str = ""  # "live" | "mock", set from provider.is_mock
    # Real token usage, captured only when the provider actually reports it
    # (LLMUsage.available=True — true live-API calls only). Kept separate
    # from llm_estimated_tokens above rather than replacing it, since the
    # estimate remains the only figure available in mock mode and for any
    # provider that doesn't report usage.
    llm_real_tokens_available: bool = False
    llm_real_prompt_tokens: int = 0
    llm_real_completion_tokens: int = 0
    llm_real_cost_usd: float = 0.0  # real tokens x the same configured generic rate — not provider-specific pricing

    # Timing (ms), populated as stages complete — used for metrics (§24.7)
    indexing_ms: int | None = None
    retrieval_ms: int | None = None
    planning_ms: int | None = None
    codegen_ms: int | None = None
    testgen_ms: int | None = None
    validation_ms: int | None = None
    total_ms: int | None = None


class AuditEvent(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    event_type: str
    stage: str = ""
    message: str = ""
    metadata_json: str = "{}"
    timestamp: datetime = Field(default_factory=utcnow)


class RetrievedDocument(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    file: str
    start_line: int
    end_line: int
    score: float
    reason: str
    chunk_type: str = "other"
    symbol: str = ""
    retrieval_method: str = "semantic"  # semantic | path | symbol | keyword
    content_preview: str = ""


class Plan(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    summary: str
    assumptions_json: str = "[]"
    acceptance_criteria_json: str = "[]"
    steps_json: str = "[]"
    files_json: str = "[]"
    dependencies_json: str = "[]"
    test_strategy_json: str = "[]"
    risks_json: str = "[]"
    prompt_version: str = ""
    raw_llm_output: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    approved: bool | None = None
    approval_comment: str = ""


class ProposedChange(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    file: str
    operation: str  # create | modify | delete
    reason: str
    patch: str
    confidence: float = 0.6
    risks_json: str = "[]"
    acceptance_criterion: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class ChangeApprovalRecord(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    approved: bool
    comment: str = ""
    timestamp: datetime = Field(default_factory=utcnow)


class GeneratedTest(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    file: str
    content: str
    rationale: str
    category: str = "happy_path"  # happy_path | edge_case | invalid_input | regression | security
    created_at: datetime = Field(default_factory=utcnow)


class ValidationResult(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    stage: str  # syntax | lint | unit_tests | integration_tests | build | security
    status: str  # passed | failed | skipped | error
    duration_ms: int = 0
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    attempt: int = 0  # 0 = initial run, 1..N = repair attempt number
    command: str = ""
    timestamp: datetime = Field(default_factory=utcnow)


class RepairAttempt(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    attempt_number: int
    diagnosis: str
    repair_patch: str
    approved: bool | None = None
    result: str = ""  # passed | failed | pending
    created_at: datetime = Field(default_factory=utcnow)


class GitOperation(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    operation: str  # branch_created | commit | push | pr_created
    detail: str = ""
    ref: str = ""  # commit hash / branch name / PR url
    approved: bool = False
    timestamp: datetime = Field(default_factory=utcnow)


class CIRun(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    provider: str  # local | github_actions
    run_id: str = ""
    status: str = "pending"  # pending | queued | in_progress | success | failure
    url: str = ""
    conclusion: str = ""
    timestamp: datetime = Field(default_factory=utcnow)


class GuardrailCheck(SQLModel, table=True):
    """One evaluation of one guardrail definition against one workflow.

    This is the ONLY guardrail persistence model in the system (it
    replaces the earlier flat `GuardrailEvent`/G01-G18 schema entirely —
    there is no parallel/legacy guardrail table). `guardrail_id` values are
    category-scoped, e.g. "SEC-01", "CICD-07", "AI-05" — see
    `app.services.guardrails.engine.GUARDRAIL_CATALOG` for the full
    definition list.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    guardrail_id: str  # e.g. "SEC-01"
    category: str  # one of GuardrailCategory
    name: str
    description: str = ""
    purpose: str = ""
    trigger_condition: str = ""
    enforcement_point: str = ""  # which orchestrator checkpoint triggered this evaluation
    severity: str = "LOW"  # one of Severity
    status: str = "PASSED"  # one of GuardrailStatus
    action: str = "ALLOW"  # one of GuardrailAction
    evidence_json: str = "[]"
    remediation: str = ""
    configurable_threshold: str = ""  # human-readable description of the active threshold, if any
    enabled: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    evaluated_at: datetime = Field(default_factory=utcnow)


class RiskItem(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    risk_id: str  # e.g. "R1"
    title: str
    component: str = ""
    severity: str = "LOW"  # LOW | MEDIUM | HIGH | CRITICAL
    likelihood: str = "LOW"  # LOW | MEDIUM | HIGH
    blast_radius: str = ""
    detection: str = ""
    mitigation: str = ""
    validation_method: str = ""
    status: str = "OPEN"  # OPEN | MITIGATED | ACCEPTED
    evidence_json: str = "[]"
    source: str = ""  # llm_plan | category_metadata | static_scan
    created_at: datetime = Field(default_factory=utcnow)


class ChaosExperiment(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    experiment_id: str
    target: str
    hypothesis: str
    fault: str
    expected_behavior: str
    observed_behavior: str = ""
    result: str = "NOT_APPLICABLE"  # PASSED | FAILED | NOT_APPLICABLE
    environment: str = "sandbox"
    evidence_json: str = "[]"
    timestamp: datetime = Field(default_factory=utcnow)


class ProductionReadinessAssessment(SQLModel, table=True):
    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    decision: str = "NOT_READY"  # READY | READY_WITH_WARNINGS | NOT_READY
    reasons_json: str = "[]"
    checklist_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)


class Alert(SQLModel, table=True):
    """Something in a running deployment or a production check needs attention."""

    id: str = Field(default_factory=gen_id, primary_key=True)
    severity: str = "WARNING"  # INFO | WARNING | CRITICAL
    source: str = ""  # release | monitor | validation
    deployment: str = Field(default="", index=True)  # e.g. "acme/shop@staging"
    workflow_id: str | None = Field(default=None, index=True)
    title: str = ""
    detail: str = ""
    acknowledged: bool = False
    delivered_to: str = ""  # external channels it was sent to, e.g. "webhook"
    created_at: datetime = Field(default_factory=utcnow, index=True)


# ===========================================================================
# Test Trust framework (Part 3/4)
#
# The problem these tables exist to solve: one model writes the
# implementation and also writes the tests, so a green suite can mean
# "the tests agree with a bug". Nothing here stores a single opaque
# confidence number — each row is a separately-sourced piece of evidence
# with its origin recorded, so a gate decision can be explained and
# re-derived.
# ===========================================================================
class TestCaseRecord(SQLModel, table=True):
    """One test case, as observed in one run of one phase.

    A test appears twice for a change that was baselined: once for
    phase=BASELINE (the repository before the change) and once for
    phase=POST_CHANGE. Comparing the two is what separates a regression
    this change caused from a failure that was already there.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    nodeid: str = Field(index=True)  # pytest node id, e.g. "tests/test_x.py::test_y"
    file: str = ""
    name: str = ""
    phase: str = "POST_CHANGE"  # one of TestPhase
    attempt: int = 0  # 0 = initial run, 1..N = after repair attempt N
    outcome: str = "PASSED"  # one of TestOutcome
    provenance: str = "EXISTING_REPOSITORY"  # one of TestProvenance
    duration_ms: int = 0
    message: str = ""  # failure/error message, truncated
    # Static facts about the test's source, measured by AST analysis
    # (app/services/verification/quality.py) — not a model's opinion.
    assertion_count: int = 0
    # Acceptance criteria this test is traced to (JSON list of criterion ids).
    criteria_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)


class TestRegression(SQLModel, table=True):
    """The BASELINE vs POST_CHANGE verdict for one test (Part 3 Layer F)."""

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    nodeid: str = Field(index=True)
    classification: str = "STABLE_PASS"  # one of RegressionClass
    baseline_outcome: str = ""  # one of TestOutcome, or "" when the test is new
    post_change_outcome: str = ""
    provenance: str = "EXISTING_REPOSITORY"
    message: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class TestQualityFinding(SQLModel, table=True):
    """One deterministic, static finding about one generated test.

    Produced by AST analysis of the test's own source (does it import the
    changed module, does it assert anything, does it mock away the thing
    it claims to verify, is its assertion tautological...). An LLM
    critique may add advisory findings, and those are marked
    `advisory=True` so they can never be the sole reason a gate blocks.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    test_file: str = ""
    nodeid: str = ""
    rule_id: str = ""  # e.g. "TQ-NO-ASSERTION"
    rule_name: str = ""
    severity: str = "LOW"  # one of Severity
    detail: str = ""
    evidence_json: str = "[]"  # source lines / symbols the rule matched on
    advisory: bool = False  # True = LLM-sourced signal, never gate-authoritative
    created_at: datetime = Field(default_factory=utcnow)


class AcceptanceCriterion(SQLModel, table=True):
    """A single checkable statement derived from the developer's intent
    (Part 3 Layer C), independent of the implementation.

    Tests are traced to criteria so the report can answer "which of the
    things we actually asked for is verified by an executed test?" rather
    than "how many tests passed".
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    criterion_id: str = ""  # e.g. "AC1"
    text: str = ""
    source: str = "intent_rules"  # intent_rules | plan | llm
    category: str = "behavioral"  # behavioral | compatibility | security | reliability
    # Node ids of tests traced to this criterion, and whether any of them
    # actually executed and passed.
    verified_by_json: str = "[]"
    status: str = "NOT_RUN"  # one of ExecutionStatus
    created_at: datetime = Field(default_factory=utcnow)


class ChangedLineCoverage(SQLModel, table=True):
    """Executed-line coverage restricted to the lines this change touched.

    Whole-repository coverage says little about a change; what matters is
    whether the new/modified lines were actually executed by a test.
    Rows are written only from a real coverage.py measurement — when
    coverage could not be measured, no row is written and the gate
    reports the metric as unavailable rather than 0%.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    file: str = ""
    changed_lines_json: str = "[]"       # line numbers the patch added/modified
    covered_lines_json: str = "[]"       # of those, the ones a test executed
    missing_lines_json: str = "[]"
    changed_branches: int = 0
    covered_branches: int = 0
    measured_by: str = "coverage.py"
    created_at: datetime = Field(default_factory=utcnow)


class MutationRun(SQLModel, table=True):
    """One mutation-testing session over the changed code (Part 3 Layer E).

    Always executed against an isolated copy of the workspace — the
    original repository is never mutated.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    status: str = "NOT_RUN"  # one of ExecutionStatus
    engine: str = "ast-mutation-v1"
    target_files_json: str = "[]"
    test_command: str = ""
    generated: int = 0
    killed: int = 0
    survived: int = 0
    timed_out: int = 0
    not_viable: int = 0
    not_covered: int = 0
    duration_ms: int = 0
    # mutation_score = killed / (killed + survived); None when that
    # denominator is 0, never defaulted to 0 or 100.
    mutation_score: float | None = None
    skip_reason: str = ""
    workspace_path: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Mutant(SQLModel, table=True):
    """One deliberately introduced defect and whether the tests caught it."""

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    run_id: str = Field(foreign_key="mutationrun.id", index=True)
    mutant_id: str = ""  # e.g. "M07"
    file: str = ""
    line: int = 0
    operator: str = ""  # e.g. "comparison-operator", "remove-validation"
    description: str = ""
    original_source: str = ""
    mutated_source: str = ""
    status: str = "SURVIVED"  # one of MutantStatus
    killed_by_json: str = "[]"  # node ids of the tests that failed on it
    duration_ms: int = 0
    created_at: datetime = Field(default_factory=utcnow)


class TrustAssessment(SQLModel, table=True):
    """The evidence-based verdict on whether the tests justify proceeding
    (Part 4). Every metric carries its own formula and source so the
    decision is reproducible and explainable; there is no single
    LLM-produced confidence score anywhere in it."""

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    attempt: int = 0
    trust_level: str = "INSUFFICIENT_EVIDENCE"  # one of TrustLevel
    decision: str = "BLOCK"  # one of GateDecision
    policy_name: str = "default"
    risk_tier: str = "standard"  # standard | elevated | critical
    metrics_json: str = "{}"   # {metric: {value, formula, source, available}}
    reasons_json: str = "[]"   # human-readable, ordered, each tied to a metric
    unverified_json: str = "[]"  # behaviour the evidence does NOT cover
    waived_by: str = ""
    waiver_reason: str = ""
    created_at: datetime = Field(default_factory=utcnow)


# ===========================================================================
# Chaos engineering (Part 5/6)
#
# ChaosExperiment (above) holds the static resilience scan kept from the
# earlier build. The tables below record experiments that were actually
# EXECUTED against a running service, with measurements from three
# distinct windows (baseline / fault / recovery).
# ===========================================================================
class ChaosRun(SQLModel, table=True):
    """One executed (or refused) chaos experiment."""

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    experiment_id: str = ""  # catalog id, e.g. "CHAOS-PROCESS-KILL"
    name: str = ""
    target: str = ""
    fault_type: str = ""
    category: str = ""  # network | dependency | database | application | load
    hypothesis: str = ""
    expected_behavior: str = ""
    status: str = "DESIGNED"  # one of ChaosExperimentStatus
    outcome: str = "INCONCLUSIVE"  # one of HypothesisOutcome
    # Why the experiment ended as it did, in terms of the measurements.
    explanation: str = ""
    observed_behavior: str = ""

    environment: str = "sandbox"
    # Safety envelope actually applied to this run.
    blast_radius: str = ""
    duration_seconds: float = 0.0
    max_duration_seconds: float = 0.0
    intensity: str = ""
    safety_constraints_json: str = "[]"
    abort_reason: str = ""
    aborted: bool = False
    requires_approval: bool = False
    approved_by: str = ""

    # Recovery verification
    recovered: bool | None = None
    time_to_detect_ms: int | None = None
    time_to_recover_ms: int | None = None

    # Reproducibility
    target_url: str = ""
    target_description: str = ""
    code_version: str = ""  # branch@sha of the code under test
    config_json: str = "{}"
    evidence_json: str = "[]"
    log_excerpt: str = ""
    skip_reason: str = ""

    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class ChaosMeasurement(SQLModel, table=True):
    """Measured reliability metrics for one phase of one chaos run.

    Only metrics that were genuinely observed are written. A metric that
    the available instrumentation cannot produce is absent, not zero.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    run_id: str = Field(foreign_key="chaosrun.id", index=True)
    phase: str = "BASELINE"  # one of ChaosPhase
    requests_sent: int = 0
    requests_succeeded: int = 0
    requests_failed: int = 0
    server_errors: int = 0    # 5xx
    client_errors: int = 0    # 4xx — often the CORRECT answer under fault
    connection_errors: int = 0
    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None
    latency_p99_ms: float | None = None
    throughput_rps: float | None = None
    duration_ms: int = 0
    # Experiment-specific observations, e.g. duplicate_charges, records_lost.
    observations_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)


# ===========================================================================
# CI/CD and Production Delivery (CI/CD Engineering phase)
#
# These tables extend ValidationResult (already real per-stage execution
# evidence) with the two things it does not capture: a durable build
# artifact record, and the environment-readiness/delivery-gate verdict
# that decides whether an artifact may proceed toward deployment.
# ===========================================================================
class BuildArtifact(SQLModel, table=True):
    """One real build output, associated with the pipeline run that
    produced it (workflow_id + attempt), never confused across runs.

    Created only after a genuine build step succeeded — a Docker image
    that was actually built and inspected, a frontend bundle that was
    actually written to disk. Never a placeholder row.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    attempt: int = 0  # which validation/repair attempt produced this artifact
    kind: str = "docker_image"  # one of ArtifactKind
    name: str = ""  # e.g. "i2d-validate-<workflow>" or "frontend-dist"
    reference: str = ""  # docker image tag, or a path relative to the workspace
    digest: str = ""  # sha256 of the artifact's real content (image ID or file hash)
    size_bytes: int | None = None
    source_stage: str = ""  # which CI stage produced it, e.g. "docker_build"
    verified: bool = False  # whether artifact_verification actually re-inspected it
    verification_detail: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class DeliveryGateAssessment(SQLModel, table=True):
    """The CI/CD delivery gate's verdict for one pipeline run (Part 6).

    Distinct from ProductionReadinessAssessment: readiness answers "is
    this workflow ready to commit/release"; this gate answers the
    narrower, CI/CD-specific question "may this attempt's build artifact
    proceed toward a deployment", by combining readiness with
    environment-configuration and artifact evidence that readiness does
    not itself hold.
    """

    id: str = Field(default_factory=gen_id, primary_key=True)
    workflow_id: str = Field(foreign_key="workflow.id", index=True)
    attempt: int = 0
    decision: str = "NOT_RUN"  # one of DeliveryGateDecision
    target_environment: str = ""  # one of Environment, the deployment target evaluated
    reasons_json: str = "[]"
    evidence_json: str = "{}"  # {metric_name: value}, mirrors the Test Trust metric pattern
    created_at: datetime = Field(default_factory=utcnow)
