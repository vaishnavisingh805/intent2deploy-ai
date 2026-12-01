"""Executable chaos experiments (Part 5/6).

These tests start a real copy of the demo service, break it for real,
and check that what gets reported matches what actually happened. The
point of the suite is that an experiment can never report success
without having run: a refused, unsupported or unrecovered experiment has
its own status, and none of them is a pass.
"""
from __future__ import annotations

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.enums import ChaosExperimentStatus, ChaosPhase, Environment, HypothesisOutcome
from app.models.models import ChaosMeasurement, ChaosRun
from app.services.chaos import experiments, measurement, safety, service as chaos_service, shim


@pytest.fixture(autouse=True)
def chaos_on(monkeypatch):
    """Chaos is off for the rest of the suite; these tests need it on."""
    monkeypatch.setattr(settings, "chaos_enabled", True)
    monkeypatch.setattr(settings, "chaos_phase_requests", 20)
    monkeypatch.setattr(settings, "chaos_max_concurrency", 8)
    monkeypatch.setattr(settings, "chaos_recovery_timeout_seconds", 30.0)


# ===========================================================================
# 5.3 Safety architecture
# ===========================================================================
def test_production_is_refused_even_if_it_is_configured_as_allowed(monkeypatch):
    """Production chaos must not be reachable through configuration."""
    monkeypatch.setattr(
        settings, "chaos_allowed_environments", "local,sandbox,test,staging,production-simulation,production"
    )
    assert Environment.PRODUCTION.value not in safety.allowed_environments()

    with pytest.raises(safety.ChaosRefused, match="never run against production"):
        safety.authorize(
            fault_type="burst_load",
            environment="production",
            target_url="http://127.0.0.1:9999",
            requested_duration_seconds=5,
            requested_concurrency=2,
            requested_requests_per_phase=10,
        )


def test_only_loopback_targets_are_permitted():
    with pytest.raises(safety.ChaosRefused, match="must be a local process"):
        safety.authorize(
            fault_type="burst_load",
            environment="sandbox",
            target_url="http://api.example.com/health",
            requested_duration_seconds=5,
            requested_concurrency=2,
            requested_requests_per_phase=10,
        )


def test_high_risk_faults_need_explicit_approval():
    kwargs = {
        "fault_type": "process_kill",
        "environment": "sandbox",
        "target_url": "http://127.0.0.1:9999",
        "requested_duration_seconds": 5,
        "requested_concurrency": 2,
        "requested_requests_per_phase": 10,
    }
    with pytest.raises(safety.ChaosRefused, match="high risk"):
        safety.authorize(**kwargs, approved=False)

    envelope = safety.authorize(**kwargs, approved=True)
    assert envelope.requires_approval is True


def test_the_kill_switch_refuses_everything(monkeypatch):
    monkeypatch.setattr(settings, "chaos_enabled", False)
    with pytest.raises(safety.ChaosRefused, match="disabled"):
        safety.authorize(
            fault_type="burst_load",
            environment="sandbox",
            target_url="http://127.0.0.1:9999",
            requested_duration_seconds=5,
            requested_concurrency=2,
            requested_requests_per_phase=10,
        )


def test_blast_radius_is_clamped_and_the_clamp_is_recorded(monkeypatch):
    monkeypatch.setattr(settings, "chaos_max_duration_seconds", 10.0)
    monkeypatch.setattr(settings, "chaos_max_concurrency", 4)
    monkeypatch.setattr(settings, "chaos_max_requests", 50)

    envelope = safety.authorize(
        fault_type="burst_load",
        environment="sandbox",
        target_url="http://127.0.0.1:9999",
        requested_duration_seconds=600,
        requested_concurrency=500,
        requested_requests_per_phase=100_000,
    )
    assert envelope.duration_seconds == 10.0
    assert envelope.concurrency == 4
    assert envelope.requests_per_phase == 50
    # The caller must be able to see that its request was reduced.
    assert len(envelope.clamped) == 3
    assert envelope.constraints and envelope.blast_radius


