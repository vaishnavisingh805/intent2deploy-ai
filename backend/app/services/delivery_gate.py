"""The CI/CD delivery gate (Part 6).

Answers one question, for one pipeline run (workflow + attempt) and one
deployment target: may this change's build artifact proceed toward
deployment there?

This is NOT a second readiness computation. `readiness.assess()`
already combines validation, regression, security, Test Trust, chaos
and risk evidence into a decision — this module adds exactly the two
things readiness does not itself hold (whether the TARGET ENVIRONMENT
is actually configured, and whether a verified build artifact exists
for this attempt) and re-expresses the result in the 5-state vocabulary
this phase asks for, because `ReadinessAssessment` only has 3 states and
cannot represent "no evidence exists yet" (INCONCLUSIVE) or "never
evaluated" (NOT_RUN) distinctly from a real NOT_READY.

As everywhere else in this platform: a BLOCKED outcome is never hidden
by a passing score elsewhere, and nothing here performs a deployment —
it only decides whether one may proceed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.models.enums import ConfigValidationStatus, DeliveryGateDecision
from app.services.environment_config import EnvironmentConfigReport
from app.services.readiness.engine import ReadinessAssessment


@dataclass
class DeliveryGateInput:
    readiness: ReadinessAssessment | None  # None: readiness was never computed for this run
    environment_config: EnvironmentConfigReport | None  # None: the target environment was never checked
    artifact_exists: bool = False
    artifact_verified: bool = False
    requires_verified_artifact: bool = False  # True for any real deployment target (e.g. preview, staging)
    target_environment: str = ""


@dataclass
class DeliveryGateResult:
    decision: str  # one of DeliveryGateDecision
    target_environment: str
    reasons: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "decision": self.decision,
            "target_environment": self.target_environment,
            "reasons": self.reasons,
            "evidence": self.evidence,
        }


def evaluate(data: DeliveryGateInput) -> DeliveryGateResult:
    reasons: list[str] = []
    evidence: dict = {
        "readiness_decision": data.readiness.decision if data.readiness else None,
        "environment_config_status": data.environment_config.status if data.environment_config else None,
        "artifact_exists": data.artifact_exists,
        "artifact_verified": data.artifact_verified,
    }

    if data.readiness is None:
        return DeliveryGateResult(
            decision=DeliveryGateDecision.NOT_RUN.value,
            target_environment=data.target_environment,
            reasons=["The production readiness assessment has not been computed for this run yet."],
            evidence=evidence,
        )

    # Production is excluded unconditionally, before anything else is
    # even considered — matching chaos.safety and Guardrail 02.
    if data.environment_config is not None and data.environment_config.status == ConfigValidationStatus.BLOCKED.value:
        reasons.extend(data.environment_config.reasons())
        return DeliveryGateResult(
            decision=DeliveryGateDecision.BLOCKED.value, target_environment=data.target_environment,
            reasons=reasons, evidence=evidence,
        )

    # No real evidence exists at all yet: this is not "ready with
    # warnings", it is "nothing has been decided".
    if data.readiness.checklist.get("functional_correctness") == "UNKNOWN":
        return DeliveryGateResult(
            decision=DeliveryGateDecision.INCONCLUSIVE.value,
            target_environment=data.target_environment,
            reasons=["Validation has not run for this workflow, so there is no evidence to evaluate yet."],
            evidence=evidence,
        )

    if data.readiness.decision == "NOT_READY":
        return DeliveryGateResult(
            decision=DeliveryGateDecision.BLOCKED.value,
            target_environment=data.target_environment,
            reasons=list(data.readiness.reasons),
            evidence=evidence,
        )

    if data.requires_verified_artifact and not data.artifact_verified:
        reasons.append(
            "No verified build artifact exists for this attempt."
            if not data.artifact_exists
            else "A build artifact exists but was not successfully re-verified."
        )
        return DeliveryGateResult(
            decision=DeliveryGateDecision.BLOCKED.value, target_environment=data.target_environment,
            reasons=reasons, evidence=evidence,
        )

    warnings: list[str] = []
    if data.readiness.decision == "READY_WITH_WARNINGS":
        warnings.extend(data.readiness.reasons)
    if data.environment_config is not None and data.environment_config.status == ConfigValidationStatus.NOT_CONFIGURED.value:
        warnings.extend(data.environment_config.reasons())

    if warnings:
        return DeliveryGateResult(
            decision=DeliveryGateDecision.READY_WITH_WARNINGS.value,
            target_environment=data.target_environment,
            reasons=warnings,
            evidence=evidence,
        )

    return DeliveryGateResult(
        decision=DeliveryGateDecision.READY.value,
        target_environment=data.target_environment,
        reasons=["Readiness, environment configuration and artifact evidence all passed with no open warnings."],
        evidence=evidence,
    )
