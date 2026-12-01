"""Runs the verification pipeline and persists its evidence.

Two entry points, matching the two sides of a change:

  `run_baseline`  executed against the repository BEFORE the change is
                  applied, so later failures can be attributed
  `run_post_change` executed against the validated workspace: coverage,
                  property tests, test-quality analysis, mutation
                  testing, requirement tracing, then the gate

Everything written here is a real measurement from a real execution. If
a step cannot run, its status says so and its metric is unavailable —
nothing is defaulted to a passing value.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session, select

from app.core.config import settings
from app.models.enums import (
    ExecutionStatus,
    Severity,
    TestPhase,
)
from app.models.models import (
    AcceptanceCriterion,
    ChangedLineCoverage,
    GeneratedTest,
    Mutant,
    MutationRun,
    Plan,
    ProposedChange,
    Repository,
    TestCaseRecord,
    TestQualityFinding,
    TestRegression,
    TrustAssessment,
    Workflow,
)
from app.services.verification import (
    acceptance,
    coverage_map,
    diff_lines,
    gate,
    mutation,
    properties,
    provenance,
    quality,
    regression,
    testrun,
)

#: Changes touching these areas are treated as higher risk, because a
#: silent defect there is costly and hard to detect in production.
_ELEVATED_PATH_HINTS = ("payment", "billing", "charge", "auth", "security", "permission", "token", "order")
_CRITICAL_PATH_HINTS = ("payment", "billing", "charge", "auth", "security", "credential")


@dataclass
class BaselineResult:
    status: str
    run: testrun.TestRunResult | None = None


def _changed_files(session: Session, workflow_id: str) -> list[tuple[str, str]]:
    rows = session.exec(select(ProposedChange).where(ProposedChange.workflow_id == workflow_id)).all()
    return [(r.file, r.patch) for r in rows]


def risk_tier(session: Session, workflow: Workflow, changed_files: list[str]) -> str:
    """Decide which gate policy applies.

    Driven by the existing risk engine's findings plus the nature of the
    touched paths — not by the model's own opinion of its change.
    """
    from app.models.models import RiskItem

    risks = session.exec(select(RiskItem).where(RiskItem.workflow_id == workflow.id)).all()
    severities = {r.severity for r in risks if r.status == "OPEN"}
    haystack = " ".join(changed_files).lower() + " " + (workflow.intent or "").lower()

    if Severity.CRITICAL.value in severities or any(h in haystack for h in _CRITICAL_PATH_HINTS):
        return "critical"
    if Severity.HIGH.value in severities or any(h in haystack for h in _ELEVATED_PATH_HINTS):
        return "elevated"
    return "standard"


# ---------------------------------------------------------------------------
# Baseline (before the change)
# ---------------------------------------------------------------------------
def run_baseline(session: Session, workflow: Workflow, workspace: Path) -> BaselineResult:
    """Run the pre-change test suite and persist per-test results.

    This is what makes "did my change break this?" answerable. The
    workspace at this point still holds the unmodified repository.
    """
    if not settings.test_trust_enabled:
        return BaselineResult(status=ExecutionStatus.SKIPPED.value)

    run = testrun.run_tests(
        workspace,
        workflow.test_command,
        tag="baseline",
        timeout=settings.test_trust_timeout_seconds,
    )
    repository = session.get(Repository, workflow.repository_id)
    index = provenance.build_index(Path(repository.local_path) if repository else workspace, [])

    for case in run.cases:
        session.add(
            TestCaseRecord(
                workflow_id=workflow.id,
                nodeid=case.nodeid,
                file=case.file,
                name=case.name,
                phase=TestPhase.BASELINE.value,
                attempt=workflow.repair_attempts,
                outcome=case.outcome,
                provenance=index.for_nodeid(case.nodeid),
                duration_ms=case.duration_ms,
                message=case.message[:1000],
            )
        )
    session.commit()
    return BaselineResult(status=run.status, run=run)


def _baseline_run_from_db(session: Session, workflow_id: str) -> testrun.TestRunResult | None:
    """Rebuild the baseline run from persisted rows.

    Validation can happen in a later request than the baseline, so the
    comparison reads the stored evidence rather than relying on an
    in-memory object.
    """
    rows = session.exec(
        select(TestCaseRecord).where(
            TestCaseRecord.workflow_id == workflow_id,
            TestCaseRecord.phase == TestPhase.BASELINE.value,
        )
    ).all()
    if not rows:
        return None
    cases = [
        testrun.TestCaseResult(
            nodeid=r.nodeid, file=r.file, name=r.name, outcome=r.outcome, duration_ms=r.duration_ms, message=r.message
        )
        for r in rows
    ]
    return testrun.TestRunResult(
        status=ExecutionStatus.PASSED.value,
        command="(baseline, from stored results)",
        exit_code=None,
        cases=cases,
        junit_available=True,
    )


# ---------------------------------------------------------------------------
# Post-change verification
# ---------------------------------------------------------------------------
def run_post_change(session: Session, workflow: Workflow, workspace: Path) -> TrustAssessment | None:
    """Gather every independent signal about the change and gate on it."""
    if not settings.test_trust_enabled:
        return None

    attempt = workflow.repair_attempts
    _clear_previous_attempt(session, workflow.id, attempt)

    changes = _changed_files(session, workflow.id)
    changed_files = [f for f, _ in changes]
    # Delivery scaffolding (CI workflows, Dockerfiles, docs) is excluded
    # from the measured set: it is not behaviour the repository's tests
    # execute, and its line count would swamp the application signal.
    changed_lines, excluded_from_measurement = diff_lines.changed_lines_by_file(changes)
    repository = session.get(Repository, workflow.repository_id)
    source_repo = Path(repository.local_path) if repository else workspace

    generated_rows = session.exec(select(GeneratedTest).where(GeneratedTest.workflow_id == workflow.id)).all()
    generated_test_files = sorted({r.file for r in generated_rows})

    # --- Layer D: property tests, written before the measured run so
    #     they are part of it.
    property_report = properties.write(workspace, changed_files)
    property_files = [property_report.test_file] if property_report.candidates else []

    # --- the measured run: per-test results + changed-line coverage
    run, coverage_json = testrun.run_tests_with_coverage(
        workspace, workflow.test_command, tag="verify", timeout=settings.test_trust_timeout_seconds
    )
    property_report = properties.record_execution(
        property_report, run.stdout, {c.nodeid: c.outcome for c in run.cases}
    )

    index = provenance.build_index(source_repo, generated_test_files, property_files=property_files)
    for case in run.cases:
        session.add(
            TestCaseRecord(
                workflow_id=workflow.id,
                nodeid=case.nodeid,
                file=case.file,
                name=case.name,
                phase=TestPhase.POST_CHANGE.value,
                attempt=attempt,
                outcome=case.outcome,
                provenance=index.for_nodeid(case.nodeid),
                duration_ms=case.duration_ms,
                message=case.message[:1000],
            )
        )

    # A run that produced no verdict measured nothing. Deriving coverage
    # from it would report "0 of 235 changed lines covered", which reads
    # as a real measurement of untested code when in fact no test ran.
    run_produced_a_verdict = run.status in (ExecutionStatus.PASSED.value, ExecutionStatus.FAILED.value)
    coverage_report = (
        coverage_map.build(
            coverage_json,
            changed_lines,
            unavailable_reason=run.note,
            excluded_files=excluded_from_measurement,
        )
        if run_produced_a_verdict
        else coverage_map.CoverageReport(
            available=False,
            unavailable_reason=(
                f"The test run produced no verdict ({run.status}), so nothing was measured. "
                + (run.note or "")
            ).strip(),
        )
    )
    for file_coverage in coverage_report.files:
        session.add(
            ChangedLineCoverage(
                workflow_id=workflow.id,
                file=file_coverage.file,
                changed_lines_json=json.dumps(file_coverage.changed_lines),
                covered_lines_json=json.dumps(file_coverage.covered_lines),
                missing_lines_json=json.dumps(file_coverage.missing_lines),
                changed_branches=file_coverage.changed_branches,
                covered_branches=file_coverage.covered_branches,
            )
        )

    # --- Layer F: regression classification
    baseline_run = _baseline_run_from_db(session, workflow.id)
    regression_report = regression.compare(baseline_run, run)
    for delta in regression_report.deltas:
        if delta.classification == "STABLE_PASS":
            continue  # the common case; storing every row adds noise, not evidence
        session.add(
            TestRegression(
                workflow_id=workflow.id,
                nodeid=delta.nodeid,
                classification=delta.classification,
                baseline_outcome=delta.baseline_outcome,
                post_change_outcome=delta.post_change_outcome,
                provenance=index.for_nodeid(delta.nodeid),
                message=delta.message[:1000],
            )
        )

    # --- 3.2: deterministic test-quality analysis of the generated tests
    existing_signatures = quality.signatures_for_existing_tests(source_repo, index.pre_existing_files)
    quality_findings: list[tuple[str, str, bool]] = []
    densities: list[float] = []
    for test_file in generated_test_files:
        path = workspace / test_file
        if not path.is_file():
            continue
        file_quality = quality.analyse_file(
            test_file,
            path.read_text(encoding="utf-8", errors="ignore"),
            workspace=workspace,
            changed_files=changed_files,
            existing_signatures=existing_signatures,
        )
        if file_quality.assertion_density is not None:
            densities.append(file_quality.assertion_density)
        for finding in file_quality.findings:
            quality_findings.append((finding.rule_id, finding.severity, finding.advisory))
            session.add(
                TestQualityFinding(
                    workflow_id=workflow.id,
                    test_file=finding.test_file,
                    nodeid=finding.nodeid,
                    rule_id=finding.rule_id,
                    rule_name=finding.rule_name,
                    severity=finding.severity,
                    detail=finding.detail,
                    evidence_json=json.dumps(finding.evidence[:10]),
                    advisory=finding.advisory,
                )
            )
        # Record measured assertion counts against the test rows.
        for function in file_quality.functions:
            for row in session.exec(
                select(TestCaseRecord).where(
                    TestCaseRecord.workflow_id == workflow.id,
                    TestCaseRecord.nodeid == function.nodeid,
                    TestCaseRecord.phase == TestPhase.POST_CHANGE.value,
                    TestCaseRecord.attempt == attempt,
                )
            ).all():
                row.assertion_count = function.assertion_count
                session.add(row)
    session.commit()

    # --- Layer C: acceptance criteria and traceability
    plan = session.exec(
        select(Plan).where(Plan.workflow_id == workflow.id).order_by(Plan.created_at.desc())
    ).first()
    plan_criteria = json.loads(plan.acceptance_criteria_json) if plan else []
    criteria = acceptance.extract(workflow.intent, plan_criteria)
    all_test_files = sorted(set(index.pre_existing_files) | set(generated_test_files) | set(property_files))
    criteria = acceptance.trace(
        criteria,
        workspace,
        all_test_files,
        {c.nodeid: c.outcome for c in run.cases},
        regression_comparable=regression_report.comparable,
        has_regressions=regression_report.has_regressions,
    )
    for criterion in criteria:
        session.add(
            AcceptanceCriterion(
                workflow_id=workflow.id,
                criterion_id=criterion.criterion_id,
                text=criterion.text,
                source=criterion.source,
                category=criterion.category,
                verified_by_json=json.dumps(criterion.verified_by[:20]),
                status=criterion.status,
            )
        )
    session.commit()

    # --- Layer E: mutation testing
    # Mutation only means something if the suite can run at all: against a
    # suite that does not collect, every mutant "survives" for a reason
    # that has nothing to do with the tests' quality.
    if run_produced_a_verdict:
        mutation_report = _run_mutation(session, workflow, workspace, changed_lines, coverage_report)
    else:
        mutation_report = _skipped_mutation(
            session,
            workflow,
            f"The test run produced no verdict ({run.status}), so mutation testing was not attempted: "
            "every mutant would appear to survive for reasons unrelated to the tests.",
        )

    # --- the gate
    tier = risk_tier(session, workflow, changed_files)
    gate_input = gate.GateInput(
        test_cases=[(c.nodeid, c.outcome, index.for_nodeid(c.nodeid)) for c in run.cases],
        post_change_status=run.status,
        baseline_status=baseline_run.status if baseline_run else ExecutionStatus.NOT_RUN.value,
        regression_comparable=regression_report.comparable,
        regressions=len(regression_report.regressions),
        pre_existing_failures=len(regression_report.pre_existing_failures),
        regression_unavailable_reason=regression_report.unavailable_reason,
        coverage_available=coverage_report.available,
        changed_line_coverage=coverage_report.changed_line_coverage,
        changed_branch_coverage=coverage_report.changed_branch_coverage,
        changed_lines=coverage_report.total_changed_lines,
        covered_changed_lines=coverage_report.total_covered_changed_lines,
        coverage_unavailable_reason=coverage_report.unavailable_reason,
        mutation_status=mutation_report.status,
        mutation_score=mutation_report.mutation_score,
        mutants_killed=mutation_report.killed,
        mutants_survived=mutation_report.survived,
        mutants_not_covered=mutation_report.not_covered,
        surviving_mutant_descriptions=[
            f"{m.spec.file}:{m.spec.line} {m.spec.description}" for m in mutation_report.surviving_mutants
        ],
        mutation_skip_reason=mutation_report.skip_reason,
        requirement_coverage=acceptance.requirement_coverage(criteria),
        criteria_total=len(criteria),
        criteria_verified=sum(1 for c in criteria if c.verified),
        unverified_criteria=[c.text for c in criteria if not c.verified],
        property_status=property_report.status,
        properties_generated=property_report.generated,
        properties_passed=property_report.passed,
        properties_failed=property_report.failed,
        property_skip_reason=property_report.skip_reason,
        falsifying_examples=property_report.falsifying_examples,
        quality_findings=quality_findings,
        assertion_density=round(sum(densities) / len(densities), 2) if densities else None,
        risk_tier=tier,
    )
    result = gate.evaluate(gate_input)

    assessment = TrustAssessment(
        workflow_id=workflow.id,
        attempt=attempt,
        trust_level=result.trust_level,
        decision=result.decision,
        policy_name=result.policy_name,
        risk_tier=result.risk_tier,
        metrics_json=json.dumps(result.metrics_dict()),
        reasons_json=json.dumps(result.reasons),
        unverified_json=json.dumps(result.unverified),
    )
    session.add(assessment)
    session.commit()
    session.refresh(assessment)

    # Property tests are evidence, not a deliverable: remove them so they
    # are never part of the committed change.
    generated_property = workspace / properties.PROPERTY_TEST_FILE
    if property_files and generated_property.is_file():
        generated_property.unlink()
    testrun.cleanup_artifacts(workspace)
    return assessment


def _clear_previous_attempt(session: Session, workflow_id: str, attempt: int) -> None:
    """Remove evidence from a previous run of this same attempt.

    A re-validation of the same attempt replaces its results rather than
    accumulating duplicates (the existing ValidationResult handling does
    the same thing).
    """
    for model, extra in (
        (TestCaseRecord, TestCaseRecord.phase == TestPhase.POST_CHANGE.value),
        (TestQualityFinding, None),
        (AcceptanceCriterion, None),
        (ChangedLineCoverage, None),
        (TestRegression, None),
    ):
        statement = select(model).where(model.workflow_id == workflow_id)
        if extra is not None:
            statement = statement.where(extra)
        if hasattr(model, "attempt"):
            statement = statement.where(model.attempt == attempt)
        for row in session.exec(statement).all():
            session.delete(row)
    session.commit()


def _skipped_mutation(session: Session, workflow: Workflow, reason: str) -> mutation.MutationReport:
    """Record a mutation run that was deliberately not attempted.

    The row is still written so the evidence trail shows the decision and
    its reason, rather than the absence of a mutation run looking like an
    oversight.
    """
    report = mutation.MutationReport(status=ExecutionStatus.SKIPPED.value, skip_reason=reason)
    session.add(
        MutationRun(
            workflow_id=workflow.id,
            status=report.status,
            engine=report.engine,
            skip_reason=reason,
            mutation_score=None,
        )
    )
    session.commit()
    return report


def _run_mutation(
    session: Session,
    workflow: Workflow,
    workspace: Path,
    changed_lines: dict[str, list[int]],
    coverage_report: coverage_map.CoverageReport,
) -> mutation.MutationReport:
    """Run mutation testing in its own workspace and persist the mutants."""
    if not settings.mutation_testing_enabled:
        report = mutation.MutationReport(
            status=ExecutionStatus.SKIPPED.value,
            skip_reason="Mutation testing is disabled (MUTATION_TESTING_ENABLED=false).",
        )
    else:
        covered = {
            f.file: set(f.covered_lines) for f in coverage_report.files
        } if coverage_report.available else None
        report = mutation.run(
            workspace,
            changed_lines,
            mutation_workspace=Path(settings.workspaces_dir) / f"{workflow.id}-mutation",
            test_command=workflow.test_command,
            covered_lines=covered,
            max_mutants=settings.mutation_max_mutants,
            total_budget_seconds=settings.mutation_budget_seconds,
            per_mutant_timeout=settings.mutation_per_mutant_timeout_seconds,
        )

    run_row = MutationRun(
        workflow_id=workflow.id,
        status=report.status,
        engine=report.engine,
        target_files_json=json.dumps(report.target_files),
        test_command=report.test_command,
        generated=len(report.results),
        killed=report.killed,
        survived=report.survived,
        timed_out=report.timed_out,
        not_viable=report.not_viable,
        not_covered=report.not_covered,
        duration_ms=report.duration_ms,
        mutation_score=report.mutation_score,
        skip_reason=report.skip_reason,
        workspace_path=report.workspace_path,
    )
    session.add(run_row)
    session.commit()
    session.refresh(run_row)

    for result in report.results:
        session.add(
            Mutant(
                workflow_id=workflow.id,
                run_id=run_row.id,
                mutant_id=result.spec.mutant_id,
                file=result.spec.file,
                line=result.spec.line,
                operator=result.spec.operator.replace("|uncovered", ""),
                description=result.spec.description,
                original_source=result.spec.original_source,
                mutated_source="",  # the full mutated file is large; the operator + line reproduce it
                status=result.status,
                killed_by_json=json.dumps(result.killed_by),
                duration_ms=result.duration_ms,
            )
        )
    session.commit()
    return report


def latest_assessment(session: Session, workflow_id: str) -> TrustAssessment | None:
    return session.exec(
        select(TrustAssessment)
        .where(TrustAssessment.workflow_id == workflow_id)
        .order_by(TrustAssessment.created_at.desc())
    ).first()
