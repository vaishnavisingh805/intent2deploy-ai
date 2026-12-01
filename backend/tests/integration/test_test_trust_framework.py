"""The Test Trust framework, end to end (Part 3/4).

These tests exist to prove the claim the framework is built on: a green
test suite written by the same model that wrote the implementation is not
evidence of correctness, and this system can now tell the difference.

Each test checks a real execution — real pytest runs, real coverage.py
measurements, real mutation runs — never a mocked verdict.
"""
from __future__ import annotations

import json

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.enums import (
    ExecutionStatus,
    GateDecision,
    MutantStatus,
    RegressionClass,
    TestPhase,
    TestProvenance,
    TrustLevel,
)
from app.models.models import (
    AcceptanceCriterion,
    Mutant,
    MutationRun,
    TestCaseRecord,
    TrustAssessment,
)
from app.services import orchestrator as orch
from app.services.providers.local_provider import LocalProvider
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


# ===========================================================================
# Layer A/F: per-test results and regression attribution
# ===========================================================================
def test_baseline_records_each_test_individually(db_session, demo_repo_copy):
    """A single pass/fail boolean cannot attribute a failure; per-test
    records can."""
    wf = _run_to_approved_changes(db_session, demo_repo_copy)

    baseline = db_session.exec(
        select(TestCaseRecord).where(
            TestCaseRecord.workflow_id == wf.id, TestCaseRecord.phase == TestPhase.BASELINE.value
        )
    ).all()
    assert len(baseline) > 20, "the demo repository's suite should be recorded test by test"
    assert all(r.nodeid.endswith(f"::{r.name}") for r in baseline)
    # Every baseline test came with the repository, so none is attributed
    # to the model.
    assert {r.provenance for r in baseline} == {TestProvenance.EXISTING_REPOSITORY.value}


def test_pre_existing_failure_is_not_reported_as_a_regression(demo_repo_copy):
    """A failure that was already there must not be blamed on the change."""
    # A test that fails before the change and still fails after it.
    (demo_repo_copy / "tests" / "test_already_broken.py").write_text(
        "def test_was_already_failing():\n    assert 1 == 2\n", encoding="utf-8"
    )
    before = testrun.run_tests(demo_repo_copy, tag="before", timeout=300)
    after = testrun.run_tests(demo_repo_copy, tag="after", timeout=300)

    report = regression.compare(before, after)
    assert report.comparable
    assert not report.has_regressions, "nothing changed, so there can be no regression"
    assert any(
        d.nodeid.endswith("::test_was_already_failing")
        and d.classification == RegressionClass.PRE_EXISTING_FAILURE.value
        for d in report.deltas
    )


def test_newly_broken_test_is_reported_as_a_regression(demo_repo_copy):
    before = testrun.run_tests(demo_repo_copy, tag="b1", timeout=300)

    # Break an existing behaviour the way a bad change would.
    target = demo_repo_copy / "src" / "shopflow" / "services" / "inventory_service.py"
    source = target.read_text(encoding="utf-8")
    target.write_text(source.replace("def increase_stock", "def increase_stock_renamed", 1), encoding="utf-8")

    after = testrun.run_tests(demo_repo_copy, tag="a1", timeout=300)
    report = regression.compare(before, after)

    assert report.comparable
    assert report.has_regressions, "renaming a used method must surface as a regression"
    assert all(d.baseline_outcome == "PASSED" for d in report.regressions)


def test_comparison_is_refused_without_a_baseline():
    """Without a baseline, attribution is impossible — and the system says
    so rather than guessing."""
    after = testrun.TestRunResult(status=ExecutionStatus.PASSED.value, command="x", exit_code=0, junit_available=True)
    report = regression.compare(None, after)
    assert not report.comparable
    assert "baseline" in report.unavailable_reason.lower()
    assert report.regressions == []


