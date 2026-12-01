"""Deleting a workflow removes its history and workspace, never the repository."""
from __future__ import annotations

import pytest
from sqlmodel import select

from app.models.models import AuditEvent, GuardrailCheck, Plan, Workflow
from app.services import orchestrator as orch
from app.services.providers.local_provider import LocalProvider
from app.services.validation.sandbox import create_workspace, workspace_path


def test_delete_workflow_removes_history_and_workspace_only(db_session, demo_repo_copy):
    project = orch.create_project(db_session, "Delete me")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(db_session, project.id, repo.id, "Add password reset functionality with appropriate tests.")
    orch.run_indexing(db_session, wf.id)
    orch.run_planning(db_session, wf.id, LocalProvider())
    create_workspace(wf.id, demo_repo_copy)
    other = orch.create_workflow(db_session, project.id, repo.id, "Add password reset functionality.")

    wf_id, other_id = wf.id, other.id
    result = orch.delete_workflow(db_session, wf_id)

    assert result["workspace_removed"] and result["records_removed"] > 0
    assert not workspace_path(wf_id).exists()
    assert db_session.get(Workflow, wf_id) is None
    for model in (AuditEvent, GuardrailCheck, Plan):
        assert not db_session.exec(select(model).where(model.workflow_id == wf_id)).all()
    assert db_session.get(Workflow, other_id) is not None  # other workflows untouched
    assert (demo_repo_copy / "src").is_dir()  # the repository itself is untouched
    with pytest.raises(orch.OrchestratorError):
        orch.delete_workflow(db_session, wf_id)


def test_delete_workflow_also_removes_ci_cd_and_reliability_evidence(db_session, demo_repo_copy, monkeypatch):
    """The generic, column-driven cleanup in `delete_workflow` must cover
    every table added across the Test Trust, Chaos and CI/CD phases too
    — not just the tables that existed when that function was written.
    """
    from app.models.models import (
        BuildArtifact,
        ChaosRun,
        DeliveryGateAssessment,
        TestCaseRecord,
        TrustAssessment,
    )
    from app.services.validation.pipeline import StageResult
    from app.services.validation.sandbox import CommandResult

    monkeypatch.setattr("app.core.config.settings.mutation_testing_enabled", False)
    monkeypatch.setattr("app.core.config.settings.chaos_enabled", True)
    monkeypatch.setattr("app.core.config.settings.chaos_phase_requests", 10)
    monkeypatch.setattr("app.core.config.settings.chaos_max_concurrency", 4)

    project = orch.create_project(db_session, "Delete me with evidence")
    repo = orch.register_repository(db_session, project.id, str(demo_repo_copy))
    wf = orch.create_workflow(
        db_session, project.id, repo.id, "Add password reset functionality with appropriate tests."
    )
    orch.run_indexing(db_session, wf.id)
    orch.run_planning(db_session, wf.id, LocalProvider())
    orch.approve_plan(db_session, wf.id, True)
    orch.run_codegen(db_session, wf.id, LocalProvider())
    orch.approve_changes(db_session, wf.id, True)
    orch.run_test_generation(db_session, wf.id, LocalProvider())
    orch.run_validation(db_session, wf.id)

    # A build artifact row, exercised directly since Docker is not
    # available on this machine (see test_build_artifacts.py).
    orch._persist_build_artifact(
        db_session, wf.id, 0,
        [
            StageResult(stage="docker_build", result=CommandResult("docker build", 0, "", "", 1)),
            StageResult(stage="artifact_verification", result=CommandResult("docker inspect", 0, "sha256:" + "a" * 64, "", 1)),
        ],
    )

    evidence_models = [TestCaseRecord, TrustAssessment, ChaosRun, BuildArtifact, DeliveryGateAssessment]
    assert all(db_session.exec(select(m).where(m.workflow_id == wf.id)).all() for m in evidence_models), (
        "this test's own setup must actually produce rows in every one of these tables, or it proves nothing"
    )

    orch.delete_workflow(db_session, wf.id)

    for model in evidence_models:
        assert db_session.exec(select(model).where(model.workflow_id == wf.id)).all() == []
