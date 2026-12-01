"""API-level wiring for the Reliability Integration Phase.

Exercises the actual HTTP routes — `/test-trust`, `/chaos/experiments*`,
`/report` — not just the orchestrator/service functions directly, so a
mistake in request/response schemas, routing, or JSON serialization is
caught too. Uses a real, isolated SQLite database and workspace per test
(never the application's real `intent2deploy.db`).
"""
from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app.api.deps import get_session
from app.core import config as config_module
from app.main import app

DEMO_REPO = Path(__file__).resolve().parents[3] / "demo-repository"

PAYMENT_INTENT = (
    "Users are sometimes getting duplicate orders when the payment provider times out. "
    "Fix the issue and make the system reliable under payment-provider failures."
)


def _client(tmp_path, monkeypatch):
    dest = tmp_path / "demo-repository"
    shutil.copytree(DEMO_REPO, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    monkeypatch.setattr(config_module.settings, "workspaces_dir", str(tmp_path / "workspaces"))
    monkeypatch.setattr(config_module.settings, "chroma_persist_dir", str(tmp_path / "chroma_data"))
    monkeypatch.setattr(config_module.settings, "docker_validation", False)
    monkeypatch.setattr(config_module.settings, "production_validation", False)
    monkeypatch.setattr(config_module.settings, "mutation_testing_enabled", False)
    monkeypatch.setattr(config_module.settings, "chaos_enabled", True)
    monkeypatch.setattr(config_module.settings, "chaos_phase_requests", 10)
    monkeypatch.setattr(config_module.settings, "chaos_max_concurrency", 4)

    engine = create_engine(f"sqlite:///{tmp_path / 'reliability_api.db'}")
    SQLModel.metadata.create_all(engine)

    def _get_session_override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = _get_session_override
    return TestClient(app), dest


def _drive_workflow_through_validation(client: TestClient, dest: Path, intent: str) -> str:
    project = client.post("/api/projects", json={"name": "Reliability API Test"}).json()
    repo = client.post("/api/repositories/index", json={"project_id": project["id"], "path": str(dest)}).json()
    wf = client.post(
        "/api/workflows",
        json={
            "project_id": project["id"],
            "repository_id": repo["id"],
            "intent": intent,
            "environment": "sandbox",
        },
    ).json()
    wf_id = wf["id"]
    assert client.post(f"/api/workflows/{wf_id}/index").status_code == 200
    assert client.post(f"/api/workflows/{wf_id}/plan").status_code == 200
    assert client.post(
        f"/api/workflows/{wf_id}/approve-plan", json={"approved": True}
    ).status_code == 200
    assert client.post(f"/api/workflows/{wf_id}/generate-changes").status_code == 200
    assert client.post(
        f"/api/workflows/{wf_id}/approve-changes", json={"approved": True}
    ).status_code == 200
    assert client.post(f"/api/workflows/{wf_id}/generate-tests").status_code == 200
    assert client.post(f"/api/workflows/{wf_id}/validate").status_code == 200
    return wf_id


def test_full_http_flow_exposes_real_trust_chaos_and_report_evidence(tmp_path, monkeypatch):
    """One workflow, driven entirely over HTTP, must expose consistent,
    real evidence across all three new/extended endpoints."""
    client, dest = _client(tmp_path, monkeypatch)
    try:
        wf_id = _drive_workflow_through_validation(client, dest, PAYMENT_INTENT)

        # ---- GET /test-trust ----
        trust_resp = client.get(f"/api/workflows/{wf_id}/test-trust")
        assert trust_resp.status_code == 200
        trust = trust_resp.json()
        assert trust["available"] is True
        assert trust["decision"] in ("PASS", "WARN", "BLOCK")
        assert trust["reasons"]
        assert trust["tests"]["by_provenance"]

        # ---- GET /chaos/experiments (catalog) ----
        catalog_resp = client.get(f"/api/workflows/{wf_id}/chaos/experiments")
        assert catalog_resp.status_code == 200
        catalog = catalog_resp.json()
        assert catalog["available"] is True
        assert catalog["safety"]["production_allowed"] is False

        # ---- GET /chaos/experiments/runs: auto-triggered by validation ----
        runs_resp = client.get(f"/api/workflows/{wf_id}/chaos/experiments/runs")
        assert runs_resp.status_code == 200
        runs_body = runs_resp.json()
        assert runs_body["runs"], "a critical-tier change must have auto-triggered real chaos experiments"
        experiment_ids = {r["experiment_id"] for r in runs_body["runs"]}
        assert "CHAOS-PROCESS-KILL" not in experiment_ids

        # ---- POST /chaos/experiments/run: manual high-risk run requires approval ----
        # A refused high-risk experiment is still a successful API call —
        # the refusal itself is the (BLOCKED) result, not an HTTP error,
        # exactly like any other "ran but was refused" chaos outcome.
        unapproved = client.post(
            f"/api/workflows/{wf_id}/chaos/experiments/run",
            json={"experiment_id": "CHAOS-PROCESS-KILL", "approved": False},
        )
        assert unapproved.status_code == 200
        unapproved_body = unapproved.json()
        assert unapproved_body["status"] == "BLOCKED"
        assert "approv" in unapproved_body["skip_reason"].lower()

        approved = client.post(
            f"/api/workflows/{wf_id}/chaos/experiments/run",
            json={"experiment_id": "CHAOS-PROCESS-KILL", "approved": True, "approved_by": "api-test"},
        )
        assert approved.status_code == 200
        approved_body = approved.json()
        assert approved_body["status"] == "EXECUTED"
        assert approved_body["outcome"] in ("CONFIRMED", "VIOLATED", "INCONCLUSIVE")

        # ---- GET /report: the consolidated evidence report over HTTP ----
        report_resp = client.get(f"/api/workflows/{wf_id}/report")
        assert report_resp.status_code == 200
        report = report_resp.json()
        assert report["test_trust"]["decision"] == trust["decision"]
        assert report["chaos_experiments"]["summary"]["total"] >= len(runs_body["runs"])
        assert "test_trust" in report["stages"]
        assert "chaos_experiments" in report["stages"]
        assert report["production_readiness_full"]["decision"] in ("READY", "READY_WITH_WARNINGS", "NOT_READY")
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_test_trust_endpoint_handles_a_workflow_with_no_evidence_yet(tmp_path, monkeypatch):
    """A workflow that has not reached validation must return a clear
    'not available' response, not a 500 or a fabricated verdict."""
    client, dest = _client(tmp_path, monkeypatch)
    try:
        project = client.post("/api/projects", json={"name": "No Evidence"}).json()
        repo = client.post("/api/repositories/index", json={"project_id": project["id"], "path": str(dest)}).json()
        wf = client.post(
            "/api/workflows",
            json={"project_id": project["id"], "repository_id": repo["id"], "intent": "Add a password reset feature."},
        ).json()

        resp = client.get(f"/api/workflows/{wf['id']}/test-trust")
        assert resp.status_code == 200
        body = resp.json()
        assert body["available"] is False
        assert body["reason"]
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_chaos_endpoints_404_on_an_unknown_workflow(tmp_path, monkeypatch):
    """An unknown workflow id must be reported as not found, never as a
    successful or silently-empty experiment result."""
    client, _dest = _client(tmp_path, monkeypatch)
    try:
        resp = client.get("/api/workflows/does-not-exist/chaos/experiments")
        assert resp.status_code == 404

        run_resp = client.post(
            "/api/workflows/does-not-exist/chaos/experiments/run",
            json={"experiment_id": "CHAOS-BURST-LOAD", "approved": True},
        )
        assert run_resp.status_code == 400
    finally:
        app.dependency_overrides.pop(get_session, None)


# ===========================================================================
# CI/CD and Production Delivery: new endpoints
# ===========================================================================
def test_ci_cd_endpoints_expose_real_pipeline_run_history(tmp_path, monkeypatch):
    client, dest = _client(tmp_path, monkeypatch)
    try:
        wf_id = _drive_workflow_through_validation(client, dest, PAYMENT_INTENT)

        runs_resp = client.get(f"/api/workflows/{wf_id}/ci/runs")
        assert runs_resp.status_code == 200
        runs = runs_resp.json()["runs"]
        assert len(runs) == 1
        run = runs[0]
        assert run["attempt"] == 0
        assert run["trigger"] == "initial"
        stage_names = {s["stage"] for s in run["stages"]}
        assert {"dependency_install", "syntax", "lint", "type_check", "unit_tests", "security"} <= stage_names

        gate_resp = client.get(f"/api/workflows/{wf_id}/delivery-gate")
        assert gate_resp.status_code == 200
        gate = gate_resp.json()
        assert gate["decision"] in ("READY", "READY_WITH_WARNINGS", "BLOCKED", "INCONCLUSIVE", "NOT_RUN")
        assert gate["target_environment"] == "staging"

        on_demand = client.post(f"/api/workflows/{wf_id}/delivery-gate/evaluate", params={"target_environment": "production"})
        assert on_demand.status_code == 200
        assert on_demand.json()["decision"] == "BLOCKED"

        # The on-demand "production" check above wrote a NEW, LATEST
        # DeliveryGateAssessment row for this same attempt (gates are
        # append-only, latest-wins per attempt — never overwritten in
        # place), so `/ci/runs` must be re-read now to compare against
        # `/report` at the same point in time, not against the snapshot
        # taken before that call.
        runs = client.get(f"/api/workflows/{wf_id}/ci/runs").json()["runs"]
        assert runs[0]["delivery_gate"]["target_environment"] == "production"

        report_resp = client.get(f"/api/workflows/{wf_id}/report")
        assert report_resp.status_code == 200
        report = report_resp.json()
        assert report["ci_pipeline_runs"] == runs
        assert report["stages"]["ci_pipeline_runs"] == runs
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_environment_config_endpoint_reflects_real_configuration(tmp_path, monkeypatch):
    client, _dest = _client(tmp_path, monkeypatch)
    try:
        resp = client.get("/api/dashboard/environment-config")
        assert resp.status_code == 200
        body = resp.json()
        assert "production" not in body["environments"]
        assert body["production"]["status"] == "BLOCKED"
        assert body["environments"]["sandbox"]["status"] == "READY"  # mock mode, writable workspace
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_ci_runs_endpoint_is_empty_before_any_validation(tmp_path, monkeypatch):
    client, dest = _client(tmp_path, monkeypatch)
    try:
        project = client.post("/api/projects", json={"name": "No CI Runs Yet"}).json()
        repo = client.post("/api/repositories/index", json={"project_id": project["id"], "path": str(dest)}).json()
        wf = client.post(
            "/api/workflows",
            json={"project_id": project["id"], "repository_id": repo["id"], "intent": "Add a password reset feature."},
        ).json()
        resp = client.get(f"/api/workflows/{wf['id']}/ci/runs")
        assert resp.status_code == 200
        assert resp.json()["runs"] == []
    finally:
        app.dependency_overrides.pop(get_session, None)