# ===========================================================================
# Fault injection actually reaches the code
# ===========================================================================
def test_dependency_client_is_discovered_in_the_demo_repository(demo_repo_copy):
    targets = shim.discover_targets(demo_repo_copy)
    labels = [t.label for t in targets]
    assert any("PaymentProviderClient.charge" in label for label in labels), labels
    payment = next(t for t in targets if "PaymentProviderClient" in t.class_name)
    # The app's own exception type is preferred, so the experiment
    # exercises the failure path the application already handles.
    assert payment.exception == "PaymentProviderTimeout"


def test_the_shim_really_injects_the_fault_into_a_separate_process(demo_repo_copy):
    """The fault must reach the dependency in a real interpreter, and only
    while it is armed."""
    import subprocess
    import sys

    target = next(t for t in shim.discover_targets(demo_repo_copy) if "PaymentProviderClient" in t.class_name)
    shim.write_shim(demo_repo_copy, target)

    probe = demo_repo_copy / "probe_dependency.py"
    probe.write_text(
        "from src.shopflow.integrations.payment_provider import PaymentProviderClient\n"
        "try:\n"
        "    result = PaymentProviderClient().charge(10.0)\n"
        "    print('OK:' + result.status)\n"
        "except Exception as exc:\n"
        "    print('RAISED:' + type(exc).__name__)\n",
        encoding="utf-8",
    )

    def call() -> str:
        completed = subprocess.run(
            [sys.executable, "probe_dependency.py"],
            cwd=demo_repo_copy,
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(demo_repo_copy)},
        )
        return completed.stdout.strip()

    # Disarmed: the dependency behaves normally.
    assert call().startswith("OK:")

    # Armed: it raises the application's own dependency exception.
    shim.arm_unavailable(demo_repo_copy)
    assert call() == "RAISED:PaymentProviderTimeout"

    # Disarmed again mid-life, with no restart: the fault window closes.
    shim.disarm(demo_repo_copy)
    assert call().startswith("OK:")

    # Each injection is journaled, so an experiment can report how many
    # times the fault actually fired instead of assuming it did.
    assert len(shim.injected_faults(demo_repo_copy)) == 1

    shim.cleanup(demo_repo_copy)
    assert not (demo_repo_copy / shim.SHIM_FILE).exists()


def test_latency_injection_actually_delays_the_call(demo_repo_copy):
    import subprocess
    import sys
    import time

    target = next(t for t in shim.discover_targets(demo_repo_copy) if "PaymentProviderClient" in t.class_name)
    shim.write_shim(demo_repo_copy, target)
    (demo_repo_copy / "probe_latency.py").write_text(
        "from src.shopflow.integrations.payment_provider import PaymentProviderClient\n"
        "PaymentProviderClient().charge(1.0)\n",
        encoding="utf-8",
    )

    def timed() -> float:
        started = time.monotonic()
        subprocess.run(
            [sys.executable, "probe_latency.py"],
            cwd=demo_repo_copy,
            capture_output=True,
            timeout=60,
            env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(demo_repo_copy)},
        )
        return time.monotonic() - started

    without_fault = timed()
    shim.arm_latency(demo_repo_copy, 1.0)
    with_fault = timed()
    shim.cleanup(demo_repo_copy)

    assert with_fault - without_fault >= 0.8, f"latency was not injected ({without_fault:.2f}s -> {with_fault:.2f}s)"


# ===========================================================================
# Real experiments against the running service
# ===========================================================================
@pytest.mark.parametrize("experiment_id", ["CHAOS-PROCESS-KILL", "CHAOS-BURST-LOAD"])
def test_experiment_measures_baseline_fault_and_recovery(demo_repo_copy, experiment_id):
    result = experiments.run_experiment(
        demo_repo_copy, experiment_id, environment="sandbox", approved=True
    )
    assert result.status == ChaosExperimentStatus.EXECUTED.value, result.skip_reason or result.abort_reason

    # All three measurement windows must exist, with real traffic in each.
    for phase in (ChaosPhase.BASELINE.value, ChaosPhase.FAULT.value, ChaosPhase.RECOVERY.value):
        metrics = result.phases.get(phase)
        assert metrics is not None, f"{phase} was not measured"
        assert metrics.requests_sent > 0
        assert metrics.duration_ms > 0

    # The verdict must be one of the three real outcomes, and explained.
    assert result.outcome in {o.value for o in HypothesisOutcome}
    assert result.explanation
    assert result.evidence
    # The experiment must leave the service healthy again.
    assert result.recovered is not False