# ===========================================================================
# Layer: changed-line coverage
# ===========================================================================
def test_changed_line_coverage_distinguishes_executed_from_untested_code(demo_repo_copy):
    target = demo_repo_copy / "src" / "shopflow" / "services" / "inventory_service.py"
    original = target.read_text(encoding="utf-8")
    added = (
        "\n\ndef covered_helper(values):\n"
        "    total = 0\n"
        "    for v in values:\n"
        "        total += v\n"
        "    return total\n"
        "\n\ndef untested_helper(x):\n"
        "    if x > 10:\n"
        "        return 'big'\n"
        "    return 'small'\n"
    )
    target.write_text(original + added, encoding="utf-8")

    from app.services.codegen.diffing import make_unified_diff

    rel = "src/shopflow/services/inventory_service.py"
    patch = make_unified_diff(rel, original, original + added)
    changed, excluded = diff_lines.changed_lines_by_file([(rel, patch)])
    assert excluded == []
    assert changed[rel], "the added lines must be recovered from the diff"

    (demo_repo_copy / "tests" / "test_probe.py").write_text(
        "from src.shopflow.services.inventory_service import covered_helper\n\n"
        "def test_covered_helper():\n    assert covered_helper([1, 2]) == 3\n",
        encoding="utf-8",
    )
    run, coverage_json = testrun.run_tests_with_coverage(demo_repo_copy, tag="cov", timeout=600)
    assert run.status == ExecutionStatus.PASSED.value

    report = coverage_map.build(coverage_json, changed)
    assert report.available
    # Partial coverage: the called helper is executed, the other is not.
    assert 0.0 < report.changed_line_coverage < 1.0
    missing = report.files[0].missing_lines
    body = (original + added).splitlines()
    assert any("'big'" in body[line - 1] for line in missing), "untested branch must be reported as uncovered"


def test_coverage_is_unavailable_not_zero_when_it_cannot_be_measured():
    """An unmeasured metric must never be rendered as a real 0%."""
    report = coverage_map.build(None, {"a.py": [1, 2, 3]})
    assert report.available is False
    assert report.changed_line_coverage is None
    assert report.unavailable_reason


# ===========================================================================
# Layer E: mutation testing
# ===========================================================================
@pytest.fixture
def mutation_target(tmp_path):
    """A tiny, controlled target: one function with validation, a
    boundary and arithmetic — plus two suites of differing strength."""
    root = tmp_path / "mut"
    root.mkdir()
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    (root / "discount.py").write_text(
        "def apply_discount(total, percent):\n"
        '    if percent < 0 or percent > 50:\n'
        '        raise ValueError("percent out of range")\n'
        "    if total <= 0:\n"
        '        raise ValueError("total must be positive")\n'
        "    return round(total - (total * percent / 100), 2)\n",
        encoding="utf-8",
    )
    return root


WEAK_SUITE = (
    "from discount import apply_discount\n\n"
    "def test_discount_works():\n"
    "    assert apply_discount(100, 10) is not None\n"
)

STRONG_SUITE = (
    "import pytest\n"
    "from discount import apply_discount\n\n"
    "def test_ten_percent_off():\n    assert apply_discount(100, 10) == 90.0\n\n"
    "def test_zero_percent_unchanged():\n    assert apply_discount(100, 0) == 100.0\n\n"
    "def test_upper_bound_allowed():\n    assert apply_discount(200, 50) == 100.0\n\n"
    "def test_above_bound_rejected():\n"
    "    with pytest.raises(ValueError):\n        apply_discount(100, 51)\n\n"
    "def test_negative_percent_rejected():\n"
    "    with pytest.raises(ValueError):\n        apply_discount(100, -1)\n\n"
    "def test_zero_total_rejected():\n"
    "    with pytest.raises(ValueError):\n        apply_discount(0, 10)\n"
)


def _mutate(root, tmp_path, name):
    return mutation.run(
        root,
        {"discount.py": list(range(1, 7))},
        mutation_workspace=tmp_path / f"{name}-ws",
        max_mutants=20,
        total_budget_seconds=300,
        per_mutant_timeout=60,
    )


def test_weak_suite_lets_injected_defects_survive(mutation_target, tmp_path):
    """The central claim: a suite can be green and still detect nothing."""
    (mutation_target / "test_discount.py").write_text(WEAK_SUITE, encoding="utf-8")

    # The suite passes, which on its own looks like success.
    assert testrun.run_tests(mutation_target, tag="weak-pass", timeout=120).status == ExecutionStatus.PASSED.value

    report = _mutate(mutation_target, tmp_path, "weak")
    assert report.survived > 0, "a permissive suite must let defects through"
    assert report.mutation_score is not None and report.mutation_score < 0.3

    # The defects it misses are real and nameable, not abstract.
    descriptions = " ".join(m.spec.description for m in report.surviving_mutants)
    assert "raise" in descriptions or "arithmetic" in descriptions or "comparison" in descriptions


