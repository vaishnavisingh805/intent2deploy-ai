"""Persists chaos experiments and exposes them to the API.

Keeps the executed experiments (`ChaosRun` + `ChaosMeasurement`)
separate from the static resilience scan that the earlier build
produced (`ChaosExperiment`, see `engine.py`). Both are shown in the UI,
clearly labelled, because they answer different questions: the scan says
"the code contains a resilience pattern", an experiment says "the
running service behaved this way when we broke something".
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from sqlmodel import Session, select

from app.core.config import settings
from app.models.enums import ChaosExperimentStatus, ChaosPhase, HypothesisOutcome
from app.models.models import ChaosMeasurement, ChaosRun, GitOperation, Workflow
from app.services.chaos import experiments
from app.services.chaos.experiments import ExperimentResult
from app.services.validation.sandbox import workspace_path


class ChaosUnavailableError(Exception):
    pass


def _code_version(session: Session, workflow: Workflow) -> str:
    """branch@sha of the code the experiment ran against, for reproducibility."""
    branch = workflow.branch_name or workflow.base_branch
    operation = session.exec(
        select(GitOperation)
        .where(GitOperation.workflow_id == workflow.id, GitOperation.operation == "branch_created")
        .order_by(GitOperation.timestamp.desc())
    ).first()
    detail = operation.detail if operation else ""
    return f"{branch} ({detail})" if detail else branch


def catalog(session: Session, workflow_id: str) -> dict:
    """The experiment catalog for one workflow, with what can actually run."""
    workflow = session.get(Workflow, workflow_id)
    if workflow is None:
        raise ChaosUnavailableError(f"Workflow '{workflow_id}' not found.")

    workspace = workspace_path(workflow_id)
    if not workspace.is_dir():
        return {
            "available": False,
            "reason": (
                "This workflow has no workspace yet. Chaos experiments run against the validated workspace, "
                "which exists only after the proposed changes are approved."
            ),
            "experiments": [],
            "unsupported": [],
            "safety": _safety_summary(),
        }

    if not settings.chaos_enabled:
        return {
            "available": False,
            "reason": "Chaos experiments are disabled (CHAOS_ENABLED=false).",
            "experiments": [],
            "unsupported": [],
            "safety": _safety_summary(),
        }

    runnable, unsupported = experiments.available_specs(workspace)
    runnable_ids = {e.experiment_id for e in runnable}
    return {
        "available": bool(runnable),
        "reason": "" if runnable else "No chaos experiment can be performed against this target.",
        "experiments": [
            {
                "experiment_id": spec.experiment_id,
                "name": spec.name,
                "category": spec.category,
                "fault_type": spec.fault_type,
                "hypothesis": spec.hypothesis,
                "expected_behavior": spec.expected_behavior,
                "intensity": spec.intensity,
                "risk": "high" if spec.fault_type in _high_risk() else "standard",
                "requires_approval": spec.fault_type in _high_risk(),
                "status": ChaosExperimentStatus.READY.value
                if spec.experiment_id in runnable_ids
                else ChaosExperimentStatus.NOT_SUPPORTED.value,
            }
            for spec in experiments.CATALOG
        ],
        "unsupported": [
            {"experiment_id": experiment_id, "reason": reason} for experiment_id, reason in sorted(unsupported.items())
        ]
        + [
            {"fault_type": fault_type, "reason": reason}
            for fault_type, reason in sorted(experiments.UNSUPPORTED.items())
        ],
        "safety": _safety_summary(),
    }


def _high_risk() -> set[str]:
    from app.services.chaos.safety import HIGH_RISK_FAULTS

    return HIGH_RISK_FAULTS if settings.chaos_require_approval_for_high_risk else set()


def _safety_summary() -> dict:
    from app.services.chaos.safety import allowed_environments

    return {
        "enabled": settings.chaos_enabled,
        "allowed_environments": sorted(allowed_environments()),
        "production_allowed": False,
        "max_duration_seconds": settings.chaos_max_duration_seconds,
        "max_concurrency": settings.chaos_max_concurrency,
        "max_requests_per_phase": settings.chaos_max_requests,
        "recovery_timeout_seconds": settings.chaos_recovery_timeout_seconds,
        "approval_required_for_high_risk": settings.chaos_require_approval_for_high_risk,
        "notes": [
            "Experiments only ever target a process this platform starts on 127.0.0.1.",
            "Production is excluded unconditionally and cannot be enabled by configuration.",
            "The process started for an experiment is always stopped and removed afterwards.",
        ],
    }


def run(session: Session, workflow_id: str, experiment_id: str, *, approved: bool = False, approved_by: str = "") -> ChaosRun:
    """Execute one experiment against the workflow's workspace and persist it."""
    workflow = session.get(Workflow, workflow_id)
    if workflow is None:
        raise ChaosUnavailableError(f"Workflow '{workflow_id}' not found.")

    workspace = workspace_path(workflow_id)
    if not workspace.is_dir():
        raise ChaosUnavailableError(
            "This workflow has no workspace to experiment on yet. Approve its proposed changes first."
        )

    spec = next((e for e in experiments.CATALOG if e.experiment_id == experiment_id), None)
    if spec is None:
        raise ChaosUnavailableError(f"Unknown chaos experiment '{experiment_id}'.")

    started_at = datetime.utcnow()
    result = experiments.run_experiment(
        workspace, experiment_id, environment=workflow.environment.value, approved=approved
    )
    return _persist(session, workflow, result, started_at, approved_by=approved_by)