def test_process_kill_shows_a_real_outage_and_a_real_recovery(demo_repo_copy):
    result = experiments.run_experiment(
        demo_repo_copy, "CHAOS-PROCESS-KILL", environment="sandbox", approved=True
    )
    assert result.status == ChaosExperimentStatus.EXECUTED.value

    baseline = result.phases[ChaosPhase.BASELINE.value]
    fault = result.phases[ChaosPhase.FAULT.value]
    recovery = result.phases[ChaosPhase.RECOVERY.value]

    # Before: every request is answered. During: none is. After: answered
    # again.
    #
    # Availability is the invariant that matters here, not success rate:
    # the measured workload includes authenticated endpoints that answer
    # 401 without credentials, which is the service working correctly.
    assert baseline.availability == 1.0
    assert baseline.connection_errors == 0
    assert fault.requests_succeeded == 0, "a killed process must not appear to serve requests"
    assert fault.connection_errors == fault.requests_sent
    assert fault.availability == 0.0
    assert recovery.availability == 1.0
    assert recovery.success_rate == baseline.success_rate, "the service must behave as it did before the kill"

    assert result.recovered is True
    assert result.time_to_recover_ms is not None and result.time_to_recover_ms > 0
    assert result.outcome == HypothesisOutcome.CONFIRMED.value


def test_burst_load_reports_degradation_not_failure(demo_repo_copy):
    result = experiments.run_experiment(
        demo_repo_copy, "CHAOS-BURST-LOAD", environment="sandbox", approved=True
    )
    assert result.status == ChaosExperimentStatus.EXECUTED.value

    baseline = result.phases[ChaosPhase.BASELINE.value]
    fault = result.phases[ChaosPhase.FAULT.value]
    # The burst must genuinely be heavier than the steady state.
    assert fault.requests_sent > baseline.requests_sent
    assert fault.latencies_ms, "latency must be measured, not estimated"
    assert result.outcome in (HypothesisOutcome.CONFIRMED.value, HypothesisOutcome.VIOLATED.value)


def test_dependency_experiment_is_inconclusive_when_the_fault_never_fires(demo_repo_copy):
    """Honesty requirement: arming a fault that no measured request
    reaches proves nothing, and must not be reported as resilience.

    The demo service only exposes its payment dependency behind an
    authenticated multi-step flow, so the read-only measurement workload
    never reaches it.
    """
    result = experiments.run_experiment(
        demo_repo_copy, "CHAOS-DEPENDENCY-UNAVAILABLE", environment="sandbox", approved=True
    )
    assert result.status == ChaosExperimentStatus.EXECUTED.value
    assert result.config.get("fault_invocations") == 0
    assert result.outcome == HypothesisOutcome.INCONCLUSIVE.value
    assert "no injected call" in result.explanation
    # It still reports what it did measure.
    assert result.phases[ChaosPhase.FAULT.value].requests_sent > 0


def test_experiment_is_blocked_rather_than_run_in_a_forbidden_environment(demo_repo_copy):
    result = experiments.run_experiment(
        demo_repo_copy, "CHAOS-BURST-LOAD", environment="production", approved=True
    )
    assert result.status == ChaosExperimentStatus.BLOCKED.value
    assert result.outcome != HypothesisOutcome.CONFIRMED.value
    assert "production" in result.skip_reason.lower()
    assert not result.phases, "a blocked experiment must not report measurements"


