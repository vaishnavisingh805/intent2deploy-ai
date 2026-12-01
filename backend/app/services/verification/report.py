"""The Test Trust report: every piece of evidence behind the verdict.

Built entirely from persisted rows, so the UI renders measurements
rather than computing or inferring anything. Where a figure could not be
measured it is returned as `null` with the reason beside it, so the
front end can show "not measured, because …" instead of a misleading
0%.
"""
from __future__ import annotations

import json

from sqlmodel import Session, select

from app.models.enums import (
    INDEPENDENT_PROVENANCES,
    ExecutionStatus,
    MutantStatus,
    RegressionClass,
    Severity,
    TestOutcome,
    TestPhase,
    TestProvenance,
)
from app.models.models import (
    AcceptanceCriterion,
    ChangedLineCoverage,
    ProposedChange,
    Mutant,
    MutationRun,
    TestCaseRecord,
    TestQualityFinding,
    TestRegression,
    TrustAssessment,
    Workflow,
)
from app.services.verification.quality import RULES


def build(session: Session, workflow_id: str) -> dict:
    from app.services.orchestrator import OrchestratorError

    workflow = session.get(Workflow, workflow_id)
    if workflow is None:
        raise OrchestratorError(f"Workflow '{workflow_id}' not found.")

    assessment = session.exec(
        select(TrustAssessment)
        .where(TrustAssessment.workflow_id == workflow_id)
        .order_by(TrustAssessment.created_at.desc())
    ).first()

    if assessment is None:
        return {
            "available": False,
            "reason": (
                "No test-trust assessment exists for this workflow yet. It is produced during validation, "
                "after the proposed changes are approved and tests are generated."
            ),
            "workflow_id": workflow_id,
        }

    return {
        "available": True,
        "workflow_id": workflow_id,
        "attempt": assessment.attempt,
        "decision": assessment.decision,
        "trust_level": assessment.trust_level,
        "policy": assessment.policy_name,
        "risk_tier": assessment.risk_tier,
        "created_at": assessment.created_at.isoformat(),
        "metrics": json.loads(assessment.metrics_json or "{}"),
        "reasons": json.loads(assessment.reasons_json or "[]"),
        "unverified": json.loads(assessment.unverified_json or "[]"),
        "waived_by": assessment.waived_by,
        "waiver_reason": assessment.waiver_reason,
        "tests": _tests_section(session, workflow_id, assessment.attempt),
        "regressions": _regressions_section(session, workflow_id),
        "coverage": _coverage_section(session, workflow_id),
        "mutation": _mutation_section(session, workflow_id),
        "criteria": _criteria_section(session, workflow_id),
        "quality": _quality_section(session, workflow_id),
        "policy_explained": _policy_section(assessment.risk_tier),
    }


def _tests_section(session: Session, workflow_id: str, attempt: int) -> dict:
    rows = session.exec(
        select(TestCaseRecord).where(
            TestCaseRecord.workflow_id == workflow_id,
            TestCaseRecord.phase == TestPhase.POST_CHANGE.value,
            TestCaseRecord.attempt == attempt,
        )
    ).all()
    baseline = session.exec(
        select(TestCaseRecord).where(
            TestCaseRecord.workflow_id == workflow_id, TestCaseRecord.phase == TestPhase.BASELINE.value
        )
    ).all()

    independent_values = {p.value for p in INDEPENDENT_PROVENANCES}
    by_provenance: dict[str, dict] = {}
    for row in rows:
        bucket = by_provenance.setdefault(
            row.provenance, {"provenance": row.provenance, "total": 0, "passed": 0, "failed": 0, "skipped": 0,
                             "independent": row.provenance in independent_values}
        )
        bucket["total"] += 1
        if row.outcome == TestOutcome.PASSED.value:
            bucket["passed"] += 1
        elif row.outcome in (TestOutcome.FAILED.value, TestOutcome.ERROR.value):
            bucket["failed"] += 1
        elif row.outcome == TestOutcome.SKIPPED.value:
            bucket["skipped"] += 1

    return {
        "baseline_recorded": len(baseline),
        "post_change_recorded": len(rows),
        "by_provenance": sorted(by_provenance.values(), key=lambda b: -b["total"]),
        "independent_total": sum(1 for r in rows if r.provenance in independent_values),
        "generated_total": sum(1 for r in rows if r.provenance == TestProvenance.LLM_GENERATED.value),
        "failing": [
            {"nodeid": r.nodeid, "provenance": r.provenance, "message": r.message[:400]}
            for r in rows
            if r.outcome in (TestOutcome.FAILED.value, TestOutcome.ERROR.value)
        ][:25],
        "note": (
            "Provenance decides how much a test proves. A test that shipped with the repository was written "
            "without knowledge of this change, so it is independent evidence. A test written by the same model "
            "that wrote the implementation is not, until it survives the independent checks below."
        ),
    }


