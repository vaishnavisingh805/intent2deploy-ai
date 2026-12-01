from __future__ import annotations

from enum import Enum


class WorkflowState(str, Enum):
    CREATED = "CREATED"
    INDEXING = "INDEXING"
    INDEXED = "INDEXED"
    PLANNING = "PLANNING"
    PLAN_READY = "PLAN_READY"
    AWAITING_PLAN_APPROVAL = "AWAITING_PLAN_APPROVAL"
    PLAN_REJECTED = "PLAN_REJECTED"
    CHANGES_GENERATING = "CHANGES_GENERATING"
    CHANGES_READY = "CHANGES_READY"
    AWAITING_CHANGE_APPROVAL = "AWAITING_CHANGE_APPROVAL"
    CHANGES_REJECTED = "CHANGES_REJECTED"
    TESTS_GENERATING = "TESTS_GENERATING"
    VALIDATING = "VALIDATING"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    REPAIRING = "REPAIRING"
    VALIDATION_PASSED = "VALIDATION_PASSED"
    AWAITING_COMMIT_APPROVAL = "AWAITING_COMMIT_APPROVAL"
    COMMITTED = "COMMITTED"
    CI_RUNNING = "CI_RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


# Explicit allowed transitions. Any transition not listed here is rejected.
ALLOWED_TRANSITIONS: dict[WorkflowState, set[WorkflowState]] = {
    WorkflowState.CREATED: {WorkflowState.INDEXING, WorkflowState.FAILED},
    WorkflowState.INDEXING: {WorkflowState.INDEXED, WorkflowState.FAILED},
    WorkflowState.INDEXED: {WorkflowState.PLANNING, WorkflowState.FAILED},
    WorkflowState.PLANNING: {WorkflowState.PLAN_READY, WorkflowState.FAILED},
    WorkflowState.PLAN_READY: {WorkflowState.AWAITING_PLAN_APPROVAL, WorkflowState.FAILED},
    WorkflowState.AWAITING_PLAN_APPROVAL: {
        WorkflowState.CHANGES_GENERATING,
        WorkflowState.PLAN_REJECTED,
        WorkflowState.FAILED,
    },
    WorkflowState.PLAN_REJECTED: {WorkflowState.PLANNING, WorkflowState.FAILED},
    WorkflowState.CHANGES_GENERATING: {WorkflowState.CHANGES_READY, WorkflowState.FAILED},
    WorkflowState.CHANGES_READY: {WorkflowState.AWAITING_CHANGE_APPROVAL, WorkflowState.FAILED},
    WorkflowState.AWAITING_CHANGE_APPROVAL: {
        WorkflowState.TESTS_GENERATING,
        WorkflowState.CHANGES_REJECTED,
        WorkflowState.FAILED,
    },
    WorkflowState.CHANGES_REJECTED: {WorkflowState.CHANGES_GENERATING, WorkflowState.FAILED},
    WorkflowState.TESTS_GENERATING: {WorkflowState.VALIDATING, WorkflowState.FAILED},
    WorkflowState.VALIDATING: {
        WorkflowState.VALIDATION_PASSED,
        WorkflowState.VALIDATION_FAILED,
        WorkflowState.FAILED,
    },
    WorkflowState.VALIDATION_FAILED: {
        WorkflowState.REPAIRING,
        WorkflowState.VALIDATING,  # re-run, e.g. after fixing the validation environment
        WorkflowState.AWAITING_COMMIT_APPROVAL,  # user may accept failure and stop, or override
        WorkflowState.FAILED,
    },
    WorkflowState.REPAIRING: {WorkflowState.VALIDATING, WorkflowState.FAILED},
    WorkflowState.VALIDATION_PASSED: {WorkflowState.AWAITING_COMMIT_APPROVAL, WorkflowState.FAILED},
    WorkflowState.AWAITING_COMMIT_APPROVAL: {
        WorkflowState.COMMITTED,
        WorkflowState.FAILED,
    },
    WorkflowState.COMMITTED: {WorkflowState.CI_RUNNING, WorkflowState.COMPLETED, WorkflowState.FAILED},
    WorkflowState.CI_RUNNING: {WorkflowState.COMPLETED, WorkflowState.FAILED},
    WorkflowState.COMPLETED: set(),
    WorkflowState.FAILED: set(),
}


