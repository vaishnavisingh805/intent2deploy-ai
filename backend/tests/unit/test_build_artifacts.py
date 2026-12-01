"""Build artifact persistence (Part 4 — CI/CD).

Docker is not available on this development machine, so the real
`docker build` -> `docker inspect` round trip is exercised only by the
SKIPPED path in `test_pipeline_extensions.py` and by CI (which does have
Docker). These tests isolate `_persist_build_artifact`'s own logic —
given stage results shaped exactly like a real build/verify pair would
produce — using fakes only for the one external dependency (Docker)
genuinely unavailable here, never for anything this platform itself
computes.
"""
from __future__ import annotations

from sqlmodel import select

from app.services import orchestrator as orch
from app.services.validation.pipeline import StageResult
from app.services.validation.sandbox import CommandResult
from app.models.models import BuildArtifact


def _result(command: str, exit_code: int | None, stdout: str = "", *, skipped: bool = False) -> CommandResult:
    return CommandResult(command=command, exit_code=exit_code, stdout=stdout, stderr="", duration_ms=10, skipped=skipped)


def _stages(*, build_ok: bool, verify_ok: bool, digest: str = "sha256:abc123") -> list[StageResult]:
    return [
        StageResult(stage="docker_build", result=_result("docker build -t tag .", 0 if build_ok else 1)),
        StageResult(
            stage="artifact_verification",
            result=_result("docker inspect --format={{.Id}} tag", 0 if verify_ok else 1, digest if verify_ok else ""),
        ),
    ]


def test_successful_build_and_verification_persists_a_real_artifact(db_session):
    stages = _stages(build_ok=True, verify_ok=True, digest="sha256:" + "a" * 64)
    orch._persist_build_artifact(db_session, "wf-1", 0, stages)

    rows = db_session.exec(select(BuildArtifact).where(BuildArtifact.workflow_id == "wf-1")).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.digest == "sha256:" + "a" * 64
    assert row.verified is True
    assert row.attempt == 0
    assert row.source_stage == "docker_build"
    # Reproducible across workflows: never colliding on a shared name.
    assert "wf1" in row.name.replace("-", "")


def test_a_build_that_failed_creates_no_artifact(db_session):
    """A failed build must never produce a placeholder artifact."""
    stages = _stages(build_ok=False, verify_ok=False)
    orch._persist_build_artifact(db_session, "wf-2", 0, stages)
    assert db_session.exec(select(BuildArtifact).where(BuildArtifact.workflow_id == "wf-2")).all() == []


def test_a_build_that_passed_but_could_not_be_verified_creates_no_artifact(db_session):
    """The build command's own exit code is not sufficient evidence on its
    own — only a real re-inspection earns a persisted artifact record."""
    stages = _stages(build_ok=True, verify_ok=False)
    orch._persist_build_artifact(db_session, "wf-3", 0, stages)
    assert db_session.exec(select(BuildArtifact).where(BuildArtifact.workflow_id == "wf-3")).all() == []


def test_no_docker_build_stage_at_all_creates_no_artifact(db_session):
    """A non-containerized change (no Dockerfile) has no docker_build
    stage in its results at all — must not be mistaken for a failure."""
    stages = [StageResult(stage="unit_tests", result=_result("pytest", 0))]
    orch._persist_build_artifact(db_session, "wf-4", 0, stages)
    assert db_session.exec(select(BuildArtifact).where(BuildArtifact.workflow_id == "wf-4")).all() == []


def test_a_re_validated_attempt_replaces_its_own_artifact_not_others(db_session):
    """Re-running validation for the same attempt (e.g. after fixing the
    validation environment) must replace that attempt's artifact, but
    never touch a different attempt's — artifacts must not be confused
    across runs."""
    orch._persist_build_artifact(db_session, "wf-5", 0, _stages(build_ok=True, verify_ok=True, digest="sha256:" + "1" * 64))
    orch._persist_build_artifact(db_session, "wf-5", 1, _stages(build_ok=True, verify_ok=True, digest="sha256:" + "2" * 64))

    rows = {r.attempt: r.digest for r in db_session.exec(select(BuildArtifact).where(BuildArtifact.workflow_id == "wf-5")).all()}
    assert rows == {0: "sha256:" + "1" * 64, 1: "sha256:" + "2" * 64}

    # Re-validate attempt 0 with a different digest: only attempt 0's row changes.
    orch._persist_build_artifact(db_session, "wf-5", 0, _stages(build_ok=True, verify_ok=True, digest="sha256:" + "9" * 64))
    rows = db_session.exec(select(BuildArtifact).where(BuildArtifact.workflow_id == "wf-5")).all()
    by_attempt = {r.attempt: r.digest for r in rows}
    assert by_attempt == {0: "sha256:" + "9" * 64, 1: "sha256:" + "2" * 64}
    assert len(rows) == 2, "re-validating attempt 0 must not duplicate or disturb attempt 1's artifact"
