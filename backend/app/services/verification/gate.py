"""The test trust gate (Part 4).

This is where the independent evidence is combined into a decision. Two
rules shape the whole design:

1. **No single opaque score.** Every metric below carries its own
   formula and the evidence it came from, so any number shown in the UI
   can be re-derived by hand. There is no LLM-produced confidence value
   anywhere in this module.

2. **Unmeasured is not the same as zero.** A metric that could not be
   computed is `available=False` with a reason. It never becomes 0% (which
   would read as a real, bad measurement) and never becomes 100% (which
   would read as a pass). A policy rule that depends on an unavailable
   metric reports that it could not be evaluated.

The gate's output is a decision (PASS / WARN / BLOCK), a trust level, the
reasons behind it, and an explicit list of what remains unverified.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.models.enums import (
    ExecutionStatus,
    GateDecision,
    INDEPENDENT_PROVENANCES,
    Severity,
    TestOutcome,
    TestProvenance,
    TrustLevel,
)

# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Policy:
    """Thresholds for one risk tier.

    `None` means "this rule does not apply at this tier", which is
    different from a threshold of 0.
    """

    name: str
    min_changed_line_coverage: float | None = None
    min_mutation_score: float | None = None
    min_requirement_coverage: float | None = None
    # Whether evidence independent of the model that wrote the code is
    # required (an existing repository test, a human test, a property
    # test or a contract test that actually executed and passed).
    require_independent_evidence: bool = False
    # Whether mutation testing must have produced a verdict at all.
    require_mutation_verdict: bool = False
    # Missing coverage/mutation data blocks instead of warning.
    block_on_unmeasured: bool = False


#: Three tiers. A change's tier is decided by the risk engine and the
#: nature of the touched code, not by this module.
POLICIES: dict[str, Policy] = {
    "standard": Policy(
        name="standard",
        min_changed_line_coverage=0.60,
        min_requirement_coverage=0.50,
    ),
    "elevated": Policy(
        name="elevated",
        min_changed_line_coverage=0.75,
        min_mutation_score=0.50,
        min_requirement_coverage=0.60,
        require_mutation_verdict=True,
    ),
    "critical": Policy(
        name="critical",
        min_changed_line_coverage=0.85,
        min_mutation_score=0.70,
        min_requirement_coverage=0.80,
        require_independent_evidence=True,
        require_mutation_verdict=True,
        block_on_unmeasured=True,
    ),
}

DEFAULT_POLICY = "standard"


def policy_for(risk_tier: str) -> Policy:
    return POLICIES.get(risk_tier, POLICIES[DEFAULT_POLICY])


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
@dataclass
class Metric:
    """One measured quantity, with the formula that produced it."""

    key: str
    label: str
    value: float | int | str | bool | None
    formula: str
    source: str
    available: bool = True
    unavailable_reason: str = ""
    # Raw counts behind the value, so the UI can show "3 of 4" rather
    # than only "75%".
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "formula": self.formula,
            "source": self.source,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "detail": self.detail,
        }


def _unavailable(key: str, label: str, formula: str, source: str, reason: str) -> Metric:
    return Metric(
        key=key,
        label=label,
        value=None,
        formula=formula,
        source=source,
        available=False,
        unavailable_reason=reason,
    )


@dataclass
class GateInput:
    """Everything the gate is allowed to look at.

    Assembled by the orchestrator from real persisted evidence; the gate
    itself performs no I/O, which keeps it directly unit-testable.
    """

    # (nodeid, outcome, provenance) for the post-change run
    test_cases: list[tuple[str, str, str]] = field(default_factory=list)
    post_change_status: str = ExecutionStatus.NOT_RUN.value
    baseline_status: str = ExecutionStatus.NOT_RUN.value

    regression_comparable: bool = False
    regressions: int = 0
    pre_existing_failures: int = 0
    regression_unavailable_reason: str = ""

    coverage_available: bool = False
    changed_line_coverage: float | None = None
    changed_branch_coverage: float | None = None
    changed_lines: int = 0
    covered_changed_lines: int = 0
    coverage_unavailable_reason: str = ""

    mutation_status: str = ExecutionStatus.NOT_RUN.value
    mutation_score: float | None = None
    mutants_killed: int = 0
    mutants_survived: int = 0
    mutants_not_covered: int = 0
    surviving_mutant_descriptions: list[str] = field(default_factory=list)
    mutation_skip_reason: str = ""

    requirement_coverage: float | None = None
    criteria_total: int = 0
    criteria_verified: int = 0
    unverified_criteria: list[str] = field(default_factory=list)

    property_status: str = ExecutionStatus.NOT_RUN.value
    properties_generated: int = 0
    properties_passed: int = 0
    properties_failed: int = 0
    property_skip_reason: str = ""
    falsifying_examples: list[str] = field(default_factory=list)

    # (rule_id, severity, advisory) for each quality finding
    quality_findings: list[tuple[str, str, bool]] = field(default_factory=list)
    assertion_density: float | None = None

    risk_tier: str = DEFAULT_POLICY


def _rate(passed: int, total: int) -> float | None:
    return round(passed / total, 4) if total else None


def build_metrics(data: GateInput) -> list[Metric]:
    """Compute every gate metric from the supplied evidence."""
    metrics: list[Metric] = []

    # --- test outcomes by provenance ---------------------------------
    independent = [
        (n, o) for n, o, p in data.test_cases if p in {v.value for v in INDEPENDENT_PROVENANCES}
    ]
    generated = [(n, o) for n, o, p in data.test_cases if p == TestProvenance.LLM_GENERATED.value]

    def rate_metric(key: str, label: str, cases: list[tuple[str, str]], origin: str) -> Metric:
        if not cases:
            return _unavailable(
                key,
                label,
                "passed / executed",
                origin,
                f"No {origin} were executed in this run.",
            )
        passed = sum(1 for _, o in cases if o == TestOutcome.PASSED.value)
        considered = sum(
            1 for _, o in cases if o != TestOutcome.SKIPPED.value
        )
        return Metric(
            key=key,
            label=label,
            value=_rate(passed, considered),
            formula="tests passed / tests executed (skipped tests excluded)",
            source=origin,
            available=bool(considered),
            unavailable_reason="" if considered else "Every test of this origin was skipped.",
            detail=f"{passed} passed of {considered} executed",
        )

    metrics.append(
        rate_metric(
            "independent_test_pass_rate",
            "Independent test pass rate",
            independent,
            "repository/human/property/contract tests",
        )
    )
    metrics.append(
        rate_metric("generated_test_pass_rate", "Generated test pass rate", generated, "LLM-generated tests")
    )

    metrics.append(
        Metric(
            key="independent_evidence_present",
            label="Independent evidence present",
            value=any(o == TestOutcome.PASSED.value for _, o in independent),
            formula="at least one test not written by the implementing model executed and passed",
            source="test provenance records",
            detail=f"{len(independent)} independent test(s), {len(generated)} generated test(s)",
        )
    )

    # --- regressions ---------------------------------------------------
    if data.regression_comparable:
        metrics.append(
            Metric(
                key="regressions",
                label="Regressions introduced",
                value=data.regressions,
                formula="tests that passed on the baseline and fail after the change",
                source="baseline vs post-change per-test comparison",
                detail=f"{data.pre_existing_failures} pre-existing failure(s) excluded",
            )
        )
    else:
        metrics.append(
            _unavailable(
                "regressions",
                "Regressions introduced",
                "tests that passed on the baseline and fail after the change",
                "baseline vs post-change per-test comparison",
                data.regression_unavailable_reason or "No comparable baseline test run is available.",
            )
        )

    # --- coverage ------------------------------------------------------
    if data.coverage_available and data.changed_line_coverage is not None:
        metrics.append(
            Metric(
                key="changed_line_coverage",
                label="Changed-line coverage",
                value=data.changed_line_coverage,
                formula="changed lines executed by a test / changed lines",
                source="coverage.py (branch mode)",
                detail=f"{data.covered_changed_lines} of {data.changed_lines} changed lines executed",
            )
        )
    else:
        metrics.append(
            _unavailable(
                "changed_line_coverage",
                "Changed-line coverage",
                "changed lines executed by a test / changed lines",
                "coverage.py (branch mode)",
                data.coverage_unavailable_reason or "Coverage was not measured for this run.",
            )
        )

    if data.coverage_available and data.changed_branch_coverage is not None:
        metrics.append(
            Metric(
                key="changed_branch_coverage",
                label="Changed-branch coverage",
                value=data.changed_branch_coverage,
                formula="branches taken on changed lines / branches on changed lines",
                source="coverage.py (branch mode)",
            )
        )
    else:
        metrics.append(
            _unavailable(
                "changed_branch_coverage",
                "Changed-branch coverage",
                "branches taken on changed lines / branches on changed lines",
                "coverage.py (branch mode)",
                "No branch on a changed line was measurable."
                if data.coverage_available
                else (data.coverage_unavailable_reason or "Coverage was not measured for this run."),
            )
        )

    # --- mutation ------------------------------------------------------
    if data.mutation_score is not None:
        metrics.append(
            Metric(
                key="mutation_score",
                label="Mutation score",
                value=data.mutation_score,
                formula="mutants killed / (killed + survived); not-covered, non-viable and timed-out mutants excluded",
                source="ast-mutation-v1, executed in an isolated workspace",
                detail=(
                    f"{data.mutants_killed} killed, {data.mutants_survived} survived, "
                    f"{data.mutants_not_covered} on lines no test executes"
                ),
            )
        )
    else:
        metrics.append(
            _unavailable(
                "mutation_score",
                "Mutation score",
                "mutants killed / (killed + survived)",
                "ast-mutation-v1",
                data.mutation_skip_reason
                or f"Mutation testing produced no verdict (status {data.mutation_status}).",
            )
        )

    mutation_measured = data.mutation_score is not None
    metrics.append(
        Metric(
            key="surviving_mutants",
            label="Undetected injected defects",
            # None, not 0, when mutation did not run: "0 undetected defects"
            # would read as the strongest possible result.
            value=data.mutants_survived if mutation_measured else None,
            formula="count of mutants the test suite failed to detect",
            source="ast-mutation-v1",
            available=mutation_measured,
            unavailable_reason="" if mutation_measured else "Mutation testing did not run.",
            detail="; ".join(data.surviving_mutant_descriptions[:5]),
        )
    )

    # --- requirements --------------------------------------------------
    if data.requirement_coverage is not None:
        metrics.append(
            Metric(
                key="requirement_coverage",
                label="Acceptance criteria verified",
                value=data.requirement_coverage,
                formula="criteria with a linked test that passed / total criteria",
                source="criteria derived from the intent and approved plan; links are a documented token-overlap heuristic",
                detail=f"{data.criteria_verified} of {data.criteria_total} criteria",
            )
        )
    else:
        metrics.append(
            _unavailable(
                "requirement_coverage",
                "Acceptance criteria verified",
                "criteria with a linked test that passed / total criteria",
                "criteria derived from the intent and approved plan",
                "No acceptance criteria were derived for this change.",
            )
        )

    # --- property tests ------------------------------------------------
    properties_applicable = data.property_status != ExecutionStatus.NOT_SUPPORTED.value
    metrics.append(
        Metric(
            key="property_tests",
            label="Property-based tests",
            # Every metric follows one rule: available=False means no
            # measurement exists, so the value is None. The status itself
            # stays visible in `detail`.
            value=data.property_status if properties_applicable else None,
            formula="status of generated property tests; inputs produced by Hypothesis, independent of the implementation",
            source="hypothesis",
            available=properties_applicable,
            unavailable_reason=data.property_skip_reason if not properties_applicable else "",
            detail=(
                f"{data.property_status}: {data.properties_generated} generated, "
                f"{data.properties_passed} held, {data.properties_failed} falsified"
                if properties_applicable
                else "no property could be derived from the changed code"
            ),
        )
    )

    # --- test quality --------------------------------------------------
    deterministic = [(r, s) for r, s, advisory in data.quality_findings if not advisory]
    critical = [r for r, s in deterministic if s == Severity.CRITICAL.value]
    high = [r for r, s in deterministic if s == Severity.HIGH.value]
    metrics.append(
        Metric(
            key="critical_quality_findings",
            label="Critical test-quality findings",
            value=len(critical),
            formula="count of CRITICAL findings from deterministic AST analysis (no assertion, trivial assertion, tautology, unparseable)",
            source="verification.quality (static analysis only; advisory LLM findings excluded)",
            detail=", ".join(sorted(set(critical))) or "none",
        )
    )
    metrics.append(
        Metric(
            key="high_quality_findings",
            label="High test-quality findings",
            value=len(high),
            formula="count of HIGH findings from deterministic AST analysis (does not reach the changed code, mocks the target)",
            source="verification.quality",
            detail=", ".join(sorted(set(high))) or "none",
        )
    )

    if data.assertion_density is not None:
        metrics.append(
            Metric(
                key="assertion_density",
                label="Assertion density (generated tests)",
                value=data.assertion_density,
                formula="assertions / test function, counted from the AST",
                source="verification.quality",
            )
        )
    else:
        metrics.append(
            _unavailable(
                "assertion_density",
                "Assertion density (generated tests)",
                "assertions / test function",
                "verification.quality",
                "No generated test file was analysed.",
            )
        )

    return metrics


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------
@dataclass
class RuleResult:
    rule: str
    decision: str  # one of GateDecision
    reason: str
    metric_key: str = ""


def _metric(metrics: list[Metric], key: str) -> Metric | None:
    return next((m for m in metrics if m.key == key), None)


def _threshold_rule(
    metrics: list[Metric],
    key: str,
    minimum: float | None,
    policy: Policy,
    *,
    label: str,
) -> RuleResult | None:
    if minimum is None:
        return None
    metric = _metric(metrics, key)
    if metric is None:
        return None
    if not metric.available or metric.value is None:
        decision = GateDecision.BLOCK.value if policy.block_on_unmeasured else GateDecision.WARN.value
        return RuleResult(
            rule=f"{label} >= {minimum:.0%}",
            decision=decision,
            reason=(
                f"{label} could not be measured, so this rule could not be evaluated "
                f"({metric.unavailable_reason}). The {policy.name} policy treats an unmeasured "
                f"gate metric as {'a blocker' if policy.block_on_unmeasured else 'a warning'}."
            ),
            metric_key=key,
        )
    value = float(metric.value)
    if value >= minimum:
        return RuleResult(
            rule=f"{label} >= {minimum:.0%}",
            decision=GateDecision.PASS.value,
            reason=f"{label} is {value:.0%} ({metric.detail or 'measured'}), meeting the {minimum:.0%} threshold.",
            metric_key=key,
        )
    return RuleResult(
        rule=f"{label} >= {minimum:.0%}",
        decision=GateDecision.BLOCK.value,
        reason=f"{label} is {value:.0%} ({metric.detail or 'measured'}), below the {minimum:.0%} threshold required by the {policy.name} policy.",
        metric_key=key,
    )


def evaluate_rules(metrics: list[Metric], data: GateInput, policy: Policy) -> list[RuleResult]:
    results: list[RuleResult] = []

    # 1. The suite must have actually run.
    if data.post_change_status != ExecutionStatus.PASSED.value and data.post_change_status != ExecutionStatus.FAILED.value:
        results.append(
            RuleResult(
                rule="The test suite produced a verdict",
                decision=GateDecision.BLOCK.value,
                reason=(
                    f"The post-change test run ended as {data.post_change_status}, so it produced no verdict. "
                    "A stage that did not run is never evidence of success."
                ),
            )
        )
    else:
        results.append(
            RuleResult(
                rule="The test suite produced a verdict",
                decision=GateDecision.PASS.value,
                reason=f"The post-change test run completed ({data.post_change_status}).",
            )
        )

    # 2. No regressions.
    regressions = _metric(metrics, "regressions")
    if regressions is not None and regressions.available:
        if data.regressions:
            results.append(
                RuleResult(
                    rule="No regressions in existing tests",
                    decision=GateDecision.BLOCK.value,
                    reason=f"{data.regressions} test(s) passed before this change and fail after it.",
                    metric_key="regressions",
                )
            )
        else:
            results.append(
                RuleResult(
                    rule="No regressions in existing tests",
                    decision=GateDecision.PASS.value,
                    reason=(
                        "No test that passed on the baseline fails now"
                        + (f" ({data.pre_existing_failures} pre-existing failure(s) were already present and are not attributed to this change)." if data.pre_existing_failures else ".")
                    ),
                    metric_key="regressions",
                )
            )
    else:
        results.append(
            RuleResult(
                rule="No regressions in existing tests",
                decision=GateDecision.BLOCK.value if policy.block_on_unmeasured else GateDecision.WARN.value,
                reason=(
                    "Regressions could not be determined: "
                    + (data.regression_unavailable_reason or "no comparable baseline run exists.")
                ),
                metric_key="regressions",
            )
        )

    # 3. No critical test-quality findings — a green suite made of
    #    assertion-free or tautological tests is not evidence.
    critical = _metric(metrics, "critical_quality_findings")
    if critical is not None and int(critical.value or 0) > 0:
        results.append(
            RuleResult(
                rule="No critical test-quality findings",
                decision=GateDecision.BLOCK.value,
                reason=(
                    f"{critical.value} generated test(s) cannot provide evidence ({critical.detail}): "
                    "they assert nothing, assert a constant, are tautological, or do not parse."
                ),
                metric_key="critical_quality_findings",
            )
        )
    else:
        results.append(
            RuleResult(
                rule="No critical test-quality findings",
                decision=GateDecision.PASS.value,
                reason="No generated test asserts nothing, asserts a constant, or is tautological.",
                metric_key="critical_quality_findings",
            )
        )

    # 4. Generated tests must reach the changed code.
    high = _metric(metrics, "high_quality_findings")
    if high is not None and int(high.value or 0) > 0:
        results.append(
            RuleResult(
                rule="Generated tests exercise the changed code",
                decision=GateDecision.WARN.value,
                reason=(
                    f"{high.value} finding(s) indicate generated tests do not reach the changed code or mock it out "
                    f"({high.detail})."
                ),
                metric_key="high_quality_findings",
            )
        )

    # 5. Property tests that found a counterexample are a hard failure:
    #    a falsified invariant is a concrete defect, with inputs.
    if data.properties_failed:
        results.append(
            RuleResult(
                rule="No property-based invariant is falsified",
                decision=GateDecision.BLOCK.value,
                reason=(
                    f"{data.properties_failed} property test(s) found a counterexample"
                    + (f": {data.falsifying_examples[0]}" if data.falsifying_examples else ".")
                ),
                metric_key="property_tests",
            )
        )
    elif data.properties_passed:
        results.append(
            RuleResult(
                rule="No property-based invariant is falsified",
                decision=GateDecision.PASS.value,
                reason=f"{data.properties_passed} property test(s) held over Hypothesis-generated inputs.",
                metric_key="property_tests",
            )
        )

    # 6/7/8. Threshold rules.
    for key, minimum, label in (
        ("changed_line_coverage", policy.min_changed_line_coverage, "Changed-line coverage"),
        ("mutation_score", policy.min_mutation_score, "Mutation score"),
        ("requirement_coverage", policy.min_requirement_coverage, "Acceptance criteria verified"),
    ):
        rule = _threshold_rule(metrics, key, minimum, policy, label=label)
        if rule is not None:
            results.append(rule)

    # 9. Mutation must have produced a verdict at elevated/critical tiers.
    if policy.require_mutation_verdict and data.mutation_score is None:
        results.append(
            RuleResult(
                rule="Mutation testing produced a verdict",
                decision=GateDecision.BLOCK.value if policy.block_on_unmeasured else GateDecision.WARN.value,
                reason=(
                    "Mutation testing produced no verdict, so there is no evidence the tests can detect a defect: "
                    + (data.mutation_skip_reason or f"status {data.mutation_status}.")
                ),
                metric_key="mutation_score",
            )
        )

    # 10. Independence: generated tests passing cannot satisfy a critical gate.
    if policy.require_independent_evidence:
        independent = _metric(metrics, "independent_evidence_present")
        if independent is None or not independent.value:
            results.append(
                RuleResult(
                    rule="Independent evidence exists",
                    decision=GateDecision.BLOCK.value,
                    reason=(
                        "This change is in the critical tier, where passing LLM-generated tests alone cannot satisfy "
                        "the gate: no repository, human-written, property-based or contract test executed and passed "
                        "against the change. The implementation and its tests may share the same mistake."
                    ),
                    metric_key="independent_evidence_present",
                )
            )
        else:
            results.append(
                RuleResult(
                    rule="Independent evidence exists",
                    decision=GateDecision.PASS.value,
                    reason=f"Independent tests executed and passed ({independent.detail}).",
                    metric_key="independent_evidence_present",
                )
            )

    return results


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------
@dataclass
class GateResult:
    decision: str  # one of GateDecision
    trust_level: str  # one of TrustLevel
    policy_name: str
    risk_tier: str
    metrics: list[Metric]
    rules: list[RuleResult]
    reasons: list[str]
    unverified: list[str]

    def metrics_dict(self) -> dict:
        return {m.key: m.to_dict() for m in self.metrics}


def _trust_level(decision: str, metrics: list[Metric], data: GateInput) -> str:
    """Derive the trust level from which evidence actually produced a
    verdict — not from the gate decision alone.

    A change can pass a lenient policy while still resting on thin
    evidence; saying so is the point of this field.
    """
    independent = _metric(metrics, "independent_evidence_present")
    has_independent = bool(independent and independent.value)
    has_coverage = data.coverage_available and data.changed_line_coverage is not None
    has_mutation = data.mutation_score is not None
    has_regression = data.regression_comparable

    if data.post_change_status not in (ExecutionStatus.PASSED.value, ExecutionStatus.FAILED.value):
        return TrustLevel.INSUFFICIENT_EVIDENCE.value
    if decision == GateDecision.BLOCK.value:
        return TrustLevel.UNVERIFIED.value

    strong = sum((has_independent, has_coverage, has_mutation, has_regression))
    if strong == 4 and data.post_change_status == ExecutionStatus.PASSED.value:
        return TrustLevel.VERIFIED.value
    if strong >= 2:
        return TrustLevel.PARTIALLY_VERIFIED.value
    return TrustLevel.INSUFFICIENT_EVIDENCE.value


def _unverified_behaviour(data: GateInput, metrics: list[Metric]) -> list[str]:
    """What the evidence explicitly does NOT cover.

    Stating this is as important as the decision: it is the honest answer
    to "what might still be wrong?".
    """
    items: list[str] = []
    items.extend(f"Acceptance criterion not verified by any passing test: {c}" for c in data.unverified_criteria[:10])
    if data.mutants_survived:
        items.extend(
            f"Undetected injected defect: {d}" for d in data.surviving_mutant_descriptions[:5]
        )
    if data.mutants_not_covered:
        items.append(
            f"{data.mutants_not_covered} injected defect(s) sat on changed lines that no test executes at all."
        )
    coverage = _metric(metrics, "changed_line_coverage")
    if coverage and coverage.available and coverage.value is not None and float(coverage.value) < 1.0:
        items.append(
            f"{data.changed_lines - data.covered_changed_lines} changed line(s) were never executed by any test."
        )
    if not data.regression_comparable:
        items.append(
            "Whether this change breaks existing behaviour is unknown: "
            + (data.regression_unavailable_reason or "no comparable baseline run exists.")
        )
    if data.property_status == ExecutionStatus.NOT_SUPPORTED.value:
        items.append(f"No property-based invariant could be checked: {data.property_skip_reason}")
    if data.mutation_score is None and data.mutation_skip_reason:
        items.append(f"Defect-detection ability was not measured: {data.mutation_skip_reason}")
    return items


def evaluate(data: GateInput) -> GateResult:
    """Run the gate over the supplied evidence."""
    policy = policy_for(data.risk_tier)
    metrics = build_metrics(data)
    rules = evaluate_rules(metrics, data, policy)

    if any(r.decision == GateDecision.BLOCK.value for r in rules):
        decision = GateDecision.BLOCK.value
    elif any(r.decision == GateDecision.WARN.value for r in rules):
        decision = GateDecision.WARN.value
    else:
        decision = GateDecision.PASS.value

    # Reasons are ordered by severity so the first line explains the decision.
    order = {GateDecision.BLOCK.value: 0, GateDecision.WARN.value: 1, GateDecision.PASS.value: 2}
    reasons = [f"[{r.decision}] {r.rule}: {r.reason}" for r in sorted(rules, key=lambda r: order[r.decision])]

    return GateResult(
        decision=decision,
        trust_level=_trust_level(decision, metrics, data),
        policy_name=policy.name,
        risk_tier=data.risk_tier,
        metrics=metrics,
        rules=rules,
        reasons=reasons,
        unverified=_unverified_behaviour(data, metrics),
    )