def test_strong_suite_detects_injected_defects(mutation_target, tmp_path):
    (mutation_target / "test_discount.py").write_text(STRONG_SUITE, encoding="utf-8")
    report = _mutate(mutation_target, tmp_path, "strong")

    assert report.killed > 0
    assert report.mutation_score is not None
    assert report.mutation_score > 0.8, f"a thorough suite should detect most defects, got {report.mutation_score}"
    killers = [m for m in report.results if m.status == MutantStatus.KILLED.value]
    assert all(m.killed_by for m in killers), "the test that detected each defect must be recorded"


def test_mutation_never_touches_the_original_source(mutation_target, tmp_path):
    """Safety requirement: the repository under test is never mutated."""
    (mutation_target / "test_discount.py").write_text(STRONG_SUITE, encoding="utf-8")
    before = (mutation_target / "discount.py").read_text(encoding="utf-8")

    report = _mutate(mutation_target, tmp_path, "safety")
    assert report.results

    assert (mutation_target / "discount.py").read_text(encoding="utf-8") == before
    # The throwaway mutation workspace is cleaned up after the run.
    assert not (tmp_path / "safety-ws").exists()


def test_mutation_score_is_none_rather_than_zero_when_not_measurable(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    report = mutation.run(root, {"README.md": [1]}, mutation_workspace=tmp_path / "ws")
    assert report.status == ExecutionStatus.SKIPPED.value
    assert report.mutation_score is None
    assert report.skip_reason


# ===========================================================================
# 3.2: deterministic test-quality assessment
# ===========================================================================
AGREEABLE_TESTS = (
    "from unittest.mock import patch\n"
    "from src.shopflow.services.payment_service import PaymentService\n\n"
    "def test_runs_but_checks_nothing():\n"
    "    PaymentService(None)\n\n"
    "def test_always_true():\n    assert True\n\n"
    "def test_compares_itself():\n"
    "    value = PaymentService\n    assert value == value\n\n"
    "def test_accepts_anything(client):\n"
    "    resp = client.post('/payments', json={})\n"
    "    assert resp.status_code in (200, 201, 400, 422)\n\n"
    "def test_mocks_the_thing_it_checks():\n"
    "    with patch('src.shopflow.services.payment_service.PaymentService.charge_order') as m:\n"
    "        m.return_value = 'ok'\n        assert m.return_value == 'ok'\n"
)


def test_quality_engine_rejects_tests_that_cannot_detect_anything(demo_repo_copy):
    report = quality.analyse_file(
        "tests/test_generated.py",
        AGREEABLE_TESTS,
        workspace=demo_repo_copy,
        changed_files=["src/shopflow/services/payment_service.py"],
    )
    rules = {f.rule_id for f in report.findings}
    assert "TQ-NO-ASSERTION" in rules
    assert "TQ-TRIVIAL-ASSERTION" in rules
    assert "TQ-TAUTOLOGY" in rules
    assert "TQ-OVERLY-PERMISSIVE" in rules
    assert "TQ-MOCKS-TARGET" in rules
    # Every finding explains itself; a finding with no detail is not evidence.
    assert all(f.detail for f in report.findings)


def test_quality_engine_accepts_a_genuine_test(demo_repo_copy):
    good = (
        "import pytest\n"
        "from src.shopflow.services.payment_service import PaymentService\n\n"
        "def test_duplicate_key_does_not_double_charge(db):\n"
        "    service = PaymentService(db)\n"
        "    first = service.charge_order(order_id=1, idempotency_key='k', amount=500)\n"
        "    second = service.charge_order(order_id=1, idempotency_key='k', amount=500)\n"
        "    assert second.charge_id == first.charge_id\n\n"
        "def test_zero_amount_rejected(db):\n"
        "    with pytest.raises(ValueError):\n"
        "        PaymentService(db).charge_order(order_id=1, idempotency_key='k2', amount=0)\n"
    )
    report = quality.analyse_file(
        "tests/test_good.py",
        good,
        workspace=demo_repo_copy,
        changed_files=["src/shopflow/services/payment_service.py"],
    )
    assert report.findings == [], f"a genuine test should raise no findings, got {[f.rule_id for f in report.findings]}"
    assert report.assertion_density is not None and report.assertion_density >= 1


def test_quality_engine_flags_tests_that_never_reach_the_change(demo_repo_copy):
    unrelated = "def test_arithmetic():\n    assert 1 + 1 == 2\n"
    report = quality.analyse_file(
        "tests/test_unrelated.py",
        unrelated,
        workspace=demo_repo_copy,
        changed_files=["src/shopflow/services/payment_service.py"],
    )
    assert "TQ-NO-TARGET-REFERENCE" in {f.rule_id for f in report.findings}


def test_unparseable_generated_test_is_reported_not_crashed(demo_repo_copy):
    report = quality.analyse_file(
        "tests/test_broken.py", "def test_x(:\n    pass\n", workspace=demo_repo_copy, changed_files=[]
    )
    assert report.parsed is False
    assert [f.rule_id for f in report.findings] == ["TQ-UNPARSEABLE"]


# ===========================================================================
# Layer D: property-based testing
# ===========================================================================
def test_property_tests_find_a_real_invariant_violation(tmp_path):
    root = tmp_path / "prop"
    root.mkdir()
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    (root / "stock.py").write_text(
        "def remaining_stock(quantity: int, reserved: int) -> int:\n"
        "    return quantity - reserved\n",
        encoding="utf-8",
    )

    report = properties.write(root, ["stock.py"])
    assert report.candidates, "a quantity-returning function should yield a property"
    assert (root / properties.PROPERTY_TEST_FILE).is_file()

    run = testrun.run_tests(root, tag="prop", timeout=300)
    report = properties.record_execution(report, run.stdout, {c.nodeid: c.outcome for c in run.cases})

    assert report.status == ExecutionStatus.FAILED.value
    assert report.failed >= 1
    # The counterexample must carry the inputs, or it is not actionable.
    assert report.falsifying_examples
    assert "=" in report.falsifying_examples[0]


def test_property_tests_hold_for_a_correct_implementation(tmp_path):
    root = tmp_path / "prop_ok"
    root.mkdir()
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    (root / "stock.py").write_text(
        "def remaining_stock(quantity: int, reserved: int) -> int:\n"
        "    return max(0, quantity - reserved)\n",
        encoding="utf-8",
    )
    report = properties.write(root, ["stock.py"])
    run = testrun.run_tests(root, tag="prop_ok", timeout=300)
    report = properties.record_execution(report, run.stdout, {c.nodeid: c.outcome for c in run.cases})
    assert report.status == ExecutionStatus.PASSED.value
    assert report.failed == 0


def test_property_generation_reports_not_supported_instead_of_passing(tmp_path):
    """When no invariant can be derived, the honest answer is
    NOT_SUPPORTED — never a property that trivially passes."""
    root = tmp_path / "noprop"
    root.mkdir()
    (root / "opaque.py").write_text("class Thing:\n    def go(self):\n        return 1\n", encoding="utf-8")
    report = properties.write(root, ["opaque.py"])
    assert report.status == ExecutionStatus.NOT_SUPPORTED.value
    assert report.skip_reason
    assert not (root / properties.PROPERTY_TEST_FILE).exists()


# ===========================================================================
# Layer C: acceptance criteria and traceability
# ===========================================================================
def test_criteria_are_derived_from_the_intent_not_the_code():
    criteria = acceptance.extract("Prevent duplicate payment requests.", [])
    texts = " ".join(c.text.lower() for c in criteria)
    assert "idempotency key" in texts
    assert "second record" in texts or "deterministic response" in texts
    # A change must always be checked against breaking what already worked.
    assert any(c.text == acceptance.COMPATIBILITY_CRITERION for c in criteria)
    assert all(c.source in ("intent_rules", "plan") for c in criteria)


def test_criterion_is_only_verified_by_a_test_that_actually_passed(tmp_path):
    root = tmp_path / "trace"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_dup.py").write_text(
        "def test_duplicate_idempotency_key_creates_no_second_record():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    criteria = acceptance.extract("Prevent duplicate payment requests.", [])

    traced = acceptance.trace(criteria, root, ["tests/test_dup.py"], {}, regression_comparable=False)
    assert all(c.status != ExecutionStatus.PASSED.value for c in traced), (
        "with no recorded outcome, nothing may count as verified"
    )

    nodeid = "tests/test_dup.py::test_duplicate_idempotency_key_creates_no_second_record"
    traced = acceptance.trace(
        acceptance.extract("Prevent duplicate payment requests.", []),
        root,
        ["tests/test_dup.py"],
        {nodeid: "FAILED"},
        regression_comparable=True,
    )
    assert any(c.status == ExecutionStatus.FAILED.value for c in traced)

    traced = acceptance.trace(
        acceptance.extract("Prevent duplicate payment requests.", []),
        root,
        ["tests/test_dup.py"],
        {nodeid: "PASSED"},
        regression_comparable=True,
    )
    assert any(c.status == ExecutionStatus.PASSED.value for c in traced)


# ===========================================================================
# 3.1: provenance
# ===========================================================================
def test_generated_tests_are_distinguished_from_repository_tests(demo_repo_copy):
    index = provenance.build_index(
        demo_repo_copy,
        ["tests/test_generated_by_model.py"],
        property_files=["tests/test_i2d_properties.py"],
    )
    assert index.for_file("tests/test_payments.py") == TestProvenance.EXISTING_REPOSITORY.value
    assert index.for_file("tests/test_generated_by_model.py") == TestProvenance.LLM_GENERATED.value
    assert index.for_file("tests/test_i2d_properties.py") == TestProvenance.PROPERTY_BASED.value
    assert index.for_nodeid("tests/test_payments.py::test_charge") == TestProvenance.EXISTING_REPOSITORY.value


# ===========================================================================
# Part 4: the gate
# ===========================================================================
def test_green_generated_suite_cannot_pass_a_critical_gate():
    """The scenario the framework exists for: the model wrote the payment
    code and tests that agree with it, every test passes, and the tests
    cannot detect an injected defect."""
    result = gate.evaluate(
        gate.GateInput(
            test_cases=[
                (f"tests/test_gen.py::test_{i}", "PASSED", TestProvenance.LLM_GENERATED.value) for i in range(8)
            ],
            post_change_status=ExecutionStatus.PASSED.value,
            regression_comparable=True,
            regressions=0,
            coverage_available=True,
            changed_line_coverage=0.95,
            changed_lines=20,
            covered_changed_lines=19,
            mutation_status=ExecutionStatus.PASSED.value,
            mutation_score=0.2,
            mutants_killed=2,
            mutants_survived=8,
            surviving_mutant_descriptions=["payment_service.py:42 a raise that rejects a duplicate was removed"],
            requirement_coverage=0.3,
            criteria_total=10,
            criteria_verified=3,
            unverified_criteria=["Repeating the same request with the same key does not create a second record."],
            risk_tier="critical",
        )
    )
    assert result.decision == GateDecision.BLOCK.value
    assert result.trust_level == TrustLevel.UNVERIFIED.value
    # The block must be explained, and name the independence requirement.
    assert any("Independent evidence" in r for r in result.reasons)
    assert any("mutation" in r.lower() for r in result.reasons)
    # And it must say what is still unverified.
    assert any("duplicate" in u.lower() for u in result.unverified)


def test_independent_evidence_lets_the_same_change_pass():
    result = gate.evaluate(
        gate.GateInput(
            test_cases=[
                ("tests/test_payments.py::test_existing", "PASSED", TestProvenance.EXISTING_REPOSITORY.value),
                ("tests/test_i2d_properties.py::test_prop", "PASSED", TestProvenance.PROPERTY_BASED.value),
                ("tests/test_gen.py::test_new", "PASSED", TestProvenance.LLM_GENERATED.value),
            ],
            post_change_status=ExecutionStatus.PASSED.value,
            regression_comparable=True,
            regressions=0,
            pre_existing_failures=2,
            coverage_available=True,
            changed_line_coverage=0.95,
            changed_lines=20,
            covered_changed_lines=19,
            mutation_status=ExecutionStatus.PASSED.value,
            mutation_score=0.9,
            mutants_killed=9,
            mutants_survived=1,
            requirement_coverage=0.9,
            criteria_total=10,
            criteria_verified=9,
            property_status=ExecutionStatus.PASSED.value,
            properties_generated=2,
            properties_passed=2,
            risk_tier="critical",
        )
    )
    assert result.decision == GateDecision.PASS.value
    assert result.trust_level == TrustLevel.VERIFIED.value


def test_a_regression_always_blocks():
    result = gate.evaluate(
        gate.GateInput(
            test_cases=[("tests/t.py::a", "FAILED", TestProvenance.EXISTING_REPOSITORY.value)],
            post_change_status=ExecutionStatus.FAILED.value,
            regression_comparable=True,
            regressions=1,
            risk_tier="standard",
        )
    )
    assert result.decision == GateDecision.BLOCK.value
    assert any("regression" in r.lower() for r in result.reasons)


def test_falsified_property_blocks_even_with_everything_else_green():
    result = gate.evaluate(
        gate.GateInput(
            test_cases=[("tests/t.py::a", "PASSED", TestProvenance.EXISTING_REPOSITORY.value)],
            post_change_status=ExecutionStatus.FAILED.value,
            regression_comparable=True,
            regressions=0,
            coverage_available=True,
            changed_line_coverage=1.0,
            changed_lines=5,
            covered_changed_lines=5,
            mutation_score=1.0,
            mutants_killed=5,
            requirement_coverage=1.0,
            criteria_total=2,
            criteria_verified=2,
            property_status=ExecutionStatus.FAILED.value,
            properties_generated=1,
            properties_failed=1,
            falsifying_examples=["test_prop_remaining_stock_never_negative(quantity=0, reserved=1)"],
            risk_tier="standard",
        )
    )
    assert result.decision == GateDecision.BLOCK.value
    assert any("counterexample" in r.lower() for r in result.reasons)


def test_critical_tier_blocks_on_unmeasured_evidence_while_standard_warns():
    def run(tier: str):
        return gate.evaluate(
            gate.GateInput(
                test_cases=[("tests/t.py::a", "PASSED", TestProvenance.EXISTING_REPOSITORY.value)],
                post_change_status=ExecutionStatus.PASSED.value,
                regression_comparable=False,
                regression_unavailable_reason="No baseline run was recorded.",
                coverage_available=False,
                coverage_unavailable_reason="coverage.py produced no report.",
                risk_tier=tier,
            )
        )

    assert run("critical").decision == GateDecision.BLOCK.value
    assert run("standard").decision == GateDecision.WARN.value
    # Neither invents a value for what it could not measure.
    for metric in run("standard").metrics:
        if metric.key in ("changed_line_coverage", "mutation_score"):
            assert metric.available is False
            assert metric.value is None
            assert metric.unavailable_reason


def test_every_metric_documents_its_own_formula():
    """A number a developer cannot re-derive is not engineering evidence."""
    result = gate.evaluate(gate.GateInput(post_change_status=ExecutionStatus.PASSED.value))
    assert result.metrics
    for metric in result.metrics:
        assert metric.formula, f"{metric.key} has no documented formula"
        assert metric.source, f"{metric.key} has no documented source"


# ===========================================================================
# End-to-end through the orchestrator
# ===========================================================================
def _run_to_approved_changes(session, repo_path, intent="Add password reset functionality with appropriate tests."):
    provider = LocalProvider()
    project = orch.create_project(session, "Trust Framework Test")
    repo = orch.register_repository(session, project.id, str(repo_path))
    wf = orch.create_workflow(session, project.id, repo.id, intent)
    wf = orch.run_indexing(session, wf.id)
    wf = orch.run_planning(session, wf.id, provider)
    orch.approve_plan(session, wf.id, True)
    orch.run_codegen(session, wf.id, provider)
    return orch.approve_changes(session, wf.id, True)


def test_validation_produces_a_full_evidence_trail(db_session, demo_repo_copy, monkeypatch):
    """One real workflow must leave behind every kind of evidence the
    trust report claims to show."""
    monkeypatch.setattr(settings, "mutation_testing_enabled", True)
    monkeypatch.setattr(settings, "mutation_max_mutants", 6)
    monkeypatch.setattr(settings, "mutation_budget_seconds", 180)

    wf = _run_to_approved_changes(db_session, demo_repo_copy)
    provider = LocalProvider()
    orch.run_test_generation(db_session, wf.id, provider)
    orch.run_validation(db_session, wf.id)

    assessment = db_session.exec(
        select(TrustAssessment).where(TrustAssessment.workflow_id == wf.id)
    ).first()
    assert assessment is not None, "validation must produce a trust assessment"
    assert assessment.decision in {d.value for d in GateDecision}
    assert assessment.trust_level in {t.value for t in TrustLevel}
    assert assessment.risk_tier in ("standard", "elevated", "critical")

    metrics = json.loads(assessment.metrics_json)
    assert metrics, "the assessment must carry its metrics"
    for metric in metrics.values():
        assert metric["formula"] and metric["source"]
        # One invariant across every metric: if it was not measured, it
        # carries no value. A 0 would read as a real (and in some cases
        # excellent) measurement.
        if not metric["available"]:
            assert metric["value"] is None, metric["key"]
            assert metric["unavailable_reason"], metric["key"]

    reasons = json.loads(assessment.reasons_json)
    assert reasons and all(r.startswith("[") for r in reasons), "each reason states its own verdict"

    # Per-test records for both phases.
    post = db_session.exec(
        select(TestCaseRecord).where(
            TestCaseRecord.workflow_id == wf.id, TestCaseRecord.phase == TestPhase.POST_CHANGE.value
        )
    ).all()
    assert post, "the post-change run must be recorded test by test"

    # Acceptance criteria derived and traced.
    criteria = db_session.exec(select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == wf.id)).all()
    assert criteria
    assert all(c.status in {s.value for s in ExecutionStatus} for c in criteria)

    # A mutation run was recorded, with a real status either way.
    runs = db_session.exec(select(MutationRun).where(MutationRun.workflow_id == wf.id)).all()
    assert len(runs) == 1
    run = runs[0]
    assert run.status in {s.value for s in ExecutionStatus}
    if run.status == ExecutionStatus.SKIPPED.value:
        assert run.skip_reason, "a skipped mutation run must say why"
    else:
        mutants = db_session.exec(select(Mutant).where(Mutant.run_id == run.id)).all()
        assert len(mutants) == run.generated
    # A score is either a real measurement or absent — never a filler 0.
    assert run.mutation_score is None or 0.0 <= run.mutation_score <= 1.0


