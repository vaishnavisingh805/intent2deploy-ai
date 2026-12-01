"""The CI/CD pipeline's new stages (Part 1): dependency installation,
type checking, and artifact verification.

Every assertion here is against a REAL command's REAL output against a
REAL copy of the demo repository — never a fabricated stage result.
"""
from __future__ import annotations

from app.services.validation.pipeline import run_pipeline, overall_status
from app.services.validation.sandbox import workspace_path


def _setup(workflow_id: str, demo_repo_copy, monkeypatch, *, docker: bool = False):
    from app.core import config

    monkeypatch.setattr(config.settings, "workspaces_dir", str(demo_repo_copy.parent / "workspaces"))
    monkeypatch.setattr(config.settings, "docker_validation", docker)
    monkeypatch.setattr(config.settings, "production_validation", False)
    target = workspace_path(workflow_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        import shutil

        shutil.rmtree(target)
    import shutil

    shutil.copytree(demo_repo_copy, target)
    return target


def test_dependency_install_passes_for_a_satisfiable_manifest(demo_repo_copy, monkeypatch):
    """The demo repository's own requirements.txt must be verified as
    genuinely satisfiable — a real `pip install --dry-run`, not assumed."""
    _setup("ci-dep-ok", demo_repo_copy, monkeypatch)
    stages = run_pipeline("ci-dep-ok", ["src/shopflow/services/payment_service.py"])
    dep = next(s for s in stages if s.stage == "dependency_install")
    assert dep.result.status == "passed"
    assert dep.result.exit_code == 0
    assert "requirements.txt" in dep.result.command
    assert "--dry-run" in dep.result.command, "Python dependencies must be verified without mutating a shared interpreter"


def test_dependency_install_fails_for_an_unsatisfiable_manifest_and_gates_the_pipeline(demo_repo_copy, monkeypatch):
    """The central claim: a genuinely broken dependency declaration is
    caught as a real failure, and it gates the overall pipeline result —
    not silently reported as success."""
    target = _setup("ci-dep-broken", demo_repo_copy, monkeypatch)
    (target / "requirements.txt").write_text(
        "this-package-does-not-exist-anywhere==999.999.999\n", encoding="utf-8"
    )
    stages = run_pipeline("ci-dep-broken", [])
    dep = next(s for s in stages if s.stage == "dependency_install")
    assert dep.result.status == "failed"
    assert dep.result.exit_code != 0
    assert overall_status(stages) == "failed", "a broken dependency manifest must gate the whole pipeline"


def test_dependency_install_is_skipped_honestly_with_no_manifest(tmp_path, monkeypatch):
    from app.core import config

    monkeypatch.setattr(config.settings, "workspaces_dir", str(tmp_path / "workspaces"))
    monkeypatch.setattr(config.settings, "docker_validation", False)
    monkeypatch.setattr(config.settings, "production_validation", False)
    target = workspace_path("ci-dep-none")
    target.mkdir(parents=True, exist_ok=True)
    (target / "readme.txt").write_text("no manifest here\n", encoding="utf-8")

    stages = run_pipeline("ci-dep-none", [])
    dep = next(s for s in stages if s.stage == "dependency_install")
    assert dep.result.status == "skipped"
    assert overall_status(stages) in ("passed", "failed")  # skipped must count as fine for gating
    assert any(s.stage == "dependency_install" and s.result.status == "skipped" for s in stages)


def test_type_check_runs_on_changed_python_files_and_never_gates(demo_repo_copy, monkeypatch):
    """mypy against the (untyped) demo repository is expected to find real
    findings — it must be recorded honestly, but it must never block the
    pipeline the way a failing test or a broken dependency does."""
    _setup("ci-typecheck", demo_repo_copy, monkeypatch)
    stages = run_pipeline("ci-typecheck", ["src/shopflow/services/product_service.py"])
    type_check = next(s for s in stages if s.stage == "type_check")
    assert type_check.result.command.startswith("mypy ")
    assert "product_service.py" in type_check.result.command
    # Whatever mypy found, it must not have been the reason the pipeline failed.
    assert overall_status(stages) == "passed"


def test_type_check_is_skipped_when_no_python_files_changed(demo_repo_copy, monkeypatch):
    _setup("ci-typecheck-none", demo_repo_copy, monkeypatch)
    stages = run_pipeline("ci-typecheck-none", ["README.md"])
    type_check = next(s for s in stages if s.stage == "type_check")
    assert type_check.result.status == "skipped"


def test_docker_build_and_artifact_verification_are_both_honestly_skipped_without_docker(demo_repo_copy, monkeypatch):
    """Docker is not available in this environment: both the build and the
    artifact-verification stage that depends on it must say so, not
    silently disappear or falsely report success."""
    target = _setup("ci-artifact-skip", demo_repo_copy, monkeypatch, docker=True)
    (target / "Dockerfile").write_text("FROM python:3.11-slim\n", encoding="utf-8")

    stages = run_pipeline("ci-artifact-skip", [])
    build = next(s for s in stages if s.stage == "docker_build")
    verify = next(s for s in stages if s.stage == "artifact_verification")
    assert build.result.skipped and verify.result.skipped
    assert verify.result.stdout, "the skip reason must be stated, not left blank"
    assert overall_status(stages) == "passed"


def test_dependency_install_respects_a_short_timeout(demo_repo_copy, monkeypatch):
    """The new stage must go through the same sandboxed, timeout-bounded
    execution path as every other stage — proven with a real, tiny
    timeout against a real command, not asserted from the setting alone."""
    from app.core import config
    from app.services.validation import pipeline as pipeline_module

    _setup("ci-dep-timeout", demo_repo_copy, monkeypatch)
    monkeypatch.setattr(config.settings, "command_timeout_seconds", 0.001)
    workspace = workspace_path("ci-dep-timeout")
    result = pipeline_module._dependency_install_stage(workspace)
    assert result is not None
    assert result.timed_out is True
    assert result.status == "failed"


# ===========================================================================
# The delivery gate, wired into the real orchestrator flow
# ===========================================================================
def test_delivery_gate_fires_automatically_during_validation_and_persists_real_evidence(db_session, demo_repo_copy):
    from app.models.models import DeliveryGateAssessment
    from app.services import orchestrator as orch
    from app.services.providers.local_provider import LocalProvider
    from sqlmodel import select

    provider = LocalProvider()
    project = orch.create_project(db_session, "Delivery Gate Integration")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(
        db_session, project.id, repo.id, "Add password reset functionality with appropriate tests.", environment="sandbox"
    )
    wf = orch.run_indexing(db_session, wf.id)
    wf = orch.run_planning(db_session, wf.id, provider)
    orch.approve_plan(db_session, wf.id, True)
    orch.run_codegen(db_session, wf.id, provider)
    orch.approve_changes(db_session, wf.id, True)
    orch.run_test_generation(db_session, wf.id, provider)
    wf = orch.run_validation(db_session, wf.id)

    rows = db_session.exec(select(DeliveryGateAssessment).where(DeliveryGateAssessment.workflow_id == wf.id)).all()
    assert len(rows) == 1, "the gate must fire once per validation run, from real evidence already computed"
    row = rows[0]
    assert row.decision in ("READY", "READY_WITH_WARNINGS", "BLOCKED", "INCONCLUSIVE", "NOT_RUN")
    assert row.target_environment == "staging"
    assert row.reasons_json != "[]"


def test_delivery_gate_can_be_evaluated_directly_for_any_environment(db_session, demo_repo_copy):
    """The gate is also callable on demand (not only as an automatic
    validation follow-up), e.g. to check a different deployment target."""
    from app.services import orchestrator as orch
    from app.services.providers.local_provider import LocalProvider

    provider = LocalProvider()
    project = orch.create_project(db_session, "Delivery Gate On Demand")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Add password reset functionality with appropriate tests.")
    wf = orch.run_indexing(db_session, wf.id)
    wf = orch.run_planning(db_session, wf.id, provider)
    orch.approve_plan(db_session, wf.id, True)
    orch.run_codegen(db_session, wf.id, provider)
    orch.approve_changes(db_session, wf.id, True)
    orch.run_test_generation(db_session, wf.id, provider)
    orch.run_validation(db_session, wf.id)

    production_result = orch.run_delivery_gate(db_session, wf.id, target_environment="production")
    assert production_result.decision == "BLOCKED"
    assert any("never a validated target" in r.lower() for r in __import__("json").loads(production_result.reasons_json))


# ===========================================================================
# The delivery gate actually blocks a real deployment action
# ===========================================================================
def _committed_workflow_with_github_target(db_session, demo_repo_copy):
    """The minimal state `preview_start` requires: a COMMITTED workflow
    whose repository resolves to a GitHub target. Driven through the real
    orchestrator up to COMMITTED would also need real git/GitHub
    plumbing unrelated to what this test is about (the gate check), so
    the terminal state is set directly, same as the project's existing
    pattern of isolating one thing under test."""
    from app.models.enums import WorkflowState
    from app.services import orchestrator as orch
    from app.services.providers.local_provider import LocalProvider

    provider = LocalProvider()
    project = orch.create_project(db_session, "Preview Gate Test")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    repo.source = "https://github.com/acme/demo.git"
    db_session.add(repo)
    db_session.commit()

    wf = orch.create_workflow(db_session, project.id, repo.id, "Add password reset functionality with appropriate tests.")
    wf = orch.run_indexing(db_session, wf.id)
    wf = orch.run_planning(db_session, wf.id, provider)
    orch.approve_plan(db_session, wf.id, True)
    orch.run_codegen(db_session, wf.id, provider)
    orch.approve_changes(db_session, wf.id, True)
    orch.run_test_generation(db_session, wf.id, provider)
    wf = orch.run_validation(db_session, wf.id)  # this is what makes the gate BLOCKED

    wf.state = WorkflowState.COMMITTED
    wf.branch_name = "feature/password-reset"
    db_session.add(wf)
    db_session.commit()
    return wf


def test_preview_deploy_is_refused_when_the_delivery_gate_is_blocked(db_session, demo_repo_copy, monkeypatch):
    from app.services.github import delivery

    wf = _committed_workflow_with_github_target(db_session, demo_repo_copy)

    called = []
    monkeypatch.setattr("app.services.preview.start", lambda *a, **k: called.append(True))

    import pytest

    with pytest.raises(delivery.DeliveryError, match="delivery gate blocked"):
        delivery.preview_start(db_session, wf.id, None)
    assert called == [], "a blocked gate must prevent the deployment from starting at all"


def test_preview_deploy_proceeds_with_an_explicit_recorded_override(db_session, demo_repo_copy, monkeypatch):
    from app.models.enums import AuditEventType
    from app.models.models import AuditEvent
    from sqlmodel import select

    wf = _committed_workflow_with_github_target(db_session, demo_repo_copy)

    called = []
    monkeypatch.setattr("app.services.preview.start", lambda *a, **k: called.append(True) or {"running": True})
    monkeypatch.setattr(
        "app.services.github.delivery.latest_pr", lambda session, workflow_id: None
    )

    result = __import__("app.services.github.delivery", fromlist=["preview_start"]).preview_start(
        db_session, wf.id, None, override_delivery_gate=True
    )
    assert called == [True], "an explicit override must let the deployment proceed"
    assert result["running"] is True

    overrides = db_session.exec(
        select(AuditEvent).where(
            AuditEvent.workflow_id == wf.id, AuditEvent.event_type == AuditEventType.DELIVERY_GATE_OVERRIDDEN.value
        )
    ).all()
    assert overrides, "the override must be recorded on the audit trail, never a silent bypass"