class AuditEventType(str, Enum):
    WORKFLOW_CREATED = "WORKFLOW_CREATED"
    INDEXING_STARTED = "INDEXING_STARTED"
    INDEXING_COMPLETED = "INDEXING_COMPLETED"
    RETRIEVAL_COMPLETED = "RETRIEVAL_COMPLETED"
    PLAN_GENERATED = "PLAN_GENERATED"
    PLAN_APPROVED = "PLAN_APPROVED"
    PLAN_REJECTED = "PLAN_REJECTED"
    PATCH_GENERATED = "PATCH_GENERATED"
    PATCH_APPROVED = "PATCH_APPROVED"
    PATCH_REJECTED = "PATCH_REJECTED"
    TESTS_GENERATED = "TESTS_GENERATED"
    VALIDATION_STARTED = "VALIDATION_STARTED"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    REPAIR_ATTEMPTED = "REPAIR_ATTEMPTED"
    VALIDATION_PASSED = "VALIDATION_PASSED"
    COMMIT_APPROVED = "COMMIT_APPROVED"
    COMMIT_CREATED = "COMMIT_CREATED"
    PUSH_APPROVED = "PUSH_APPROVED"
    PUSH_COMPLETED = "PUSH_COMPLETED"
    PR_APPROVED = "PR_APPROVED"
    PR_CREATED = "PR_CREATED"
    CI_STARTED = "CI_STARTED"
    CI_PASSED = "CI_PASSED"
    CI_FAILED = "CI_FAILED"
    WORKFLOW_COMPLETED = "WORKFLOW_COMPLETED"
    WORKFLOW_FAILED = "WORKFLOW_FAILED"
    AUTO_ANALYSIS_FAILED = "AUTO_ANALYSIS_FAILED"
    WORKFLOW_RESUMED = "WORKFLOW_RESUMED"
    REVISION_REQUESTED = "REVISION_REQUESTED"
    DELIVERY_GATE_OVERRIDDEN = "DELIVERY_GATE_OVERRIDDEN"


class ChunkType(str, Enum):
    FUNCTION = "function"
    CLASS = "class"
    MODULE = "module"
    TEST = "test"
    CONFIG = "config"
    DOC = "doc"
    OTHER = "other"


class Environment(str, Enum):
    LOCAL = "local"
    SANDBOX = "sandbox"
    TEST = "test"
    CI = "ci"  # a workflow's validation/pipeline run, e.g. inside GitHub Actions
    STAGING = "staging"
    # A deployment-target label, not a workflow EXECUTION environment —
    # `workflow.environment` is never set to PREVIEW; it describes the
    # thing `preview.py` deploys (always from the staging branch). Kept on
    # this enum so environment_config/delivery_gate have one shared
    # vocabulary for "which environment" across workflow execution and
    # deployment targets, per the 6-value model this phase asks for.
    PREVIEW = "preview"
    PRODUCTION_SIMULATION = "production-simulation"
    PRODUCTION = "production"  # never permitted by Guardrail 02


ALLOWED_EXECUTION_ENVIRONMENTS = {
    Environment.LOCAL,
    Environment.SANDBOX,
    Environment.TEST,
    Environment.CI,
    Environment.STAGING,
    Environment.PRODUCTION_SIMULATION,
}

#: Environments chaos/deployment may ever target — PREVIEW included
#: because it is itself a non-production deployment target, never a
#: workflow execution context. PRODUCTION is absent and unconditionally
#: excluded elsewhere regardless of configuration (see chaos.safety).
ALLOWED_DEPLOYMENT_ENVIRONMENTS = {
    Environment.LOCAL,
    Environment.SANDBOX,
    Environment.TEST,
    Environment.CI,
    Environment.STAGING,
    Environment.PREVIEW,
    Environment.PRODUCTION_SIMULATION,
}


