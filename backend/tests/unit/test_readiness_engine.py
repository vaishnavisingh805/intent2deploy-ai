from __future__ import annotations

from app.services.readiness.engine import ReadinessInput, assess


def _base(**overrides) -> ReadinessInput:
    defaults = dict(
        validation_passed=True,
        blocked_guardrails=[],
        warning_guardrails=[],
        open_critical_risks=0,
        open_high_risks=0,
        chaos_pass_rate=1.0,
        rollback_status="NOT_APPLICABLE",
        ci_passed=True,
    )
    defaults.update(overrides)
    return ReadinessInput(**defaults)


def test_all_clean_is_ready():
    result = assess(_base())
    assert result.decision == "READY"
    assert result.reasons


def test_validation_failure_is_not_ready():
    result = assess(_base(validation_passed=False))
    assert result.decision == "NOT_READY"
    assert any("Validation" in r for r in result.reasons)


def test_blocked_guardrail_is_not_ready():
    result = assess(_base(blocked_guardrails=["Secret Protection"]))
    assert result.decision == "NOT_READY"


def test_open_critical_risk_is_not_ready():
    result = assess(_base(open_critical_risks=1))
    assert result.decision == "NOT_READY"


def test_ci_failure_is_not_ready():
    result = assess(_base(ci_passed=False))
    assert result.decision == "NOT_READY"


def test_warning_guardrail_is_ready_with_warnings():
    result = assess(_base(warning_guardrails=["Rollback Gate"]))
    assert result.decision == "READY_WITH_WARNINGS"


def test_open_high_risk_is_ready_with_warnings():
    result = assess(_base(open_high_risks=2))
    assert result.decision == "READY_WITH_WARNINGS"


def test_partial_chaos_pass_rate_is_ready_with_warnings():
    result = assess(_base(chaos_pass_rate=0.5))
    assert result.decision == "READY_WITH_WARNINGS"


def test_decision_always_has_reasons_and_checklist():
    for overrides in ({}, {"validation_passed": False}, {"warning_guardrails": ["x"]}):
        result = assess(_base(**overrides))
        assert result.reasons
        assert result.checklist


# ===========================================================================
# Real chaos experiments (Part 5/6, ChaosRun) — a signal distinct from the
# static pattern-scan `chaos_pass_rate` above.
# ===========================================================================
def test_violated_chaos_hypothesis_is_not_ready_even_with_everything_else_clean():
    """A REAL executed experiment that violated its hypothesis is a
    confirmed resilience defect, and must hard-block regardless of how
    clean every other signal is — a high score elsewhere must not hide it."""
    result = assess(
        _base(
            chaos_experiments_executed=3,
            chaos_experiments_confirmed=2,
            chaos_experiments_violated=1,
        )
    )
    assert result.decision == "NOT_READY"
    assert any("did not behave as its stated hypothesis predicted" in r for r in result.reasons)


def test_confirmed_chaos_experiments_do_not_block_or_warn():
    result = assess(
        _base(
            chaos_experiments_executed=3,
            chaos_experiments_confirmed=3,
        )
    )
    assert result.decision == "READY"


def test_inconclusive_chaos_experiment_warns_but_does_not_block():
    result = assess(
        _base(
            chaos_experiments_executed=2,
            chaos_experiments_confirmed=1,
            chaos_experiments_inconclusive=1,
        )
    )
    assert result.decision == "READY_WITH_WARNINGS"
    assert any("inconclusive" in r.lower() for r in result.reasons)


def test_no_chaos_experiments_executed_is_not_by_itself_a_warning():
    """Most changes are standard-risk, where real fault injection never
    runs automatically — that is documented, intended behaviour, not
    missing evidence, so it must not manufacture a warning on its own."""
    result = assess(_base(chaos_experiments_executed=0))
    assert result.decision == "READY"


def test_violated_chaos_outranks_a_passing_test_trust_gate():
    """Critical failures in one category must not be hidden by a clean
    result in another."""
    result = assess(
        _base(
            test_trust_decision="PASS",
            test_trust_level="VERIFIED",
            chaos_experiments_executed=1,
            chaos_experiments_violated=1,
        )
    )
    assert result.decision == "NOT_READY"


def test_checklist_distinguishes_static_scan_from_executed_experiments():
    """The checklist must never conflate the grep-based static scan with
    real executed fault injection — they answer different questions."""
    result = assess(
        _base(
            chaos_pass_rate=1.0,  # static scan: clean
            chaos_experiments_executed=1,
            chaos_experiments_violated=1,  # real experiment: violated
        )
    )
    assert result.checklist["resilience"] == "PASSED"
    assert result.checklist["resilience_experiments"] == "VIOLATED"
