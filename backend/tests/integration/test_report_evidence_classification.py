"""Proves the final workflow report distinguishes FACT / INFERRED /
ASSUMPTION / UNKNOWN / UNVERIFIED and surfaces real risk/guardrail/
readiness data — not fabricated."""
from __future__ import annotations

from app.services import orchestrator as orch
from app.services.providers.local_provider import LocalProvider
from app.services.reporting import build_report, report_to_markdown


def test_report_includes_real_risks_guardrails_and_evidence_classification(db_session, demo_repo_copy):
    provider = LocalProvider()
    project = orch.create_project(db_session, "Report Evidence Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Add a password reset feature.", environment="sandbox")
    wf = orch.run_indexing(db_session, wf.id)
    wf = orch.run_planning(db_session, wf.id, provider)
    wf = orch.approve_plan(db_session, wf.id, True)
    wf = orch.run_codegen(db_session, wf.id, provider)
    wf = orch.approve_changes(db_session, wf.id, True)
    wf = orch.run_test_generation(db_session, wf.id, provider)
    wf = orch.run_validation(db_session, wf.id)

    orch.run_risk_analysis(db_session, wf.id)
    orch.run_production_readiness(db_session, wf.id)

    trace = build_report(db_session, wf.id)

    # Real guardrail data, not a fabricated summary.
    assert trace["guardrails"]["total"] > 0
    assert set(trace["guardrails"]["by_category"]).issubset(
        {"SECURITY", "INFRASTRUCTURE", "CI_CD", "DEPLOYMENT", "COST", "AI_LLM", "INPUT", "OUTPUT"}
    )

    # Real risk data.
    assert trace["risks"]
    assert all(r["title"] for r in trace["risks"])

    # Real production-readiness decision with reasons.
    assert trace["production_readiness"]["decision"] in ("READY", "READY_WITH_WARNINGS", "NOT_READY")
    assert trace["production_readiness"]["reasons"]

    # Evidence classification only uses the five allowed labels, and every
    # entry traces back to something real (intent text, a retrieval hit, a
    # plan assumption).
    labels = {item["classification"] for item in trace["evidence_classification"]}
    assert labels.issubset({"FACT", "INFERRED", "ASSUMPTION", "UNKNOWN", "UNVERIFIED"})
    assert any(item["classification"] == "FACT" and item["item"] == "Developer intent" for item in trace["evidence_classification"])
    fact_files = {item["item"] for item in trace["evidence_classification"] if item["classification"] == "FACT"}
    retrieved_files = {f"{e['file']}:{e['start_line']}-{e['end_line']}" for e in trace["evidence"]}
    assert fact_files & retrieved_files or not trace["evidence"]

    markdown = report_to_markdown(trace)
    assert "Evidence Classification" in markdown
    assert "Guardrail Results" in markdown
    assert "Production Readiness — Final Decision" in markdown


# ===========================================================================
# Reliability Integration Phase: Test Trust + Chaos Experiments sections
# ===========================================================================
PAYMENT_INTENT = (
    "Users are sometimes getting duplicate orders when the payment provider times out. "
    "Fix the issue and make the system reliable under payment-provider failures."
)


def test_report_includes_real_test_trust_and_chaos_experiment_evidence(db_session, demo_repo_copy, monkeypatch):
    """The final report must answer the Test Trust / Chaos questions from
    real persisted evidence — the same TrustAssessment and ChaosRun rows
    the dedicated API endpoints serve — never a second computation that
    could silently disagree with them."""
    from app.core.config import settings
    from app.services.chaos import service as chaos_service
    from app.services.verification import service as verification

    monkeypatch.setattr(settings, "mutation_testing_enabled", False)
    monkeypatch.setattr(settings, "chaos_enabled", True)
    monkeypatch.setattr(settings, "chaos_phase_requests", 10)
    monkeypatch.setattr(settings, "chaos_max_concurrency", 4)

    provider = LocalProvider()
    project = orch.create_project(db_session, "Report Trust+Chaos Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, PAYMENT_INTENT, environment="sandbox")
    wf = orch.run_indexing(db_session, wf.id)
    wf = orch.run_planning(db_session, wf.id, provider)
    wf = orch.approve_plan(db_session, wf.id, True)
    wf = orch.run_codegen(db_session, wf.id, provider)
    wf = orch.approve_changes(db_session, wf.id, True)
    wf = orch.run_test_generation(db_session, wf.id, provider)
    wf = orch.run_validation(db_session, wf.id)

    trace = build_report(db_session, wf.id, include_executive_summary=False)

    # ---- Test Trust: matches the persisted TrustAssessment exactly ----
    trust_assessment = verification.latest_assessment(db_session, wf.id)
    assert trust_assessment is not None, "this critical-tier change must have produced a trust assessment"
    assert trace["test_trust"]["available"] is True
    assert trace["test_trust"]["decision"] == trust_assessment.decision
    assert trace["test_trust"]["trust_level"] == trust_assessment.trust_level
    assert trace["test_trust"]["reasons"], "a BLOCK/WARN/PASS decision must always be explained"
    # Provenance must distinguish AI-generated from pre-existing tests.
    provenances = {b["provenance"] for b in trace["test_trust"]["tests"]["by_provenance"]}
    assert provenances, "test provenance must be reported, not omitted"

    # ---- Chaos experiments: matches the persisted ChaosRun rows exactly ----
    persisted_summary = chaos_service.summary(db_session, wf.id)
    assert persisted_summary["executed"] > 0, "a critical-tier change must auto-trigger real chaos experiments"
    assert trace["chaos_experiments"]["summary"] == persisted_summary
    assert len(trace["chaos_experiments"]["runs"]) == persisted_summary["total"]
    assert all("hypothesis" in r and "outcome" in r for r in trace["chaos_experiments"]["runs"])
    # The high-risk fault must never appear among automatically-run experiments.
    assert "CHAOS-PROCESS-KILL" not in {r["experiment_id"] for r in trace["chaos_experiments"]["runs"]}

    # ---- Both sections are reachable the same way every other stage is ----
    assert trace["stages"]["test_trust"] == trace["test_trust"]
    assert trace["stages"]["chaos_experiments"] == trace["chaos_experiments"]

    # ---- What prevents this change from being considered ready must
    #      name the actual blocking evidence, not a generic label. ----
    assert trace["production_readiness_full"]["decision"] in ("READY", "READY_WITH_WARNINGS", "NOT_READY")
    if trust_assessment.decision == "BLOCK":
        assert trace["production_readiness_full"]["decision"] == "NOT_READY"
        assert any("test-trust gate" in r.lower() for r in trace["production_readiness_full"]["reasons"])

    # ---- Missing evidence is stated, not silently absent ----
    categories = {lim["category"] for lim in trace["limitations"]}
    if not trust_assessment.decision == "PASS" or persisted_summary["inconclusive"]:
        assert "test-trust" in categories or "chaos-experiments" in categories


def test_report_states_absence_honestly_when_trust_and_chaos_never_ran(db_session, demo_repo_copy):
    """A workflow that never reached validation must report BOTH sections
    as unavailable with a stated reason — never a fabricated verdict."""
    project = orch.create_project(db_session, "Report No-Evidence Project")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Add a password reset feature.", environment="sandbox")
    wf = orch.run_indexing(db_session, wf.id)

    trace = build_report(db_session, wf.id, include_executive_summary=False)

    assert trace["test_trust"]["available"] is False
    assert trace["test_trust"]["reason"]
    assert trace["chaos_experiments"]["summary"]["total"] == 0
    assert trace["chaos_experiments"]["runs"] == []
    assert trace["chaos_experiments"]["limitations"]