class GuardrailCategory(str, Enum):
    """The 8 AI-DevOps guardrail categories. This is the ONLY guardrail
    taxonomy in the system — every guardrail check belongs to exactly one
    of these, replacing the earlier flat G01-G18 numbering entirely."""

    SECURITY = "SECURITY"
    INFRASTRUCTURE = "INFRASTRUCTURE"
    CI_CD = "CI_CD"
    DEPLOYMENT = "DEPLOYMENT"
    COST = "COST"
    AI_LLM = "AI_LLM"
    INPUT = "INPUT"
    OUTPUT = "OUTPUT"


class GuardrailStatus(str, Enum):
    PASSED = "PASSED"
    WARNING = "WARNING"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"


class GuardrailAction(str, Enum):
    ALLOW = "ALLOW"
    WARN = "WARN"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    BLOCK = "BLOCK"
    ABORT = "ABORT"


class Severity(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class RiskStatus(str, Enum):
    OPEN = "OPEN"
    MITIGATED = "MITIGATED"
    ACCEPTED = "ACCEPTED"


class ChaosResult(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class ProductionReadinessDecision(str, Enum):
    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    NOT_READY = "NOT_READY"


class PipelineStageStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    SKIPPED = "SKIPPED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


# ---------------------------------------------------------------------------
# Execution status (Part 1): every pipeline stage, test run, mutation run and
# chaos experiment reports one of these. The distinction that matters is
# between "we ran it and it passed" and the several different ways a stage can
# produce no result — those must never collapse into PASSED.
# ---------------------------------------------------------------------------
class ExecutionStatus(str, Enum):
    NOT_RUN = "NOT_RUN"      # never attempted
    SKIPPED = "SKIPPED"      # deliberately not run; reason recorded
    BLOCKED = "BLOCKED"      # a gate/guardrail prevented it from running
    RUNNING = "RUNNING"      # in progress
    PASSED = "PASSED"        # executed, and its assertions held
    FAILED = "FAILED"        # executed, and its assertions did not hold
    TIMED_OUT = "TIMED_OUT"  # exceeded its time budget; result unknown
    ERROR = "ERROR"          # could not execute (tooling/environment fault)
    NOT_SUPPORTED = "NOT_SUPPORTED"  # not implementable against this target


#: Statuses that are evidence of successful execution. Everything else is
#: explicitly NOT success — used by gates so a new status can never silently
#: start counting as a pass.
PASSING_EXECUTION_STATUSES = {ExecutionStatus.PASSED}

#: Statuses meaning "no verdict was produced". A gate must not treat any of
#: these as evidence either for or against correctness.
INCONCLUSIVE_EXECUTION_STATUSES = {
    ExecutionStatus.NOT_RUN,
    ExecutionStatus.SKIPPED,
    ExecutionStatus.BLOCKED,
    ExecutionStatus.RUNNING,
    ExecutionStatus.TIMED_OUT,
    ExecutionStatus.ERROR,
    ExecutionStatus.NOT_SUPPORTED,
}


class TestProvenance(str, Enum):
    """Where a test came from (Part 3.1). Trust differs by origin: a test
    that shipped with the repository is independent evidence about the
    change; a test written by the same model that wrote the implementation
    is not, until it survives independent checks."""

    EXISTING_REPOSITORY = "EXISTING_REPOSITORY"
    LLM_GENERATED = "LLM_GENERATED"
    HUMAN_AUTHORED = "HUMAN_AUTHORED"
    PROPERTY_BASED = "PROPERTY_BASED"
    MUTATION_DERIVED = "MUTATION_DERIVED"
    REGRESSION = "REGRESSION"
    INTEGRATION = "INTEGRATION"
    CONTRACT = "CONTRACT"
    SECURITY = "SECURITY"
    CHAOS = "CHAOS"


#: Provenances that are independent of the model that wrote the
#: implementation under test. Only these can satisfy an independence policy.
INDEPENDENT_PROVENANCES = {
    TestProvenance.EXISTING_REPOSITORY,
    TestProvenance.HUMAN_AUTHORED,
    TestProvenance.PROPERTY_BASED,
    TestProvenance.CONTRACT,
}


class TestOutcome(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"
    XFAILED = "XFAILED"
    XPASSED = "XPASSED"


class TestPhase(str, Enum):
    """Which side of the change a test run observed."""

    BASELINE = "BASELINE"        # the repository before the change
    POST_CHANGE = "POST_CHANGE"  # the workspace after the change


class RegressionClass(str, Enum):
    """Classification of one test by comparing BASELINE to POST_CHANGE —
    the distinction between a failure this change caused and a failure
    that was already there (Part 3 Layer F)."""

    STABLE_PASS = "STABLE_PASS"                    # passed before and after
    REGRESSION = "REGRESSION"                      # passed before, fails now
    PRE_EXISTING_FAILURE = "PRE_EXISTING_FAILURE"  # failed before and after
    FIXED = "FIXED"                                # failed before, passes now
    NEW_TEST_PASS = "NEW_TEST_PASS"                # did not exist before; passes
    NEW_TEST_FAIL = "NEW_TEST_FAIL"                # did not exist before; fails
    REMOVED = "REMOVED"                            # existed before, gone now


class MutantStatus(str, Enum):
    """Outcome of running the test suite against one mutated copy."""

    KILLED = "KILLED"            # some test failed — the defect was detected
    SURVIVED = "SURVIVED"        # all tests passed — the defect went unnoticed
    TIMED_OUT = "TIMED_OUT"      # counted as killed only if policy says so
    NOT_VIABLE = "NOT_VIABLE"    # mutated source does not compile/import
    NOT_COVERED = "NOT_COVERED"  # mutated line is not executed by any test


class HypothesisOutcome(str, Enum):
    """Result of evaluating a chaos experiment's reliability hypothesis."""

    CONFIRMED = "CONFIRMED"
    VIOLATED = "VIOLATED"
    INCONCLUSIVE = "INCONCLUSIVE"


class ChaosExperimentStatus(str, Enum):
    """Lifecycle state of a chaos experiment (Part 5.4). A described or
    generated experiment is never reported as a result."""

    DESIGNED = "DESIGNED"
    READY = "READY"
    EXECUTING = "EXECUTING"
    EXECUTED = "EXECUTED"
    ABORTED = "ABORTED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    NOT_SUPPORTED = "NOT_SUPPORTED"


class ChaosPhase(str, Enum):
    """The three measurement windows of an experiment."""

    BASELINE = "BASELINE"  # steady state before any fault
    FAULT = "FAULT"        # while the fault is injected
    RECOVERY = "RECOVERY"  # after the fault is removed


class TrustLevel(str, Enum):
    """How much the evidence actually supports the change (Part 4).
    Deliberately not a percentage: it is derived from which evidence
    sources produced a verdict, each with a documented formula."""

    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


class GateDecision(str, Enum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"


class DeliveryGateDecision(str, Enum):
    """The CI/CD delivery gate's outcome (Part 6).

    Distinct from the Test Trust gate's `GateDecision` (PASS/WARN/BLOCK):
    this gate answers a broader question — can this change proceed past
    build/artifact creation toward deployment — and needs two states
    GateDecision does not: INCONCLUSIVE (too little evidence exists to
    decide either way) and NOT_RUN (the gate itself was never evaluated).
    Neither of those may ever be reported as READY.
    """

    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    BLOCKED = "BLOCKED"
    INCONCLUSIVE = "INCONCLUSIVE"
    NOT_RUN = "NOT_RUN"


class CIStageStatus(str, Enum):
    """One CI pipeline stage's real outcome. Reuses the same vocabulary
    ExecutionStatus already established, so a CI stage can never silently
    collapse "ran and failed" into "produced no result"."""

    NOT_RUN = "NOT_RUN"
    SKIPPED = "SKIPPED"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    ERROR = "ERROR"


class ArtifactKind(str, Enum):
    DOCKER_IMAGE = "docker_image"
    FRONTEND_BUNDLE = "frontend_bundle"
    PYTHON_PACKAGE = "python_package"
    GENERIC_FILE = "generic_file"


class ConfigValidationStatus(str, Enum):
    """Verdict of app.services.environment_config for one environment."""

    READY = "READY"
    BLOCKED = "BLOCKED"
    NOT_CONFIGURED = "NOT_CONFIGURED"