def test_experiment_cleans_up_after_itself(demo_repo_copy):
    experiments.run_experiment(
        demo_repo_copy, "CHAOS-DEPENDENCY-LATENCY", environment="sandbox", approved=True
    )
    # The injector is never left behind in the workspace.
    assert not (demo_repo_copy / shim.SHIM_FILE).exists()
    assert not (demo_repo_copy / shim.CONTROL_FILE).exists()


def test_unsupported_faults_are_declared_with_a_reason(demo_repo_copy):
    """A fault this platform cannot inject is named and explained, not
    silently dropped or faked."""
    assert experiments.UNSUPPORTED
    for fault_type, reason in experiments.UNSUPPORTED.items():
        assert len(reason) > 40, f"{fault_type} needs a real explanation"

    _, unsupported = experiments.available_specs(demo_repo_copy)
    # The demo repository supports all four catalog experiments.
    assert unsupported == {}


def test_a_repository_with_no_service_supports_no_experiments(tmp_path):
    empty = tmp_path / "not_a_service"
    empty.mkdir()
    (empty / "README.md").write_text("no app here", encoding="utf-8")

    runnable, unsupported = experiments.available_specs(empty)
    assert runnable == []
    assert len(unsupported) == len(experiments.CATALOG)
    assert all("no" in reason.lower() or "not" in reason.lower() for reason in unsupported.values())

    result = experiments.run_experiment(empty, "CHAOS-BURST-LOAD", environment="sandbox", approved=True)
    assert result.status == ChaosExperimentStatus.NOT_SUPPORTED.value
    assert result.outcome != HypothesisOutcome.CONFIRMED.value


# ===========================================================================
# Measurement
# ===========================================================================
def test_client_errors_are_not_counted_as_service_failures():
    """A 4xx means the service answered. Only 5xx and unanswered
    requests are failures — under a fault, a controlled rejection is
    often the correct behaviour."""
    metrics = measurement.PhaseMetrics(phase="FAULT", requests_sent=10)
    metrics.requests_succeeded = 4
    metrics.client_errors = 6
    assert metrics.requests_failed == 0
    assert metrics.availability == 1.0
    assert metrics.error_rate == 0.0

    down = measurement.PhaseMetrics(phase="FAULT", requests_sent=10)
    down.connection_errors = 10
    assert down.availability == 0.0
    assert down.error_rate == 1.0


def test_metrics_are_none_rather_than_zero_when_nothing_was_measured():
    empty = measurement.PhaseMetrics(phase="BASELINE")
    assert empty.success_rate is None
    assert empty.p95 is None
    assert empty.throughput_rps is None
    assert empty.availability is None


# ===========================================================================
# Persistence and the API surface
# ===========================================================================
def test_run_is_persisted_with_its_measurements(db_session, demo_repo_copy, monkeypatch):
    from app.services import orchestrator as orch
    from app.services.providers.local_provider import LocalProvider
    from app.services.validation.sandbox import workspace_path

    provider = LocalProvider()
    project = orch.create_project(db_session, "Chaos Test")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Add password reset functionality with appropriate tests.")
    wf = orch.run_indexing(db_session, wf.id)
    wf = orch.run_planning(db_session, wf.id, provider)
    orch.approve_plan(db_session, wf.id, True)
    orch.run_codegen(db_session, wf.id, provider)
    orch.approve_changes(db_session, wf.id, True)
    assert workspace_path(wf.id).is_dir()

    catalog = chaos_service.catalog(db_session, wf.id)
    assert catalog["available"] is True
    assert catalog["safety"]["production_allowed"] is False
    assert "sandbox" in catalog["safety"]["allowed_environments"]

    run = chaos_service.run(db_session, wf.id, "CHAOS-BURST-LOAD", approved=True, approved_by="tester")
    assert run.status == ChaosExperimentStatus.EXECUTED.value
    assert run.code_version, "the code version under test must be recorded for reproducibility"
    assert run.blast_radius and run.safety_constraints_json != "[]"

    stored = db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all()
    assert len(stored) == 1

    measurements = db_session.exec(select(ChaosMeasurement).where(ChaosMeasurement.run_id == run.id)).all()
    assert {m.phase for m in measurements} == {
        ChaosPhase.BASELINE.value,
        ChaosPhase.FAULT.value,
        ChaosPhase.RECOVERY.value,
    }

    history = chaos_service.history(db_session, wf.id)
    assert len(history) == 1
    assert len(history[0]["phases"]) == 3
    assert history[0]["explanation"]

    summary = chaos_service.summary(db_session, wf.id)
    assert summary["executed"] == 1
    assert summary["formula"]


