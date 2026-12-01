"""Six controlled scenarios validating Test Trust + delivery governance
(Part 4/6), requested as an explicit verification pass over the existing
policies rather than a change to them.

Each scenario feeds REAL evidence shapes into the REAL, unmodified policy
code (`verification.gate`, `guardrails.engine`, `readiness.engine`) and
asserts the decision those modules were already designed to produce. No
threshold, policy table or enforcement rule is touched by this file, and
no evidence is fabricated to force an outcome — each input is a plausible
real measurement for the scenario it names.

1. Sufficient evidence                -> gate PASS
2. A regression                       -> gate BLOCK
3. Insufficient test evidence         -> gate BLOCK (measured, below threshold)
4. A guardrail violation              -> guardrail BLOCK, enforce() raises,
                                          readiness NOT_READY
5. Unavailable metrics                -> gate BLOCK at critical tier /
                                          WARN at standard tier (never a
                                          silent pass or fail)
6. A change requiring human review    -> guardrail REQUIRE_APPROVAL
                                          (persisted, does not raise),
                                          readiness READY_WITH_WARNINGS
"""
from __future__ import annotations

import pytest
from sqlmodel import select

from app.models.enums import ExecutionStatus, GateDecision, GuardrailAction, GuardrailStatus, TestProvenance, TrustLevel
from app.models.models import GuardrailCheck
from app.services.guardrails import engine as guardrails
from app.services.readiness import engine as readiness
from app.services.verification import gate


# ===========================================================================
# 1. Sufficient evidence -> PASS
# ===========================================================================
def test_scenario_1_sufficient_evidence_passes():
    result = gate.evaluate(
        gate.GateInput(
            test_cases=[
                ("tests/test_existing.py::test_a", "PASSED", TestProvenance.EXISTING_REPOSITORY.value),
                ("tests/test_gen.py::test_b", "PASSED", TestProvenance.LLM_GENERATED.value),
            ],
            post_change_status=ExecutionStatus.PASSED.value,
            regression_comparable=True,
            regressions=0,
            coverage_available=True,
            changed_line_coverage=0.9,
            changed_lines=10,
            covered_changed_lines=9,
            requirement_coverage=0.8,
            criteria_total=5,
            criteria_verified=4,
            risk_tier="standard",
        )
    )
    assert result.decision == GateDecision.PASS.value
    assert not any(r.decision == GateDecision.BLOCK.value for r in result.rules)


# ===========================================================================
# 2. A regression -> BLOCK, regardless of everything else being green
# ===========================================================================
def test_scenario_2_a_regression_blocks():
    result = gate.evaluate(
        gate.GateInput(
            test_cases=[("tests/test_existing.py::test_a", "FAILED", TestProvenance.EXISTING_REPOSITORY.value)],
            post_change_status=ExecutionStatus.FAILED.value,
            regression_comparable=True,
            regressions=1,
            coverage_available=True,
            changed_line_coverage=0.95,
            changed_lines=10,
            covered_changed_lines=9,
            requirement_coverage=1.0,
            criteria_total=3,
            criteria_verified=3,
            risk_tier="standard",
        )
    )
    assert result.decision == GateDecision.BLOCK.value
    assert result.trust_level == TrustLevel.UNVERIFIED.value
    assert any("regression" in r.lower() for r in result.reasons)


# ===========================================================================
# 3. Insufficient test evidence -> BLOCK (measured, but below the policy's
#    threshold -- distinct from scenario 5, where the metric cannot be
#    measured at all)
# ===========================================================================
def test_scenario_3_insufficient_coverage_blocks_at_standard_tier():
    result = gate.evaluate(
        gate.GateInput(
            test_cases=[("tests/test_gen.py::test_a", "PASSED", TestProvenance.LLM_GENERATED.value)],
            post_change_status=ExecutionStatus.PASSED.value,
            regression_comparable=True,
            regressions=0,
            coverage_available=True,
            changed_line_coverage=0.3,  # below the standard policy's 0.60 minimum
            changed_lines=20,
            covered_changed_lines=6,
            requirement_coverage=0.9,
            criteria_total=10,
            criteria_verified=9,
            risk_tier="standard",
        )
    )
    assert result.decision == GateDecision.BLOCK.value
    assert any("Changed-line coverage" in r.rule and r.decision == GateDecision.BLOCK.value for r in result.rules)
    assert any("30%" in r.reason for r in result.rules if r.decision == GateDecision.BLOCK.value)


