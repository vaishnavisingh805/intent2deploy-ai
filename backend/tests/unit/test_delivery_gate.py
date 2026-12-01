"""The CI/CD delivery gate (Part 6).

Every scenario constructs real `ReadinessAssessment`/`EnvironmentConfigReport`
shapes (the same objects `readiness.assess()` and `environment_config.validate()`
actually return) rather than a hand-rolled stand-in, so these tests catch a
drift between the gate and the modules it wraps.
"""
from __future__ import annotations

from app.models.enums import ConfigValidationStatus, DeliveryGateDecision
from app.services import delivery_gate as gate
from app.services.environment_config import CheckResult, EnvironmentConfigReport
from app.services.readiness.engine import ReadinessAssessment


def _readiness(decision: str, reasons: list[str] | None = None, checklist: dict | None = None) -> ReadinessAssessment:
    return ReadinessAssessment(
        decision=decision,
        reasons=reasons or ["placeholder"],
        checklist=checklist or {"functional_correctness": "PASSED"},
    )


def _config(status: str, name: str = "check", detail: str = "detail") -> EnvironmentConfigReport:
    return EnvironmentConfigReport(environment="staging", status=status, checks=[CheckResult(name, status, detail)])


def test_not_run_when_readiness_was_never_computed():
    result = gate.evaluate(gate.DeliveryGateInput(readiness=None, environment_config=None))
    assert result.decision == DeliveryGateDecision.NOT_RUN.value


def test_inconclusive_when_validation_never_ran():
    """No evidence exists yet — a different claim from 'ready with
    warnings', which implies real evidence was actually gathered."""
    readiness = _readiness("READY_WITH_WARNINGS", checklist={"functional_correctness": "UNKNOWN"})
    result = gate.evaluate(gate.DeliveryGateInput(readiness=readiness, environment_config=None))
    assert result.decision == DeliveryGateDecision.INCONCLUSIVE.value


def test_blocked_when_readiness_is_not_ready():
    readiness = _readiness("NOT_READY", reasons=["Blocking guardrail(s) triggered: Test Trust Gate."])
    result = gate.evaluate(gate.DeliveryGateInput(readiness=readiness, environment_config=None))
    assert result.decision == DeliveryGateDecision.BLOCKED.value
    assert "Test Trust Gate" in result.reasons[0]


def test_production_target_is_blocked_even_when_readiness_is_clean():
    """Critical failures (here: an unconditionally-blocked target) must
    never be hidden by a clean score elsewhere."""
    readiness = _readiness("READY")
    config = _config(ConfigValidationStatus.BLOCKED.value, "production_target", "never a validated target")
    result = gate.evaluate(gate.DeliveryGateInput(readiness=readiness, environment_config=config))
    assert result.decision == DeliveryGateDecision.BLOCKED.value


def test_blocked_when_a_verified_artifact_is_required_but_missing():
    readiness = _readiness("READY")
    result = gate.evaluate(
        gate.DeliveryGateInput(
            readiness=readiness, environment_config=None, requires_verified_artifact=True, artifact_exists=False
        )
    )
    assert result.decision == DeliveryGateDecision.BLOCKED.value
    assert any("no verified build artifact" in r.lower() for r in result.reasons)


def test_blocked_when_artifact_exists_but_was_never_verified():
    readiness = _readiness("READY")
    result = gate.evaluate(
        gate.DeliveryGateInput(
            readiness=readiness, environment_config=None,
            requires_verified_artifact=True, artifact_exists=True, artifact_verified=False,
        )
    )
    assert result.decision == DeliveryGateDecision.BLOCKED.value


def test_ready_with_warnings_when_environment_is_not_fully_configured():
    readiness = _readiness("READY")
    config = _config(ConfigValidationStatus.NOT_CONFIGURED.value, "github", "token not set")
    result = gate.evaluate(gate.DeliveryGateInput(readiness=readiness, environment_config=config))
    assert result.decision == DeliveryGateDecision.READY_WITH_WARNINGS.value
    assert any("github" in r.lower() for r in result.reasons)


def test_ready_with_warnings_propagates_readiness_warnings():
    readiness = _readiness("READY_WITH_WARNINGS", reasons=["1 open HIGH risk(s) remain."])
    result = gate.evaluate(gate.DeliveryGateInput(readiness=readiness, environment_config=None))
    assert result.decision == DeliveryGateDecision.READY_WITH_WARNINGS.value
    assert "HIGH risk" in result.reasons[0]


def test_ready_when_everything_is_clean_including_a_verified_artifact():
    readiness = _readiness("READY")
    config = _config(ConfigValidationStatus.READY.value)
    result = gate.evaluate(
        gate.DeliveryGateInput(
            readiness=readiness, environment_config=config,
            requires_verified_artifact=True, artifact_exists=True, artifact_verified=True,
        )
    )
    assert result.decision == DeliveryGateDecision.READY.value


def test_a_not_ready_decision_outranks_a_blocked_environment_in_reporting_but_both_block():
    """Whichever hits first, the result must never be anything but
    BLOCKED — never averaged, never softened."""
    readiness = _readiness("NOT_READY", reasons=["Open CRITICAL risk."])
    config = _config(ConfigValidationStatus.NOT_CONFIGURED.value, "github", "token not set")
    result = gate.evaluate(gate.DeliveryGateInput(readiness=readiness, environment_config=config))
    assert result.decision == DeliveryGateDecision.BLOCKED.value


def test_to_dict_is_json_serializable():
    import json

    readiness = _readiness("READY")
    result = gate.evaluate(gate.DeliveryGateInput(readiness=readiness, environment_config=None, target_environment="staging"))
    json.dumps(result.to_dict())  # must not raise
    assert result.to_dict()["target_environment"] == "staging"