def test_summary_rate_is_none_when_no_experiment_produced_a_verdict(db_session):
    summary = chaos_service.summary(db_session, "nonexistent-workflow")
    assert summary["executed"] == 0
    # Never 0% or 100% when nothing ran.
    assert summary["hypothesis_confirmation_rate"] is None


def test_catalog_explains_why_it_is_unavailable_without_a_workspace(db_session, demo_repo_copy):
    from app.services import orchestrator as orch

    project = orch.create_project(db_session, "Chaos No Workspace")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Add password reset functionality with appropriate tests.")

    catalog = chaos_service.catalog(db_session, wf.id)
    assert catalog["available"] is False
    assert "workspace" in catalog["reason"].lower()
    assert catalog["safety"]["production_allowed"] is False


def test_new_chaos_routes_do_not_shadow_the_existing_ones():
    """Regression: `POST /chaos/run` already serves the older STATIC
    resilience scan. Registering the executable-experiment endpoint on
    that same path silently shadowed it — the first registration wins, so
    running an experiment returned the static scan's output instead. The
    executable endpoints therefore live under /chaos/experiments.
    """
    from app.main import app

    routes = [
        (method, route.path)
        for route in app.routes
        if hasattr(route, "path")
        for method in getattr(route, "methods", set()) or set()
    ]
    schema_paths = app.openapi()["paths"]

    # Both families exist, on distinct paths.
    assert "/api/workflows/{workflow_id}/chaos/run" in schema_paths, "the static scan endpoint must be preserved"
    assert "/api/workflows/{workflow_id}/chaos/experiments/run" in schema_paths
    assert "/api/workflows/{workflow_id}/chaos/experiments" in schema_paths
    assert "/api/workflows/{workflow_id}/chaos/experiments/runs" in schema_paths

    # And no (method, path) pair is registered twice anywhere in the app,
    # which is what made the shadowing invisible.
    duplicates = {pair for pair in routes if routes.count(pair) > 1}
    assert not duplicates, f"duplicate route registrations shadow each other: {duplicates}"