def _persist(
    session: Session,
    workflow: Workflow,
    result: ExperimentResult,
    started_at: datetime,
    *,
    approved_by: str = "",
) -> ChaosRun:
    envelope = result.envelope
    run_row = ChaosRun(
        workflow_id=workflow.id,
        experiment_id=result.spec.experiment_id,
        name=result.spec.name,
        target=result.target,
        fault_type=result.spec.fault_type,
        category=result.spec.category,
        hypothesis=result.spec.hypothesis,
        expected_behavior=result.spec.expected_behavior,
        status=result.status,
        outcome=result.outcome,
        explanation=result.explanation,
        observed_behavior=result.observed_behavior,
        environment=workflow.environment.value,
        blast_radius=envelope.blast_radius if envelope else "",
        duration_seconds=result.duration_seconds,
        max_duration_seconds=envelope.duration_seconds if envelope else 0.0,
        intensity=result.spec.intensity
        or (f"{envelope.concurrency} concurrent requests" if envelope else ""),
        safety_constraints_json=json.dumps(envelope.constraints if envelope else []),
        abort_reason=result.abort_reason,
        aborted=result.aborted,
        requires_approval=bool(envelope.requires_approval) if envelope else False,
        approved_by=approved_by,
        recovered=result.recovered,
        time_to_detect_ms=result.time_to_detect_ms,
        time_to_recover_ms=result.time_to_recover_ms,
        target_url=result.target_url,
        target_description=result.target_description,
        code_version=_code_version(session, workflow),
        config_json=json.dumps(result.config, default=str),
        evidence_json=json.dumps(result.evidence),
        log_excerpt=result.log_excerpt[:4000],
        skip_reason=result.skip_reason,
        started_at=started_at,
        finished_at=datetime.utcnow(),
    )
    session.add(run_row)
    session.commit()
    session.refresh(run_row)

    for phase, metrics in result.phases.items():
        session.add(
            ChaosMeasurement(
                workflow_id=workflow.id,
                run_id=run_row.id,
                phase=phase,
                requests_sent=metrics.requests_sent,
                requests_succeeded=metrics.requests_succeeded,
                requests_failed=metrics.requests_failed,
                server_errors=metrics.server_errors,
                client_errors=metrics.client_errors,
                connection_errors=metrics.connection_errors,
                latency_p50_ms=metrics.p50,
                latency_p95_ms=metrics.p95,
                latency_p99_ms=metrics.p99,
                throughput_rps=metrics.throughput_rps,
                duration_ms=metrics.duration_ms,
                observations_json=json.dumps(metrics.observations, default=str),
            )
        )
    session.commit()
    return run_row


def history(session: Session, workflow_id: str) -> list[dict]:
    """Executed experiments for a workflow, newest first, with measurements."""
    runs = session.exec(
        select(ChaosRun).where(ChaosRun.workflow_id == workflow_id).order_by(ChaosRun.created_at.desc())
    ).all()
    return [_run_to_dict(session, run) for run in runs]


