"""BASELINE vs POST_CHANGE comparison (Part 3, Layer F).

A failing suite after a change is not automatically the change's fault:
the repository may have arrived with failures already. Conversely a
passing suite is not automatically good news if tests that used to run
have quietly disappeared.

This module compares two real runs test-by-test and classifies each one,
so the gate can act on the number that actually matters — regressions —
rather than on a total failure count.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.models.enums import RegressionClass, TestOutcome
from app.services.verification.testrun import TestCaseResult, TestRunResult


@dataclass
class TestDelta:
    nodeid: str
    classification: str  # one of RegressionClass
    baseline_outcome: str = ""
    post_change_outcome: str = ""
    message: str = ""


@dataclass
class RegressionReport:
    comparable: bool
    deltas: list[TestDelta] = field(default_factory=list)
    unavailable_reason: str = ""

    def _of(self, *classes: RegressionClass) -> list[TestDelta]:
        wanted = {c.value for c in classes}
        return [d for d in self.deltas if d.classification in wanted]

    @property
    def regressions(self) -> list[TestDelta]:
        """Tests that passed before this change and fail after it."""
        return self._of(RegressionClass.REGRESSION)

    @property
    def pre_existing_failures(self) -> list[TestDelta]:
        return self._of(RegressionClass.PRE_EXISTING_FAILURE)

    @property
    def fixed(self) -> list[TestDelta]:
        return self._of(RegressionClass.FIXED)

    @property
    def new_failing(self) -> list[TestDelta]:
        return self._of(RegressionClass.NEW_TEST_FAIL)

    @property
    def new_passing(self) -> list[TestDelta]:
        return self._of(RegressionClass.NEW_TEST_PASS)

    @property
    def removed(self) -> list[TestDelta]:
        return self._of(RegressionClass.REMOVED)

    @property
    def has_regressions(self) -> bool:
        return bool(self.regressions)

    def summary(self) -> dict:
        return {
            "comparable": self.comparable,
            "regressions": len(self.regressions),
            "pre_existing_failures": len(self.pre_existing_failures),
            "fixed": len(self.fixed),
            "new_tests_passing": len(self.new_passing),
            "new_tests_failing": len(self.new_failing),
            "removed_tests": len(self.removed),
            "unavailable_reason": self.unavailable_reason,
        }


def _failed(outcome: str) -> bool:
    return outcome in (TestOutcome.FAILED.value, TestOutcome.ERROR.value)


def _classify(baseline: TestCaseResult | None, post: TestCaseResult | None) -> str:
    if baseline is None and post is not None:
        return RegressionClass.NEW_TEST_FAIL.value if _failed(post.outcome) else RegressionClass.NEW_TEST_PASS.value
    if baseline is not None and post is None:
        return RegressionClass.REMOVED.value
    assert baseline is not None and post is not None  # the both-None key cannot occur
    if _failed(baseline.outcome) and _failed(post.outcome):
        return RegressionClass.PRE_EXISTING_FAILURE.value
    if _failed(baseline.outcome) and not _failed(post.outcome):
        return RegressionClass.FIXED.value
    if not _failed(baseline.outcome) and _failed(post.outcome):
        return RegressionClass.REGRESSION.value
    return RegressionClass.STABLE_PASS.value


def compare(baseline: TestRunResult | None, post_change: TestRunResult) -> RegressionReport:
    """Classify every test by comparing the two runs.

    Returns `comparable=False` when there is no usable per-test baseline:
    without one, a failure genuinely cannot be attributed, and saying so
    is more useful than guessing.
    """
    if baseline is None:
        return RegressionReport(
            comparable=False,
            unavailable_reason="No baseline test run was recorded, so new failures cannot be distinguished from pre-existing ones.",
        )
    if not baseline.junit_available or not post_change.junit_available:
        return RegressionReport(
            comparable=False,
            unavailable_reason=(
                "Per-test results are unavailable for "
                + ("the baseline run" if not baseline.junit_available else "the post-change run")
                + ", so only the overall pass/fail of each run can be compared."
            ),
        )

    before = baseline.by_nodeid()
    after = post_change.by_nodeid()
    deltas: list[TestDelta] = []
    for nodeid in sorted(set(before) | set(after)):
        b, p = before.get(nodeid), after.get(nodeid)
        deltas.append(
            TestDelta(
                nodeid=nodeid,
                classification=_classify(b, p),
                baseline_outcome=b.outcome if b else "",
                post_change_outcome=p.outcome if p else "",
                message=(p.message if p and _failed(p.outcome) else "")[:1000],
            )
        )
    return RegressionReport(comparable=True, deltas=deltas)
