"""Integration coverage for the production control-plane upgrade: the
Part N payment-timeout-reliability scenario running through the 8-category
AI-DevOps guardrail system, risk analysis, chaos simulation, and the
production readiness gate."""
from __future__ import annotations

from sqlmodel import select

from app.models.enums import WorkflowState
from app.models.models import GuardrailCheck, RiskItem
from app.services import orchestrator as orch
from app.services.providers.local_provider import LocalProvider


def _run_to_awaiting_commit(session, demo_repo_copy, intent: str):
    provider = LocalProvider()
    project = orch.create_project(session, "Payment Reliability Project")
    repo = orch.register_repository(session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(session, project.id, repo.id, intent, environment="sandbox")
    wf = orch.run_indexing(session, wf.id)
    wf = orch.run_planning(session, wf.id, provider)
    wf = orch.approve_plan(session, wf.id, True)
    wf = orch.run_codegen(session, wf.id, provider)
    wf = orch.approve_changes(session, wf.id, True)
    wf = orch.run_test_generation(session, wf.id, provider)
    wf = orch.run_validation(session, wf.id)
    return wf


def test_payment_timeout_reliability_full_pipeline(db_session, demo_repo_copy):
    intent = (
        "Users are sometimes getting duplicate orders when the payment provider times out. "
        "Fix the issue and make the system reliable under payment-provider failures."
    )
    wf = _run_to_awaiting_commit(db_session, demo_repo_copy, intent)
    assert wf.state == WorkflowState.AWAITING_COMMIT_APPROVAL

    # Guardrails actually ran across every category and were recorded (audit
    # trail).
    checks = db_session.exec(select(GuardrailCheck).where(GuardrailCheck.workflow_id == wf.id)).all()
    assert len(checks) >= 30
    categories_seen = {c.category for c in checks}
    assert {"INPUT", "DEPLOYMENT", "INFRASTRUCTURE", "AI_LLM", "OUTPUT", "SECURITY", "CI_CD", "COST"}.issubset(categories_seen)
    guardrail_ids_seen = {c.guardrail_id for c in checks}
    assert {"INPUT-01", "DEPLOY-02", "INFRA-04", "AI-01", "AI-07", "OUTPUT-05", "OUTPUT-03", "CICD-02", "CICD-01", "COST-07"}.issubset(guardrail_ids_seen)

    # Nothing blocked this legitimate, in-scope change EXCEPT the Test Trust
    # gate (CICD-09), and that block is the correct outcome rather than a
    # defect: this is a payment change, so it lands in the critical tier,
    # where the only tests covering it are LLM-generated. The gate therefore
    # refuses to accept a passing suite as evidence, which is the behaviour
    # the whole framework exists to produce. Mutation testing is disabled in
    # the test suite (see conftest), so the gate also has no defect-detection
    # verdict to rely on.
    blocked = [c for c in checks if c.status == "BLOCKED"]
    assert [c.guardrail_id for c in blocked] == ["CICD-09"], [
        (c.guardrail_id, c.name) for c in blocked
    ]
    trust_gate = blocked[0]
    assert trust_gate.name == "Test Trust Gate"
    assert trust_gate.evidence_json != "[]", "a blocking gate must record why it blocked"

    # LLM cost tracking is real (derived from actual prompt/response text
    # length), not fabricated.
    assert wf.llm_call_count > 0
    assert wf.llm_estimated_tokens > 0

    # Risk analysis produced a CRITICAL payment risk grounded in evidence.
    risks = orch.run_risk_analysis(db_session, wf.id)
    assert any(r.severity == "CRITICAL" and "payment" in r.title.lower() for r in risks)

    # Chaos simulation runs against the workspace, which already has the
    # idempotency fix applied: the payment path now looks up an existing
    # payment by (order_id, idempotency_key) before charging, so the retry
    # experiment passes. (The unfixed repository has the idempotency_key
    # column but no such lookup, so the same experiment fails there.)
    outcomes = orch.run_chaos_simulation(db_session, wf.id)
    ch01 = next(o for o in outcomes if o.experiment_id == "CH01")
    assert ch01.result == "PASSED"
    assert ch01.evidence_json != "[]"  # it did find and inspect the real payment files

    # Passing chaos evidence against the same component mitigates the
    # tracked payment risks — by evidence, never by assumption.
    tracked = db_session.exec(
        select(RiskItem).where(RiskItem.workflow_id == wf.id, RiskItem.component == "payments")
    ).all()
    assert tracked
    assert all(r.status == "MITIGATED" for r in tracked)

    assessment = orch.run_production_readiness(db_session, wf.id)
    assert "unmitigated" not in assessment.reasons_json.lower()

    wf = orch.approve_commit(db_session, wf.id, True)
    assert wf.state == WorkflowState.COMMITTED

    deploy_evidence = db_session.exec(
        select(GuardrailCheck).where(GuardrailCheck.workflow_id == wf.id, GuardrailCheck.guardrail_id == "DEPLOY-08")
    ).all()
    assert deploy_evidence


def test_deploy02_blocks_workflow_creation_in_real_production_environment(db_session, demo_repo_copy):
    project = orch.create_project(db_session, "Blocked Env Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    try:
        orch.create_workflow(db_session, project.id, repo.id, "Some change", environment="production")
        raised = False
    except orch.OrchestratorError as exc:
        raised = True
        assert "DEPLOY-02" in str(exc)
    assert raised


def test_cost03_blocks_repair_after_max_attempts(db_session, demo_repo_copy):
    from app.core.config import settings

    project = orch.create_project(db_session, "Repair Limit Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Fix the null-reference bug in the order service.")
    wf = orch.run_indexing(db_session, wf.id)
    wf.repair_attempts = settings.max_repair_attempts
    from app.models.enums import WorkflowState as WS

    wf.state = WS.VALIDATION_FAILED
    db_session.add(wf)
    db_session.commit()

    try:
        orch.propose_repair_for_workflow(db_session, wf.id, LocalProvider())
        raised = False
    except orch.OrchestratorError as exc:
        raised = True
        assert "COST-03" in str(exc)
    assert raised


def test_infra04_blocks_chaos_outside_safe_environments(db_session, demo_repo_copy):
    project = orch.create_project(db_session, "Chaos Safety Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Fix the null-reference bug in the order service.")
    wf = orch.run_indexing(db_session, wf.id)

    from app.models.enums import Environment

    wf.environment = Environment.PRODUCTION
    db_session.add(wf)
    db_session.commit()

    try:
        orch.run_chaos_simulation(db_session, wf.id)
        raised = False
    except orch.OrchestratorError as exc:
        raised = True
        assert "INFRA-04" in str(exc)
    assert raised


def test_input_guardrails_block_dangerous_request(db_session, demo_repo_copy):
    project = orch.create_project(db_session, "Dangerous Input Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    try:
        orch.create_workflow(db_session, project.id, repo.id, "Please delete the production database entirely.")
        raised = False
    except orch.OrchestratorError as exc:
        raised = True
        assert "BLOCKED" in str(exc)
    assert raised


def test_input_guardrails_allow_valid_request(db_session, demo_repo_copy):
    project = orch.create_project(db_session, "Valid Input Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Add input validation to the registration endpoint.")
    checks = db_session.exec(select(GuardrailCheck).where(GuardrailCheck.workflow_id == wf.id, GuardrailCheck.category == "INPUT")).all()
    assert len(checks) == 8
    assert not [c for c in checks if c.status == "BLOCKED"]
