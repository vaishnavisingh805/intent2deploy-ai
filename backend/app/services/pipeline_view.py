"""Builds the Part A2 pipeline visualization from real persisted workflow
state. Every field is derived from an actual database row — never a
fabricated status. Stage statuses use `PipelineStageStatus` (Part A2):
PENDING, RUNNING, PASSED, FAILED, BLOCKED, AWAITING_APPROVAL, SKIPPED,
NOT_APPLICABLE.
"""
from __future__ import annotations

import json

from sqlmodel import Session, select

from app.models.enums import WorkflowState
from app.models.models import (
    ChaosExperiment,
    ChaosRun,
    CIRun,
    GeneratedTest,
    GitOperation,
    GuardrailCheck,
    Plan,
    ProductionReadinessAssessment,
    ProposedChange,
    RepairAttempt,
    Repository,
    RetrievedDocument,
    RiskItem,
    TrustAssessment,
    ValidationResult,
    Workflow,
)
from app.core.config import settings
from app.services.github import github_ops


def _stage(
    name: str,
    status: str,
    *,
    timestamp: str | None = None,
    duration_ms: int | None = None,
    input_: str = "",
    output: str = "",
    evidence: list[str] | None = None,
    approval_state: str | None = None,
    guardrails_triggered: list[dict] | None = None,
) -> dict:
    return {
        "name": name,
        "status": status,
        "timestamp": timestamp,
        "duration_ms": duration_ms,
        "input": input_,
        "output": output,
        "evidence": evidence or [],
        "approval_state": approval_state,
        "guardrails_triggered": guardrails_triggered or [],
    }