def _run_to_dict(session: Session, run: ChaosRun) -> dict:
    measurements = session.exec(
        select(ChaosMeasurement).where(ChaosMeasurement.run_id == run.id)
    ).all()
    by_phase = {m.phase: m for m in measurements}

    def phase(name: str) -> dict | None:
        metric = by_phase.get(name)
        if metric is None:
            return None
        answered = metric.requests_sent - metric.connection_errors
        return {
            "phase": name,
            "requests_sent": metric.requests_sent,
            "requests_succeeded": metric.requests_succeeded,
            "client_errors": metric.client_errors,
            "server_errors": metric.server_errors,
            "connection_errors": metric.connection_errors,
            # Rates are computed here from the stored counts, so the UI
            # never has to derive (or invent) them.
            "success_rate": round(metric.requests_succeeded / metric.requests_sent, 4)
            if metric.requests_sent
            else None,
            "availability": round(answered / metric.requests_sent, 4) if metric.requests_sent else None,
            "latency_p50_ms": metric.latency_p50_ms,
            "latency_p95_ms": metric.latency_p95_ms,
            "latency_p99_ms": metric.latency_p99_ms,
            "throughput_rps": metric.throughput_rps,
            "duration_ms": metric.duration_ms,
        }

    return {
        "id": run.id,
        "experiment_id": run.experiment_id,
        "name": run.name,
        "category": run.category,
        "fault_type": run.fault_type,
        "target": run.target,
        "target_url": run.target_url,
        "target_description": run.target_description,
        "hypothesis": run.hypothesis,
        "expected_behavior": run.expected_behavior,
        "status": run.status,
        "outcome": run.outcome,
        "explanation": run.explanation,
        "observed_behavior": run.observed_behavior,
        "environment": run.environment,
        "blast_radius": run.blast_radius,
        "intensity": run.intensity,
        "duration_seconds": run.duration_seconds,
        "safety_constraints": json.loads(run.safety_constraints_json or "[]"),
        "aborted": run.aborted,
        "abort_reason": run.abort_reason,
        "requires_approval": run.requires_approval,
        "approved_by": run.approved_by,
        "recovered": run.recovered,
        "time_to_detect_ms": run.time_to_detect_ms,
        "time_to_recover_ms": run.time_to_recover_ms,
        "code_version": run.code_version,
        "config": json.loads(run.config_json or "{}"),
        "evidence": json.loads(run.evidence_json or "[]"),
        "log_excerpt": run.log_excerpt,
        "skip_reason": run.skip_reason,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "phases": [p for p in (phase(ChaosPhase.BASELINE.value), phase(ChaosPhase.FAULT.value), phase(ChaosPhase.RECOVERY.value)) if p],
    }


def summary(session: Session, workflow_id: str) -> dict:
    """Aggregate outcome of the executed experiments.

    Counts only experiments that actually ran. A NOT_SUPPORTED or BLOCKED
    experiment is reported separately and never contributes to a pass
    rate, so the headline figure cannot be inflated by experiments that
    produced no verdict.
    """
    runs = session.exec(select(ChaosRun).where(ChaosRun.workflow_id == workflow_id)).all()
    executed = [r for r in runs if r.status == ChaosExperimentStatus.EXECUTED.value]
    confirmed = [r for r in executed if r.outcome == HypothesisOutcome.CONFIRMED.value]
    violated = [r for r in executed if r.outcome == HypothesisOutcome.VIOLATED.value]
    inconclusive = [r for r in executed if r.outcome == HypothesisOutcome.INCONCLUSIVE.value]
    decided = len(confirmed) + len(violated)
    return {
        "total": len(runs),
        "executed": len(executed),
        "confirmed": len(confirmed),
        "violated": len(violated),
        "inconclusive": len(inconclusive),
        "not_supported": sum(1 for r in runs if r.status == ChaosExperimentStatus.NOT_SUPPORTED.value),
        "blocked": sum(1 for r in runs if r.status == ChaosExperimentStatus.BLOCKED.value),
        "aborted": sum(1 for r in runs if r.aborted),
        # None (not 0) when no experiment produced a verdict.
        "hypothesis_confirmation_rate": round(len(confirmed) / decided, 4) if decided else None,
        "formula": "confirmed / (confirmed + violated); inconclusive, not-supported and blocked experiments excluded",
    }


def latest_runs_for_report(session: Session, workflow_id: str) -> list[dict]:
    """The newest run of each experiment, for the final report."""
    seen: set[str] = set()
    newest: list[dict] = []
    for run in history(session, workflow_id):
        if run["experiment_id"] in seen:
            continue
        seen.add(run["experiment_id"])
        newest.append(run)
    return newest


def chaos_workspace_exists(workflow_id: str) -> bool:
    return Path(workspace_path(workflow_id)).is_dir()