def test_verification_artifacts_never_reach_the_change(db_session, demo_repo_copy, monkeypatch):
    """Coverage data, JUnit reports and generated property tests are
    evidence, not deliverables."""
    monkeypatch.setattr(settings, "mutation_testing_enabled", False)
    wf = _run_to_approved_changes(db_session, demo_repo_copy)
    provider = LocalProvider()
    orch.run_test_generation(db_session, wf.id, provider)
    orch.run_validation(db_session, wf.id)

    from app.services.validation.sandbox import workspace_path

    workspace = workspace_path(wf.id)
    assert not (workspace / testrun.ARTIFACT_DIR).exists(), "coverage/JUnit artifacts must be cleaned up"
    assert not (workspace / properties.PROPERTY_TEST_FILE).exists(), (
        "generated property tests are evidence and must not be committed"
    )


def test_verification_failure_does_not_destroy_the_validation_result(db_session, demo_repo_copy, monkeypatch):
    """Validation already recorded real results; a verification fault
    must not take them down with it."""
    wf = _run_to_approved_changes(db_session, demo_repo_copy)
    provider = LocalProvider()
    orch.run_test_generation(db_session, wf.id, provider)

    def explode(*args, **kwargs):
        raise RuntimeError("verification subsystem is broken")

    monkeypatch.setattr("app.services.orchestrator.verification.run_post_change", explode)
    wf = orch.run_validation(db_session, wf.id)

    from app.models.models import ValidationResult

    results = db_session.exec(select(ValidationResult).where(ValidationResult.workflow_id == wf.id)).all()
    assert results, "the validation stages must still be persisted"
    assert db_session.exec(select(TrustAssessment).where(TrustAssessment.workflow_id == wf.id)).first() is None