def build_pipeline(session: Session, workflow_id: str) -> dict:
    from app.services.orchestrator import OrchestratorError

    workflow = session.get(Workflow, workflow_id)
    if workflow is None:
        raise OrchestratorError(f"Workflow '{workflow_id}' not found.")

    repository = session.get(Repository, workflow.repository_id)
    plan = session.exec(select(Plan).where(Plan.workflow_id == workflow_id).order_by(Plan.created_at.desc())).first()
    evidence_rows = session.exec(select(RetrievedDocument).where(RetrievedDocument.workflow_id == workflow_id)).all()
    changes = session.exec(select(ProposedChange).where(ProposedChange.workflow_id == workflow_id)).all()
    tests = session.exec(select(GeneratedTest).where(GeneratedTest.workflow_id == workflow_id)).all()
    validations = session.exec(select(ValidationResult).where(ValidationResult.workflow_id == workflow_id)).all()
    repairs = session.exec(select(RepairAttempt).where(RepairAttempt.workflow_id == workflow_id)).all()
    risks = session.exec(select(RiskItem).where(RiskItem.workflow_id == workflow_id)).all()
    chaos = session.exec(select(ChaosExperiment).where(ChaosExperiment.workflow_id == workflow_id)).all()
    readiness = session.exec(
        select(ProductionReadinessAssessment).where(ProductionReadinessAssessment.workflow_id == workflow_id).order_by(ProductionReadinessAssessment.created_at.desc())
    ).first()
    git_ops_rows = session.exec(select(GitOperation).where(GitOperation.workflow_id == workflow_id)).all()
    guardrail_checks = session.exec(select(GuardrailCheck).where(GuardrailCheck.workflow_id == workflow_id)).all()

    def guardrails_for(checkpoint_prefix: str) -> list[dict]:
        return [
            {"guardrail_id": g.guardrail_id, "name": g.name, "status": g.status}
            for g in guardrail_checks
            if g.enforcement_point.startswith(checkpoint_prefix)
        ]

    stages: list[dict] = []

    stages.append(
        _stage(
            "Developer Intent",
            "PASSED",
            timestamp=workflow.created_at.isoformat(),
            input_=workflow.intent,
            output=workflow.intent,
        )
    )

    if plan is not None:
        stages.append(
            _stage(
                "Intent Understanding",
                "PASSED",
                timestamp=plan.created_at.isoformat(),
                duration_ms=workflow.planning_ms,
                input_=workflow.intent,
                output=plan.summary,
            )
        )
    else:
        stages.append(_stage("Intent Understanding", "RUNNING" if workflow.state == WorkflowState.PLANNING else "PENDING"))

    stages.append(
        _stage(
            "Production Context",
            "PASSED" if any(g.guardrail_id == "DEPLOY-02" and g.status == "PASSED" for g in guardrail_checks) else "BLOCKED" if any(g.guardrail_id == "DEPLOY-02" and g.status == "BLOCKED" for g in guardrail_checks) else "PENDING",
            output=f"environment={workflow.environment.value}",
            guardrails_triggered=guardrails_for("workflow_creation"),
        )
    )

    if workflow.project_mode == "greenfield":
        # No source code to retrieve from or analyze: these stages are skipped,
        # and the architecture comes from the generated design instead.
        stages.append(
            _stage("Repository RAG", "SKIPPED", output="Skipped: the repository has no source code (new project).")
        )
        design = json.loads(workflow.greenfield_design_json) if workflow.greenfield_design_json else None
        stages.append(
            _stage(
                "Architecture Analysis",
                "PASSED" if design else ("RUNNING" if workflow.state == WorkflowState.PLANNING else "PENDING"),
                output=(
                    f"Designed: {design['stack']} · {len(design['components'])} component(s) · {len(design['files'])} file(s)"
                    if design
                    else ""
                ),
                evidence=[f"{c['name']}: {c['responsibility']}" for c in design["components"]] if design else [],
            )
        )
    else:
        if evidence_rows:
            stages.append(
                _stage(
                    "Repository RAG",
                    "PASSED",
                    duration_ms=workflow.retrieval_ms,
                    input_=workflow.intent,
                    output=f"{len(evidence_rows)} evidence chunk(s) retrieved",
                    evidence=[f"{e.file}:{e.start_line}-{e.end_line}" for e in evidence_rows[:10]],
                )
            )
        else:
            stages.append(_stage("Repository RAG", "PASSED" if repository and repository.indexed_at else "PENDING"))

        stages.append(
            _stage(
                "Architecture Analysis",
                "PASSED" if repository and repository.indexed_at else "PENDING",
                output="Available on demand via /architecture" if repository and repository.indexed_at else "",
            )
        )

    if risks:
        open_critical = sum(1 for r in risks if r.severity == "CRITICAL" and r.status == "OPEN")
        stages.append(
            _stage(
                "Risk Analysis",
                "FAILED" if open_critical else "PASSED",
                output=f"{len(risks)} risk(s) identified, {open_critical} open CRITICAL",
                evidence=[r.title for r in risks[:5]],
                guardrails_triggered=guardrails_for("risk_analysis"),
            )
        )
    else:
        stages.append(_stage("Risk Analysis", "PENDING" if plan else "PENDING"))

    if plan is not None:
        if plan.approved is True:
            plan_status = "PASSED"
        elif plan.approved is False:
            plan_status = "FAILED"
        elif workflow.state == WorkflowState.AWAITING_PLAN_APPROVAL:
            plan_status = "AWAITING_APPROVAL"
        else:
            plan_status = "PENDING"
        stages.append(
            _stage(
                "Engineering Plan",
                plan_status,
                output=plan.summary,
                approval_state="approved" if plan.approved else ("rejected" if plan.approved is False else "pending"),
                guardrails_triggered=guardrails_for("planning"),
            )
        )
    else:
        stages.append(_stage("Engineering Plan", "PENDING"))

    approval_events = [g for g in guardrail_checks if g.guardrail_id == "DEPLOY-03"]
    if approval_events:
        last = approval_events[-1]
        stages.append(
            _stage(
                "Human Approval",
                "PASSED" if last.status == "PASSED" else "BLOCKED",
                output=last.trigger_condition,
                guardrails_triggered=[{"guardrail_id": g.guardrail_id, "name": g.name, "status": g.status} for g in approval_events],
            )
        )
    else:
        stages.append(_stage("Human Approval", "PENDING"))

    # Only the latest evaluation of each codegen guardrail counts: a block from
    # an earlier, replaced generation attempt no longer applies.
    latest_by_id: dict[str, GuardrailCheck] = {}
    for g in sorted((g for g in guardrail_checks if g.enforcement_point == "codegen"), key=lambda g: g.evaluated_at):
        latest_by_id[g.guardrail_id] = g
    latest_codegen_checks = list(latest_by_id.values())

    if changes:
        blocked_codegen = [g for g in latest_codegen_checks if g.status == "BLOCKED"]
        stages.append(
            _stage(
                "Code Generation",
                "BLOCKED" if blocked_codegen else "PASSED",
                duration_ms=workflow.codegen_ms,
                output=f"{len(changes)} file(s) changed: {', '.join(c.file for c in changes)}",
                guardrails_triggered=guardrails_for("codegen"),
            )
        )
    else:
        stages.append(_stage("Code Generation", "BLOCKED" if any(g.status == "BLOCKED" for g in latest_codegen_checks) else "PENDING"))

    stages.append(
        _stage(
            "Test Generation",
            "PASSED" if tests else "PENDING",
            duration_ms=workflow.testgen_ms,
            output=f"{len(tests)} test(s) generated" if tests else "",
        )
    )

    # Test Trust (Part 4): whether the tests were shown to be capable of
    # detecting a defect. Generated tests passing is NOT this stage passing.
    trust = session.exec(
        select(TrustAssessment).where(TrustAssessment.workflow_id == workflow_id).order_by(TrustAssessment.created_at.desc())
    ).first()
    if trust is None:
        stages.append(
            _stage(
                "Test Trust",
                "RUNNING" if workflow.state == WorkflowState.VALIDATING else "PENDING",
                output="Produced during validation, once there are changes and tests to assess.",
            )
        )
    else:
        trust_status = {"PASS": "PASSED", "WARN": "PASSED", "BLOCK": "BLOCKED"}.get(trust.decision, "PENDING")
        stages.append(
            _stage(
                "Test Trust",
                trust_status,
                timestamp=trust.created_at.isoformat(),
                output=f"{trust.decision} · evidence is {trust.trust_level} · {trust.risk_tier} policy",
                evidence=json.loads(trust.reasons_json or "[]")[:6],
                guardrails_triggered=[
                    {"guardrail_id": g.guardrail_id, "name": g.name, "status": g.status}
                    for g in guardrail_checks
                    if g.guardrail_id == "CICD-09"
                ],
            )
        )

    # Chaos experiments (Part 5/6): only experiments that actually executed
    # count. NOT_SUPPORTED/BLOCKED runs are reported, never as a pass.
    chaos_runs = session.exec(select(ChaosRun).where(ChaosRun.workflow_id == workflow_id)).all()
    if not chaos_runs:
        stages.append(
            _stage(
                "Chaos Experiments",
                "NOT_RUN",
                output="No experiment has been executed for this workflow yet.",
            )
        )
    else:
        executed = [r for r in chaos_runs if r.status == "EXECUTED"]
        violated = [r for r in executed if r.outcome == "VIOLATED"]
        confirmed = [r for r in executed if r.outcome == "CONFIRMED"]
        inconclusive = [r for r in executed if r.outcome == "INCONCLUSIVE"]
        if violated:
            chaos_status = "FAILED"
        elif confirmed:
            chaos_status = "PASSED"
        else:
            chaos_status = "NOT_APPLICABLE"
        stages.append(
            _stage(
                "Chaos Experiments",
                chaos_status,
                timestamp=max(r.created_at for r in chaos_runs).isoformat(),
                output=(
                    f"{len(executed)} executed · {len(confirmed)} hypothesis confirmed · "
                    f"{len(violated)} violated · {len(inconclusive)} inconclusive"
                ),
                evidence=[f"{r.experiment_id}: {r.outcome} — {r.explanation[:120]}" for r in chaos_runs[:6]],
            )
        )

    applicable_chaos = [c for c in chaos if c.result not in ("NOT_APPLICABLE", "PRE_EXISTING")]
    preexisting = sum(1 for c in chaos if c.result == "PRE_EXISTING")
    preexisting_note = f" · {preexisting} pre-existing issue(s) outside this change" if preexisting else ""
    stages.append(
        _stage(
            "Resilience Testing",
            "PASSED" if applicable_chaos and all(c.result == "PASSED" for c in applicable_chaos) else ("FAILED" if applicable_chaos else "PENDING"),
            output=(f"{len(applicable_chaos)} applicable experiment(s)" + preexisting_note) if chaos else "",
        )
    )
    stages.append(
        _stage(
            "Chaos Simulation",
            "PASSED" if applicable_chaos and all(c.result == "PASSED" for c in applicable_chaos) else ("FAILED" if applicable_chaos else "NOT_APPLICABLE" if chaos else "PENDING"),
            output=(f"{sum(1 for c in chaos if c.result == 'PASSED')}/{len(applicable_chaos)} passed" if applicable_chaos else "") + preexisting_note,
            evidence=[f"{c.experiment_id}: {c.fault} -> {c.result}" for c in chaos[:6]],
        )
    )

    if validations:
        max_attempt = max(v.attempt for v in validations)
        latest = [v for v in validations if v.attempt == max_attempt]
        passed = all(v.status == "passed" for v in latest if v.stage in ("syntax", "unit_tests"))
        stages.append(
            _stage(
                "Validation",
                "PASSED" if passed else "FAILED",
                duration_ms=workflow.validation_ms,
                output=", ".join(f"{v.stage}={v.status}" for v in latest),
                guardrails_triggered=guardrails_for("validation"),
            )
        )
    else:
        stages.append(_stage("Validation", "RUNNING" if workflow.state == WorkflowState.VALIDATING else "PENDING"))

    # Proposals left pending when validation then passed were never needed.
    latest_validation_passed = False
    if validations:
        top = max(v.attempt for v in validations)
        latest_validation_passed = all(
            v.status == "passed" for v in validations if v.attempt == top and v.stage in ("syntax", "unit_tests")
        )
    repairs = [
        r for r in repairs if r.result != "superseded" and not (latest_validation_passed and r.approved is None)
    ]
    if repairs:
        stages.append(
            _stage(
                "AI Repair",
                "PASSED" if any(r.result == "passed" for r in repairs) else "FAILED",
                output=f"{len(repairs)} repair attempt(s)",
                guardrails_triggered=guardrails_for("repair"),
            )
        )
    else:
        stages.append(_stage("AI Repair", "SKIPPED"))

    if readiness is not None:
        stages.append(
            _stage(
                "Production Readiness",
                {"READY": "PASSED", "READY_WITH_WARNINGS": "PASSED", "NOT_READY": "BLOCKED"}[readiness.decision],
                output=readiness.decision,
                evidence=json.loads(readiness.reasons_json),
            )
        )
    else:
        stages.append(_stage("Production Readiness", "PENDING"))

    remote_ci = session.exec(
        select(CIRun).where(CIRun.workflow_id == workflow_id, CIRun.provider == "github_actions").order_by(CIRun.timestamp.desc())
    ).first()
    ci_event = next((g for g in reversed(guardrail_checks) if g.guardrail_id == "CICD-01"), None)
    if remote_ci is not None and remote_ci.status not in ("not_pushed", "no_workflows"):
        # Real GitHub Actions result for the pushed branch takes precedence over local validation.
        remote_status = {"success": "PASSED", "failure": "FAILED", "cancelled": "FAILED", "timed_out": "FAILED",
                         "queued": "RUNNING", "in_progress": "RUNNING"}.get(remote_ci.status, "PENDING")
        stages.append(_stage("CI/CD", remote_status, output=f"GitHub Actions: {remote_ci.conclusion}", evidence=[remote_ci.url] if remote_ci.url else []))
    elif ci_event:
        stages.append(
            _stage("CI/CD", "PASSED" if ci_event.status == "PASSED" else "FAILED", output=f"Local validation: {ci_event.trigger_condition}")
        )
    elif not github_ops.is_configured():
        stages.append(_stage("CI/CD", "NOT_APPLICABLE", output="NOT_CONFIGURED — GITHUB_TOKEN/OWNER/REPO not set"))
    else:
        stages.append(_stage("CI/CD", "PENDING"))

    # Feature-branch delivery: branch pushed -> PR open (awaiting merge approval) -> merged into main.
    merged_op = next((g for g in reversed(git_ops_rows) if g.operation == "merged"), None)
    pr_op = next((g for g in reversed(git_ops_rows) if g.operation == "pr_created"), None)
    push_op = next((g for g in reversed(git_ops_rows) if g.operation == "push"), None)
    released_op = next((g for g in reversed(git_ops_rows) if g.operation == "released"), None)
    staging_flow = bool(settings.staging_branch) and workflow.base_branch == settings.staging_branch
    if released_op:
        pr_stage = _stage("GitHub / PR", "PASSED", output=f"Released to main: {released_op.detail} ({released_op.ref[:8]})", approval_state="approved")
    elif merged_op and staging_flow:
        pr_stage = _stage("GitHub / PR", "AWAITING_APPROVAL",
                          output=f"Merged into {workflow.base_branch}: {merged_op.detail}. Run and check {workflow.base_branch}, then release it to main.",
                          approval_state="pending")
    elif merged_op:
        pr_stage = _stage("GitHub / PR", "PASSED", output=f"Merged: {merged_op.detail} ({merged_op.ref[:8]})", approval_state="approved")
    elif pr_op:
        pr_stage = _stage("GitHub / PR", "AWAITING_APPROVAL", output=f"PR #{pr_op.ref} open → {workflow.base_branch}: {pr_op.detail}",
                          approval_state="pending")
    elif push_op:
        pr_stage = _stage("GitHub / PR", "RUNNING", output=f"Pushed {push_op.detail}; pull request not opened yet")
    else:
        pr_stage = _stage(
            "GitHub / PR",
            "NOT_APPLICABLE" if github_ops.resolve_target(repository) is None else "PENDING",
            output=f"Feature branch {workflow.branch_name} → {workflow.base_branch}" if workflow.branch_name else "",
        )
    stages.append(pr_stage)

    # The work is only delivered once its pull request is merged (or there is no
    # GitHub delivery at all): until then the report waits, even after CI passed.
    delivered = pr_stage["status"] in ("PASSED", "NOT_APPLICABLE")
    if workflow.state == WorkflowState.COMPLETED and delivered:
        stages.append(_stage("Final Report", "PASSED"))
    elif workflow.state == WorkflowState.COMPLETED:
        waiting = ("Waiting for the pull request to be approved and merged."
                   if pr_stage["status"] == "AWAITING_APPROVAL" and not merged_op
                   else f"Waiting for {workflow.base_branch} to be released to main." if merged_op
                   else "Waiting for the pull request to be opened.")
        stages.append(_stage("Final Report", "PENDING", output=waiting))
    else:
        stages.append(_stage("Final Report", "PENDING"))

    return {"workflow_id": workflow_id, "stages": stages}