# ===========================================================================
# 4. A guardrail violation -> the guardrail engine itself BLOCKs, enforce()
#    raises rather than silently continuing, and the readiness composite
#    marks the change NOT_READY because of it.
# ===========================================================================
def test_scenario_4_a_guardrail_violation_blocks_and_propagates(db_session):
    # A realistic AWS-access-key-shaped literal (fabricated characters,
    # real pattern) is exactly what SEC-01 (Secret Detection) exists to
    # catch landing in a diff before it reaches Git, logs or the LLM.
    result = guardrails.check_secret_detection(
        "pre_commit_diff_scan",
        {"app/config.py": 'AWS_ACCESS_KEY = "AKIAFAKEFAKEFAKEFAKE"'},
    )
    assert result.status == GuardrailStatus.BLOCKED.value
    assert result.action == GuardrailAction.BLOCK.value
    assert result.evidence  # the matched-pattern evidence is never empty on a block

    raised = False
    try:
        guardrails.enforce(db_session, "wf-scenario-4", result)
    except guardrails.GuardrailBlockedError as exc:
        raised = True
        assert exc.guardrail_id == "SEC-01"
    assert raised, "enforce() must raise on a BLOCK action, never continue silently"

    rows = db_session.exec(select(GuardrailCheck).where(GuardrailCheck.workflow_id == "wf-scenario-4")).all()
    assert len(rows) == 1 and rows[0].status == GuardrailStatus.BLOCKED.value

    assessment = readiness.assess(
        readiness.ReadinessInput(
            validation_passed=True,
            blocked_guardrails=[result.name],
            warning_guardrails=[],
            open_critical_risks=0,
            open_high_risks=0,
            chaos_pass_rate=None,
            rollback_status="NOT_APPLICABLE",
            ci_passed=True,
        )
    )
    assert assessment.decision == "NOT_READY"
    assert any("Secret Detection" in r for r in assessment.reasons)


# ===========================================================================
# 5. Unavailable metrics -> never silently treated as a pass OR a fail;
#    the SAME missing evidence is a hard BLOCK at the critical tier
#    (block_on_unmeasured=True) and only a WARN at the standard tier.
# ===========================================================================
def test_scenario_5_unavailable_metrics_are_never_defaulted():
    shared_kwargs = dict(
        test_cases=[("tests/test_a.py::test_a", "PASSED", TestProvenance.EXISTING_REPOSITORY.value)],
        post_change_status=ExecutionStatus.PASSED.value,
        regression_comparable=True,
        regressions=0,
        coverage_available=False,  # coverage.py could not be run for this attempt
        coverage_unavailable_reason="coverage.py raised during the sandboxed run.",
    )

    critical = gate.evaluate(gate.GateInput(**shared_kwargs, risk_tier="critical"))
    assert critical.decision == GateDecision.BLOCK.value
    assert any("could not be measured" in r.reason for r in critical.rules)

    standard = gate.evaluate(gate.GateInput(**shared_kwargs, risk_tier="standard"))
    assert standard.decision == GateDecision.WARN.value
    assert any("could not be measured" in r.reason for r in standard.rules)

    # Neither metric object reports a numeric value for the unmeasured
    # metric -- "unavailable" never degrades into 0% or 100%.
    coverage_metric = next(m for m in critical.metrics if m.key == "changed_line_coverage")
    assert coverage_metric.available is False
    assert coverage_metric.value is None


# ===========================================================================
# 6. A change requiring human review -> a distinct REQUIRE_APPROVAL
#    outcome: persisted like a BLOCK, but `enforce()` does not raise (the
#    decision is handed to a human, not auto-resolved), and the readiness
#    composite reflects it as a warning that still needs sign-off rather
#    than a silent pass or an unconditional block.
# ===========================================================================
def test_scenario_6_a_high_risk_change_with_no_rollback_requires_human_review(db_session):
    result = guardrails.check_rollback_requirement(
        "pre_deployment_approval",
        highest_risk_severity="HIGH",
        plan_text="Increase the per-request timeout from 5s to 30s on the payments endpoint.",
    )
    assert result.status == GuardrailStatus.WARNING.value
    assert result.action == GuardrailAction.REQUIRE_APPROVAL.value

    raised = False
    try:
        guardrails.enforce(db_session, "wf-scenario-6", result)
    except guardrails.GuardrailBlockedError:
        raised = True
    assert not raised, "REQUIRE_APPROVAL must be recorded, but must not itself raise/auto-block"

    rows = db_session.exec(select(GuardrailCheck).where(GuardrailCheck.workflow_id == "wf-scenario-6")).all()
    assert len(rows) == 1 and rows[0].status == GuardrailStatus.WARNING.value

    assessment = readiness.assess(
        readiness.ReadinessInput(
            validation_passed=True,
            blocked_guardrails=[],
            warning_guardrails=[result.name],
            open_critical_risks=0,
            open_high_risks=1,
            chaos_pass_rate=None,
            rollback_status="WARNING",
            ci_passed=True,
        )
    )
    assert assessment.decision == "READY_WITH_WARNINGS"
    assert any("rollback" in r.lower() for r in assessment.reasons) or any(
        result.name in r for r in assessment.reasons
    )