def _regressions_section(session: Session, workflow_id: str) -> dict:
    rows = session.exec(select(TestRegression).where(TestRegression.workflow_id == workflow_id)).all()

    def of(classification: RegressionClass) -> list[dict]:
        return [
            {
                "nodeid": r.nodeid,
                "baseline_outcome": r.baseline_outcome,
                "post_change_outcome": r.post_change_outcome,
                "provenance": r.provenance,
                "message": r.message[:400],
            }
            for r in rows
            if r.classification == classification.value
        ]

    return {
        "regressions": of(RegressionClass.REGRESSION),
        "pre_existing_failures": of(RegressionClass.PRE_EXISTING_FAILURE),
        "fixed": of(RegressionClass.FIXED),
        "new_tests_failing": of(RegressionClass.NEW_TEST_FAIL),
        "new_tests_passing_count": sum(
            1 for r in rows if r.classification == RegressionClass.NEW_TEST_PASS.value
        ),
        "removed": of(RegressionClass.REMOVED),
        "note": (
            "A failure is only attributed to this change if the same test passed before it. Failures that were "
            "already present are listed separately and do not count against the change."
        ),
    }


def _coverage_section(session: Session, workflow_id: str) -> dict:
    rows = session.exec(select(ChangedLineCoverage).where(ChangedLineCoverage.workflow_id == workflow_id)).all()
    changes = session.exec(select(ProposedChange).where(ProposedChange.workflow_id == workflow_id)).all()
    from app.services.verification.diff_lines import is_application_code

    excluded = sorted({c.file for c in changes if not is_application_code(c.file)})
    if not rows:
        return {
            "available": False,
            "reason": "Changed-line coverage was not measured for this run.",
            "files": [],
            "excluded_files": excluded,
        }
    files = []
    total_changed = total_covered = 0
    for row in rows:
        changed = json.loads(row.changed_lines_json or "[]")
        covered = json.loads(row.covered_lines_json or "[]")
        missing = json.loads(row.missing_lines_json or "[]")
        total_changed += len(changed)
        total_covered += len(covered)
        files.append(
            {
                "file": row.file,
                "changed_lines": len(changed),
                "covered_lines": len(covered),
                "missing_lines": missing[:60],
                "coverage": round(len(covered) / len(changed), 4) if changed else None,
                "changed_branches": row.changed_branches,
                "covered_branches": row.covered_branches,
            }
        )
    return {
        "available": True,
        "measured_by": "coverage.py (branch mode)",
        "changed_lines": total_changed,
        "covered_changed_lines": total_covered,
        "coverage": round(total_covered / total_changed, 4) if total_changed else None,
        "files": sorted(files, key=lambda f: (f["coverage"] is None, f["coverage"] or 0)),
        "excluded_files": excluded,
        "note": (
            "Only the lines this change added or modified are counted, and only in application code. "
            "Whole-repository coverage barely moves when an untested function is added, so it cannot answer "
            "whether the change itself is tested. Delivery scaffolding (CI workflows, Dockerfiles, docs) is "
            "excluded and listed separately: it is run by CI, not by this repository's test suite, and its "
            "line count would otherwise swamp the application signal."
        ),
    }