def test_mutant_verdicts_are_deterministic_and_not_shadowed_by_stale_bytecode(mutation_target, tmp_path):
    """A mutant must never be reported SURVIVED without having run.

    CPython validates a cached .pyc against the source's size and its
    mtime in whole seconds. Mutants are written to the same path within
    the same second, and an operator swap like `a * b` -> `a / b` keeps
    the file exactly the same length, so a stale .pyc can look valid and
    the mutated code is never executed. The suite then passes and the
    mutant looks like an undetected defect when in truth it was never
    tested. Bytecode caching is therefore disabled for mutant runs, which
    also makes verdicts reproducible.
    """
    (mutation_target / "test_discount.py").write_text(STRONG_SUITE, encoding="utf-8")

    runs = [_mutate(mutation_target, tmp_path, f"determinism-{i}") for i in range(3)]
    signatures = {
        (r.mutation_score, tuple(sorted(m.spec.mutant_id for m in r.surviving_mutants))) for r in runs
    }
    assert len(signatures) == 1, f"mutation verdicts must be reproducible, got {signatures}"

    # The same-length arithmetic swap (`*` -> `/`), the mutation most
    # likely to be shadowed by a stale .pyc, must be detected.
    arithmetic = [
        m for m in runs[0].results if m.spec.operator == "arithmetic-operator" and "* -> /" in m.spec.description
    ]
    assert arithmetic, "the fixture should produce an arithmetic mutant"
    assert all(m.status == MutantStatus.KILLED.value for m in arithmetic), (
        "a suite asserting exact totals must detect a multiplication turned into a division"
    )