# ===========================================================================
# Orchestrator integration: automatic resilience evaluation (Phase 2/3)
#
# These prove the wiring itself — that `run_validation` actually triggers
# real chaos experiments for the right changes, never for the wrong ones,
# never duplicates evidence, and that the readiness decision actually
# reads what was persisted. The service-layer behaviour (safety envelope,
# fault injection, measurement) is already covered above; this is the
# integration point the prior increment left unbuilt.
# ===========================================================================
def _drive_to_validated(session, demo_repo_copy, intent, environment="sandbox"):
    from app.services import orchestrator as orch
    from app.services.providers.local_provider import LocalProvider

    provider = LocalProvider()
    project = orch.create_project(session, "Resilience Integration")
    repo = orch.register_repository(session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(session, project.id, repo.id, intent, environment=environment)
    wf = orch.run_indexing(session, wf.id)
    wf = orch.run_planning(session, wf.id, provider)
    orch.approve_plan(session, wf.id, True)
    orch.run_codegen(session, wf.id, provider)
    orch.approve_changes(session, wf.id, True)
    orch.run_test_generation(session, wf.id, provider)
    return orch.run_validation(session, wf.id), orch


PAYMENT_INTENT = (
    "Users are sometimes getting duplicate orders when the payment provider times out. "
    "Fix the issue and make the system reliable under payment-provider failures."
)


def test_critical_tier_change_auto_triggers_standard_risk_experiments_only(db_session, demo_repo_copy, monkeypatch):
    """The actual integration point: validating a critical-tier (payment)
    change must automatically execute real chaos experiments — no manual
    API call — but only the ones that are not high-risk."""
    monkeypatch.setattr(settings, "mutation_testing_enabled", False)
    wf, orch = _drive_to_validated(db_session, demo_repo_copy, PAYMENT_INTENT)

    runs = db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all()
    assert runs, "a critical-tier change must auto-trigger real chaos experiments"
    experiment_ids = {r.experiment_id for r in runs}
    assert "CHAOS-PROCESS-KILL" not in experiment_ids, (
        "the high-risk process-kill fault must never run without explicit human approval"
    )
    assert experiment_ids.issubset({"CHAOS-BURST-LOAD", "CHAOS-DEPENDENCY-UNAVAILABLE", "CHAOS-DEPENDENCY-LATENCY"})
    # Every auto-triggered run produced a real status — never fabricated.
    assert all(r.status in {s.value for s in ChaosExperimentStatus} for r in runs)
    assert all(r.started_at is not None and r.finished_at is not None for r in runs)


def test_standard_tier_change_does_not_auto_trigger_chaos(db_session, demo_repo_copy, monkeypatch):
    """A low-risk change gets no automatic fault injection — the cost is
    not justified by the signal for standard-tier changes.

    Every mock-codegen strategy in this build happens to touch an
    auth/order/payment-named file (see STRATEGIES in mock_strategies.py),
    so no REAL mock-generated change ever lands in the "standard" tier —
    that is a constraint of the mock provider, not of the tier logic
    itself. The tier gate is therefore isolated directly: drive a real
    workflow all the way to a validated workspace, then call the
    follow-up with `risk_tier` forced to "standard" and confirm it is
    the TIER CHECK — not the absence of a workspace or of applicable
    experiments — that is responsible for skipping.
    """
    from app.services.verification import service as verification

    monkeypatch.setattr(settings, "mutation_testing_enabled", False)
    wf, orch_module = _drive_to_validated(db_session, demo_repo_copy, PAYMENT_INTENT)
    # Precondition: this exact workflow DOES auto-trigger at its real
    # (critical) tier, so forcing "standard" below is what makes the
    # difference, not some unrelated reason.
    assert db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all()
    for row in db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all():
        db_session.delete(row)
    db_session.commit()

    monkeypatch.setattr(verification, "risk_tier", lambda *a, **k: "standard")
    result = orch_module.run_resilience_evaluation(db_session, wf.id)
    assert result == []
    assert db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all() == []


def test_revalidation_does_not_duplicate_or_destroy_chaos_evidence(db_session, demo_repo_copy, monkeypatch):
    """Re-running validation (e.g. after a repair) must never duplicate or
    overwrite prior chaos evidence.

    `run_validation` only accepts TESTS_GENERATING, REPAIRING or
    VALIDATION_FAILED as its entry state — not AWAITING_COMMIT_APPROVAL,
    where a first successful validation already left it. REPAIRING is the
    state a real repair cycle (propose_repair_for_workflow ->
    approve_repair) puts a workflow back into before re-validating, so
    that transition is simulated directly here rather than driving a full
    repair cycle, to isolate what THIS test is actually about: evidence
    persistence across a second `run_validation` call.
    """
    from app.models.enums import WorkflowState
    from app.services import orchestrator as orch

    monkeypatch.setattr(settings, "mutation_testing_enabled", False)
    wf, _ = _drive_to_validated(db_session, demo_repo_copy, PAYMENT_INTENT)
    first_runs = db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all()
    first_ids = {r.id for r in first_runs}
    assert first_runs
    assert wf.state == WorkflowState.AWAITING_COMMIT_APPROVAL

    wf.state = WorkflowState.REPAIRING
    db_session.add(wf)
    db_session.commit()

    wf = orch.run_validation(db_session, wf.id)
    second_runs = db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all()
    second_ids = {r.id for r in second_runs}

    assert second_ids == first_ids, "re-validation must not duplicate or replace existing chaos evidence"


def test_resilience_evaluation_never_runs_against_production_even_if_forced(db_session, demo_repo_copy, monkeypatch):
    """Belt-and-suspenders: even if a workflow's environment were somehow
    set to production after creation, the automatic follow-up must refuse."""
    from app.services import orchestrator as orch
    from app.models.enums import Environment

    monkeypatch.setattr(settings, "mutation_testing_enabled", False)
    wf, _ = _drive_to_validated(db_session, demo_repo_copy, PAYMENT_INTENT)
    runs_before = db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all()
    assert runs_before, "sandbox must have auto-triggered experiments for this precondition to be meaningful"

    for r in runs_before:
        db_session.delete(r)
    db_session.commit()

    wf = orch.get_workflow(db_session, wf.id)
    wf.environment = Environment.PRODUCTION
    db_session.add(wf)
    db_session.commit()

    result = orch.run_resilience_evaluation(db_session, wf.id)
    assert result == []
    assert db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all() == []


def test_readiness_reflects_the_real_executed_chaos_results(db_session, demo_repo_copy, monkeypatch):
    """The readiness decision must read what was actually persisted by
    real execution, not a separate computation — proving the wiring, not
    just that each half works in isolation."""
    from app.models.models import ProductionReadinessAssessment

    monkeypatch.setattr(settings, "mutation_testing_enabled", False)
    wf, _ = _drive_to_validated(db_session, demo_repo_copy, PAYMENT_INTENT)

    persisted_summary = chaos_service.summary(db_session, wf.id)
    assert persisted_summary["executed"] > 0

    readiness = db_session.exec(
        select(ProductionReadinessAssessment)
        .where(ProductionReadinessAssessment.workflow_id == wf.id)
        .order_by(ProductionReadinessAssessment.created_at.desc())
    ).first()
    assert readiness is not None
    checklist = __import__("json").loads(readiness.checklist_json)
    assert checklist["resilience_experiments"] in ("CONFIRMED", "INCONCLUSIVE", "VIOLATED")
    if persisted_summary["violated"]:
        assert checklist["resilience_experiments"] == "VIOLATED"
        assert readiness.decision == "NOT_READY"


def test_resilience_evaluation_failure_does_not_corrupt_prior_evidence(db_session, demo_repo_copy, monkeypatch):
    """Validation, the trust assessment, and any guardrail record already
    committed must survive a crash inside the automatic resilience
    follow-up — it runs through the same `_run_follow_up` safety wrapper
    as the pre-existing chaos_simulation/production_readiness steps, so a
    fault there must only roll back its own uncommitted work."""
    from app.models.enums import AuditEventType
    from app.models.models import AuditEvent, TrustAssessment, ValidationResult
    from app.services import orchestrator as orch

    monkeypatch.setattr(settings, "mutation_testing_enabled", False)

    def explode(*args, **kwargs):
        raise RuntimeError("resilience evaluation subsystem is broken")

    monkeypatch.setattr(orch, "run_resilience_evaluation", explode)
    wf, _ = _drive_to_validated(db_session, demo_repo_copy, PAYMENT_INTENT)

    # The validation stages and the trust assessment computed earlier in
    # the SAME run_validation call must still be persisted intact.
    results = db_session.exec(select(ValidationResult).where(ValidationResult.workflow_id == wf.id)).all()
    assert results, "validation results must survive a crash in a later follow-up step"
    assert db_session.exec(select(TrustAssessment).where(TrustAssessment.workflow_id == wf.id)).first() is not None

    # No chaos evidence was fabricated — none exists, which is honest.
    assert db_session.exec(select(ChaosRun).where(ChaosRun.workflow_id == wf.id)).all() == []

    # The failure itself is recorded on the audit trail, not swallowed.
    failures = db_session.exec(
        select(AuditEvent).where(
            AuditEvent.workflow_id == wf.id,
            AuditEvent.event_type == AuditEventType.AUTO_ANALYSIS_FAILED.value,
            AuditEvent.stage == "resilience_evaluation",
        )
    ).all()
    assert failures