def _mutation_section(session: Session, workflow_id: str) -> dict:
    run = session.exec(
        select(MutationRun).where(MutationRun.workflow_id == workflow_id).order_by(MutationRun.created_at.desc())
    ).first()
    if run is None:
        return {"available": False, "reason": "Mutation testing has not run for this workflow.", "mutants": []}

    mutants = session.exec(select(Mutant).where(Mutant.run_id == run.id)).all()
    return {
        "available": run.mutation_score is not None,
        "status": run.status,
        "engine": run.engine,
        "reason": run.skip_reason,
        "generated": run.generated,
        "killed": run.killed,
        "survived": run.survived,
        "timed_out": run.timed_out,
        "not_viable": run.not_viable,
        "not_covered": run.not_covered,
        "mutation_score": run.mutation_score,
        "formula": "killed / (killed + survived); not-covered, non-viable and timed-out mutants are excluded",
        "duration_ms": run.duration_ms,
        "target_files": json.loads(run.target_files_json or "[]"),
        "surviving": [
            {
                "mutant_id": m.mutant_id,
                "file": m.file,
                "line": m.line,
                "operator": m.operator,
                "description": m.description,
                "original_source": m.original_source,
            }
            for m in mutants
            if m.status == MutantStatus.SURVIVED.value
        ],
        "mutants": [
            {
                "mutant_id": m.mutant_id,
                "file": m.file,
                "line": m.line,
                "operator": m.operator,
                "description": m.description,
                "status": m.status,
                "killed_by": json.loads(m.killed_by_json or "[]"),
                "duration_ms": m.duration_ms,
            }
            for m in sorted(mutants, key=lambda m: m.mutant_id)
        ],
        "note": (
            "Each mutant is a small deliberate defect injected into the changed lines, in a throwaway copy of "
            "the workspace. A surviving mutant is a defect the tests did not detect. A high score is evidence "
            "the tests are sensitive — it is not a measure of correctness, and equivalent mutants (a change "
            "that cannot alter behaviour) can survive legitimately."
        ),
    }


def _criteria_section(session: Session, workflow_id: str) -> dict:
    rows = session.exec(select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == workflow_id)).all()
    verified = sum(1 for r in rows if r.status == ExecutionStatus.PASSED.value)
    return {
        "total": len(rows),
        "verified": verified,
        "coverage": round(verified / len(rows), 4) if rows else None,
        "criteria": [
            {
                "criterion_id": r.criterion_id,
                "text": r.text,
                "source": r.source,
                "category": r.category,
                "status": r.status,
                "verified_by": json.loads(r.verified_by_json or "[]"),
            }
            for r in sorted(rows, key=lambda r: r.criterion_id)
        ],
        "note": (
            "Criteria are derived from the developer's intent and the approved plan, not from the generated "
            "code, so they are an independent specification. Tests are linked to criteria by a documented "
            "token-overlap heuristic; a link means a test appears to address the criterion, not that it fully "
            "verifies it."
        ),
    }


def _quality_section(session: Session, workflow_id: str) -> dict:
    rows = session.exec(select(TestQualityFinding).where(TestQualityFinding.workflow_id == workflow_id)).all()
    order = {Severity.CRITICAL.value: 0, Severity.HIGH.value: 1, Severity.MEDIUM.value: 2, Severity.LOW.value: 3}
    return {
        "total": len(rows),
        "critical": sum(1 for r in rows if r.severity == Severity.CRITICAL.value and not r.advisory),
        "high": sum(1 for r in rows if r.severity == Severity.HIGH.value and not r.advisory),
        "findings": [
            {
                "rule_id": r.rule_id,
                "rule_name": r.rule_name,
                "severity": r.severity,
                "test_file": r.test_file,
                "nodeid": r.nodeid,
                "detail": r.detail,
                "evidence": json.loads(r.evidence_json or "[]"),
                "advisory": r.advisory,
                "explains": RULES.get(r.rule_id, {}).get("explains", ""),
            }
            for r in sorted(rows, key=lambda r: (order.get(r.severity, 9), r.rule_id))
        ],
        "note": (
            "Every finding comes from parsing the test's own source and comparing it with the change. No model "
            "is asked to rate its own tests: a model that wrote a wrong implementation and matching tests would "
            "rate those tests highly. Findings marked advisory are never sufficient on their own to block."
        ),
    }


def _policy_section(risk_tier: str) -> dict:
    from app.services.verification.gate import policy_for

    policy = policy_for(risk_tier)

    def as_percent(value: float | None) -> str | None:
        return f"{value:.0%}" if value is not None else None

    return {
        "name": policy.name,
        "risk_tier": risk_tier,
        "min_changed_line_coverage": as_percent(policy.min_changed_line_coverage),
        "min_mutation_score": as_percent(policy.min_mutation_score),
        "min_requirement_coverage": as_percent(policy.min_requirement_coverage),
        "require_independent_evidence": policy.require_independent_evidence,
        "require_mutation_verdict": policy.require_mutation_verdict,
        "block_on_unmeasured": policy.block_on_unmeasured,
        "how_tier_is_chosen": (
            "The tier comes from the risk engine's open findings and the paths the change touches — a change to "
            "payment, billing, authentication or security code is treated as critical. It is never chosen by "
            "the model that wrote the change."
        ),
    }
