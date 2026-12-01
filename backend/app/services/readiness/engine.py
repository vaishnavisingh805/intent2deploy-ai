"""Production readiness gate (Guardrail 18 / Part K decision).

A workflow is never marked READY merely because its tests passed. This
composite evaluates functional correctness, regression safety, guardrail
outcomes, open risk severity, resilience/chaos results, and rollback
posture, and always returns an explicit list of reasons alongside the
decision — never a bare label.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ReadinessInput:
    validation_passed: bool | None
    blocked_guardrails: list[str]  # guardrail names currently BLOCKED
    warning_guardrails: list[str]  # guardrail names currently WARNING
    open_critical_risks: int
    open_high_risks: int
    chaos_pass_rate: float | None
    rollback_status: str  # PASSED | WARNING | BLOCKED | NOT_APPLICABLE
    ci_passed: bool | None
    cost_status: str = "NOT_APPLICABLE"  # PASSED | WARNING | NOT_APPLICABLE
    preexisting_chaos_failures: int = 0  # failures in code the change does not touch
    # PASSED (image built) | SKIPPED (Dockerfile present, no local Docker) | FAILED (build failed)
    # | MISSING (no Dockerfile) | NOT_APPLICABLE (no workspace yet)
    container_status: str = "NOT_APPLICABLE"
    # Live production verification (prod_* validation stages): PASSED | FAILED
    # | SKIPPED (could not be run here) | NOT_APPLICABLE (not run)
    production_status: str = "NOT_APPLICABLE"
    # Test Trust gate (Part 4): PASS | WARN | BLOCK | NOT_APPLICABLE, plus the
    # trust level behind it. A BLOCK already arrives via `blocked_guardrails`
    # (CICD-09); these fields make the release decision state the evidence
    # position explicitly rather than leaving it to a guardrail name.
    test_trust_decision: str = "NOT_APPLICABLE"
    test_trust_level: str = ""
    # Executed chaos experiments (Part 5/6, ChaosRun) — distinct from
    # `chaos_pass_rate` above, which reflects only the earlier static
    # pattern-scan (ChaosExperiment). A real experiment that is EXECUTED
    # and whose outcome is VIOLATED is direct evidence the system did not
    # behave as its stated hypothesis predicted under a real fault, which
    # is treated the same way an unverified test-trust gate is: a hard
    # block, not something a high score elsewhere can outweigh.
    chaos_experiments_executed: int = 0
    chaos_experiments_confirmed: int = 0
    chaos_experiments_violated: int = 0
    chaos_experiments_inconclusive: int = 0


@dataclass
class ReadinessAssessment:
    decision: str  # READY | READY_WITH_WARNINGS | NOT_READY
    reasons: list[str]
    checklist: dict[str, str]


def assess(inp: ReadinessInput) -> ReadinessAssessment:
    reasons: list[str] = []
    checklist: dict[str, str] = {}

    checklist["functional_correctness"] = "PASSED" if inp.validation_passed else ("FAILED" if inp.validation_passed is False else "UNKNOWN")
    checklist["ci"] = "PASSED" if inp.ci_passed else ("FAILED" if inp.ci_passed is False else "UNKNOWN")
    checklist["regression_safety"] = "BLOCKED" if "Regression Gate" in inp.blocked_guardrails else "PASSED"
    checklist["security"] = "BLOCKED" if "Secret Detection" in inp.blocked_guardrails else "PASSED"
    # Static pattern-scan result (ChaosExperiment) — a code-text heuristic,
    # not an executed fault. Kept separate from `resilience_experiments`
    # below, which reflects experiments that actually ran.
    checklist["resilience"] = (
        "UNKNOWN" if inp.chaos_pass_rate is None else ("PASSED" if inp.chaos_pass_rate >= 0.99 else "WARNING" if inp.chaos_pass_rate >= 0.5 else "FAILED")
    )
    checklist["resilience_experiments"] = (
        "NOT_RUN"
        if inp.chaos_experiments_executed == 0
        else "VIOLATED"
        if inp.chaos_experiments_violated
        else "INCONCLUSIVE"
        if inp.chaos_experiments_inconclusive and not inp.chaos_experiments_confirmed
        else "CONFIRMED"
    )
    checklist["rollback"] = inp.rollback_status
    checklist["open_risk"] = "CRITICAL" if inp.open_critical_risks else ("HIGH" if inp.open_high_risks else "NONE")
    checklist["cost"] = inp.cost_status
    checklist["container"] = inp.container_status
    checklist["production_tests"] = inp.production_status
    checklist["test_trust"] = (
        inp.test_trust_decision
        if inp.test_trust_decision == "NOT_APPLICABLE"
        else f"{inp.test_trust_decision} ({inp.test_trust_level})"
    )

    hard_block = False
    if inp.validation_passed is False:
        reasons.append("Validation did not pass: functional correctness is not established.")
        hard_block = True
    if inp.blocked_guardrails:
        reasons.append(f"Blocking guardrail(s) triggered: {', '.join(inp.blocked_guardrails)}.")
        hard_block = True
    if inp.open_critical_risks:
        reasons.append(f"{inp.open_critical_risks} open CRITICAL risk(s) remain unmitigated.")
        hard_block = True
    if inp.ci_passed is False:
        reasons.append("Required CI checks did not pass.")
        hard_block = True
    if inp.container_status == "MISSING":
        reasons.append("The project is not containerized: there is no Dockerfile.")
        hard_block = True
    if inp.container_status == "FAILED":
        reasons.append("The Docker image failed to build.")
        hard_block = True
    if inp.production_status == "FAILED":
        reasons.append("Production verification failed: the running service did not pass its live checks.")
        hard_block = True
    if inp.test_trust_decision == "BLOCK":
        reasons.append(
            f"The test-trust gate blocked this change (evidence is {inp.test_trust_level}): the tests have not "
            "been shown to be capable of detecting a defect in it, so a passing suite is not sufficient here."
        )
        hard_block = True
    if inp.chaos_experiments_violated:
        reasons.append(
            f"{inp.chaos_experiments_violated} executed chaos experiment(s) found the system did not behave as "
            "its stated hypothesis predicted under a real injected fault — see the Chaos Experiments panel for "
            "which fault and what was observed."
        )
        hard_block = True

    if hard_block:
        return ReadinessAssessment(decision="NOT_READY", reasons=reasons, checklist=checklist)

    warnings: list[str] = []
    if inp.warning_guardrails:
        warnings.append(f"Guardrail warning(s) outstanding: {', '.join(inp.warning_guardrails)}.")
    if inp.open_high_risks:
        warnings.append(f"{inp.open_high_risks} open HIGH risk(s) remain — mitigated or accepted before release recommended.")
    if inp.chaos_pass_rate is not None and inp.chaos_pass_rate < 0.99:
        warnings.append(f"Resilience/chaos pass rate is {inp.chaos_pass_rate * 100:.0f}%, below 100%.")
    if inp.chaos_pass_rate is None:
        warnings.append("No resilience/chaos experiments were applicable or run for this change.")
    if inp.preexisting_chaos_failures:
        warnings.append(
            f"{inp.preexisting_chaos_failures} pre-existing resilience issue(s) in code this change does not touch."
        )
    if inp.chaos_experiments_inconclusive:
        warnings.append(
            f"{inp.chaos_experiments_inconclusive} executed chaos experiment(s) were inconclusive — the fault "
            "was injected but the measured traffic never reached the affected code, so resilience under that "
            "fault is still unverified."
        )
    # chaos_experiments_executed == 0 is deliberately NOT a warning on its
    # own: most changes are standard-risk, where real fault injection is
    # not run automatically (see run_resilience_evaluation), and that is
    # the intended, documented behaviour — not missing evidence.
    if inp.rollback_status in ("WARNING",):
        warnings.append("A HIGH-risk change has no documented rollback strategy.")
    if inp.cost_status == "WARNING":
        warnings.append("Estimated LLM/workflow cost is approaching or over the configured budget.")
    if inp.validation_passed is None:
        warnings.append("Validation has not been run yet.")
    if inp.container_status == "SKIPPED":
        warnings.append("The Docker image was not built locally (Docker isn't running here); CI builds and checks it on GitHub.")
    if inp.production_status == "SKIPPED":
        warnings.append("The running service was not tested here (production verification was skipped).")
    if inp.ci_passed is None:
        warnings.append("CI has not been run or is not configured for this workflow.")
    if inp.test_trust_decision == "WARN":
        warnings.append(
            f"The test-trust gate raised warnings (evidence is {inp.test_trust_level}); see the Test Trust panel "
            "for which evidence is missing."
        )
    # NOT_APPLICABLE is deliberately neutral rather than a warning: it
    # means test-trust verification was not run at all (for example it is
    # switched off, or the change is a greenfield project with no
    # pre-existing suite to compare against). The checklist still shows
    # it as NOT_APPLICABLE, so the absence is visible without making a
    # fully clean assessment impossible to reach.

    if warnings:
        return ReadinessAssessment(decision="READY_WITH_WARNINGS", reasons=warnings, checklist=checklist)

    return ReadinessAssessment(decision="READY", reasons=["All functional, regression, security, resilience, CI, and risk checks passed with no open warnings."], checklist=checklist)