# ===========================================================================
# Generated artifacts must never corrupt the verification run itself
# ===========================================================================
def test_no_property_is_generated_for_a_non_importable_path(tmp_path):
    """Regression: a path like `.github/scripts/check.py` becomes the module
    name `.github.scripts.check`, and `import .github.scripts.check` does
    not parse. pytest aborts collection for the WHOLE suite on one
    unparseable module, so this previously stopped all 76 repository tests
    from running and then reported "0 of 235 changed lines covered" — a
    fabricated-looking measurement produced by a broken run.
    """
    root = tmp_path / "repo"
    (root / ".github" / "scripts").mkdir(parents=True)
    (root / ".github" / "scripts" / "production_check.py").write_text(
        "def one(i: int) -> int:\n    return i + 1\n", encoding="utf-8"
    )

    report = properties.write(root, [".github/scripts/production_check.py"])
    assert report.status == ExecutionStatus.NOT_SUPPORTED.value
    assert report.generated == 0
    assert not (root / properties.PROPERTY_TEST_FILE).exists()


def test_generated_property_module_always_parses(tmp_path):
    """Whatever is generated must compile, or it is discarded."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "ok.py").write_text("def total_items(count: int) -> int:\n    return count\n", encoding="utf-8")

    report = properties.write(root, ["ok.py", ".github/workflows/ci.yml", "weird-dir/mod.py"])
    assert report.candidates, "the importable module should still yield a property"
    source = (root / properties.PROPERTY_TEST_FILE).read_text(encoding="utf-8")
    compile(source, "generated", "exec")  # must not raise
    # The non-importable paths contributed no imports.
    assert ".github" not in source
    assert "weird-dir" not in source


def test_a_collection_error_is_an_error_not_a_measurement(tmp_path):
    """A suite that cannot be collected produced no verdict, so coverage
    must be reported as unavailable rather than 0%."""
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    (root / "tests" / "test_fine.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    # One unparseable module is enough to abort the whole session.
    (root / "tests" / "test_broken.py").write_text("import .nope.nope\n", encoding="utf-8")

    run = testrun.run_tests(root, tag="broken", timeout=120)
    assert run.exit_code == 2
    assert run.status == ExecutionStatus.ERROR.value, "an aborted collection is not a test failure"
    assert "could not collect" in run.note

    # And the gate must treat it as "nothing measured", not as a bad result.
    result = gate.evaluate(
        gate.GateInput(post_change_status=run.status, coverage_available=False, risk_tier="standard")
    )
    assert result.trust_level == TrustLevel.INSUFFICIENT_EVIDENCE.value
    assert result.decision == GateDecision.BLOCK.value
    coverage_metric = next(m for m in result.metrics if m.key == "changed_line_coverage")
    assert coverage_metric.value is None and coverage_metric.available is False


def test_delivery_scaffolding_is_excluded_from_coverage_and_named():
    """A change that adds CI and container files alongside a small code
    change must not have its coverage metric swamped by scaffolding.

    Measured for real: one workflow's generated CI helper contributed 198
    of 235 "changed lines", pulling overall changed-line coverage to 3%
    while the one application file it touched was at 16%. The gate then
    blocked for a reason that told the developer nothing.
    """
    assert diff_lines.is_application_code("src/shopflow/services/payment_service.py")
    assert diff_lines.is_application_code("./src/app/main.py")
    assert diff_lines.is_application_code("tests/test_payments.py")
    # Scaffolding: run by CI, not by the repository's test suite.
    for path in (
        ".github/scripts/production_check.py",
        ".github/workflows/docker.yml",
        "Dockerfile",
        "docker-compose.yml",
        ".dockerignore",
        "README.md",
        "pyproject.toml",
    ):
        assert not diff_lines.is_application_code(path), path

    changed, excluded = diff_lines.changed_lines_by_file(
        [
            ("src/app/pay.py", "@@ -1,0 +1,2 @@\n+a = 1\n+b = 2\n"),
            (".github/scripts/check.py", "@@ -1,0 +1,3 @@\n+x = 1\n+y = 2\n+z = 3\n"),
            ("Dockerfile", "@@ -1,0 +1,1 @@\n+FROM python\n"),
        ]
    )
    assert set(changed) == {"src/app/pay.py"}
    # The exclusion is visible, never silent.
    assert excluded == [".github/scripts/check.py", "Dockerfile"]
