"""Acceptance criteria and requirement-to-test traceability (Part 3, Layer C).

The point of this module is to have something to check the change
against that did *not* come from the implementation. If the only
specification is the code the model wrote, then tests derived from it
can only ever confirm what the code already does.

Criteria therefore come from the developer's intent and the approved
plan, expressed as individually checkable statements, and tests are
traced back to them. The report can then answer "which of the things we
asked for is actually verified by a test that ran and passed?" instead
of "how many tests passed".

Traceability here is a documented heuristic (token overlap between a
criterion and a test's name, docstring and asserted symbols), and it is
labelled as such wherever it is shown. It is never presented as proof
that a test fully verifies a criterion.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.models.enums import ExecutionStatus, TestOutcome

_STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "to", "for", "in", "on", "with", "that", "this", "it", "is",
    "are", "be", "should", "must", "can", "will", "not", "no", "any", "all", "when", "if", "then",
    "add", "added", "adds", "make", "makes", "use", "uses", "using", "same", "new", "existing",
    "test", "tests", "testing", "case", "cases", "code", "system", "behaviour", "behavior",
}

#: Deterministic intent rules. Each maps a recognisable concern in the
#: developer's wording onto concrete, independently checkable criteria.
#: These are derived from the REQUEST, never from the generated code.
_INTENT_RULES: list[tuple[re.Pattern, str, list[str]]] = [
    (
        re.compile(r"\b(duplicate|idempoten\w*|double[- ]charg\w*|exactly once)\b", re.I),
        "behavioral",
        [
            "Repeating the same request with the same idempotency key does not create a second record.",
            "A duplicate request returns a deterministic response rather than a new result.",
            "Two different idempotency keys are still treated as two separate operations.",
        ],
    ),
    (
        re.compile(r"\b(negative|non-negative|oversell|out of stock|inventory|stock)\b", re.I),
        "behavioral",
        [
            "The tracked quantity can never become negative.",
            "An operation that would exceed the available quantity is rejected.",
        ],
    ),
    (
        re.compile(r"\b(retry|retries|backoff|transient|timeout)\b", re.I),
        "reliability",
        [
            "A failed operation can be retried under the defined policy without corrupting state.",
            "A timeout does not leave the operation in an indeterminate state.",
        ],
    ),
    (
        re.compile(r"\b(valid\w*|invalid|reject\w*|sanitiz\w*|constraint)\b", re.I),
        "behavioral",
        [
            "Invalid input is rejected with a controlled error rather than being accepted.",
            "Boundary values at the edge of the accepted range behave as specified.",
        ],
    ),
    (
        re.compile(r"\b(auth\w*|login|password|token|permission|role|access)\b", re.I),
        "security",
        [
            "An unauthenticated or unauthorised caller is refused.",
            "Credentials and tokens are never returned or logged in clear text.",
        ],
    ),
    (
        re.compile(r"\b(rate[- ]?limit\w*|throttl\w*|quota)\b", re.I),
        "reliability",
        ["Requests beyond the configured limit are refused rather than served."],
    ),
]

#: Always applicable: a change must not break what already worked. This
#: criterion is verified by the regression comparison, not by a new test.
COMPATIBILITY_CRITERION = "Existing behaviour that the change did not target keeps working."


@dataclass
class Criterion:
    criterion_id: str
    text: str
    source: str  # intent_rules | plan
    category: str = "behavioral"
    verified_by: list[str] = field(default_factory=list)  # node ids
    status: str = ExecutionStatus.NOT_RUN.value

    @property
    def verified(self) -> bool:
        return self.status == ExecutionStatus.PASSED.value


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def extract(intent: str, plan_criteria: list[str] | None = None) -> list[Criterion]:
    """Derive checkable acceptance criteria from the intent and plan.

    Plan criteria come first (they were reviewed and approved by a
    person); rule-derived criteria are added for concerns the plan did
    not already state, so an approved plan is never overridden.
    """
    criteria: list[Criterion] = []
    seen: set[str] = set()

    def add(text: str, source: str, category: str) -> None:
        normalized = " ".join(text.lower().split())
        if not normalized or normalized in seen:
            return
        seen.add(normalized)
        criteria.append(
            Criterion(criterion_id=f"AC{len(criteria) + 1}", text=text.strip(), source=source, category=category)
        )

    for text in plan_criteria or []:
        if isinstance(text, str) and text.strip():
            add(text, "plan", "behavioral")

    for pattern, category, texts in _INTENT_RULES:
        if pattern.search(intent or ""):
            for text in texts:
                add(text, "intent_rules", category)

    add(COMPATIBILITY_CRITERION, "intent_rules", "compatibility")
    return criteria


# ---------------------------------------------------------------------------
# Traceability
# ---------------------------------------------------------------------------
def _test_vocabulary(test_file: Path) -> dict[str, set[str]]:
    """Tokens describing each test: its name, docstring and the symbols
    it asserts on. Used to trace tests to criteria."""
    vocabulary: dict[str, set[str]] = {}
    try:
        tree = ast.parse(test_file.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, SyntaxError):
        return vocabulary
    for node in ast.walk(tree):
        if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")):
            continue
        words = _tokens(node.name.replace("_", " "))
        doc = ast.get_docstring(node)
        if doc:
            words |= _tokens(doc)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                words |= _tokens(sub.id.replace("_", " "))
            elif isinstance(sub, ast.Attribute):
                words |= _tokens(sub.attr.replace("_", " "))
            elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                words |= _tokens(sub.value)
        vocabulary[node.name] = words
    return vocabulary


#: A criterion and a test are linked when they share at least this many
#: meaningful tokens. Two is deliberately conservative: one shared word
#: (e.g. "payment") links almost everything to almost everything.
MIN_SHARED_TOKENS = 2


def trace(
    criteria: list[Criterion],
    workspace: Path,
    test_files: list[str],
    outcomes: dict[str, str],
    *,
    regression_comparable: bool = False,
    has_regressions: bool = False,
) -> list[Criterion]:
    """Link each criterion to the tests that appear to verify it, and set
    its status from those tests' real outcomes.

    `outcomes` maps node id -> TestOutcome from an actual run; a
    criterion is only VERIFIED when a linked test genuinely passed.
    """
    for criterion in criteria:
        # The compatibility criterion is verified by the regression
        # comparison rather than by any single test.
        if criterion.text == COMPATIBILITY_CRITERION:
            if not regression_comparable:
                criterion.status = ExecutionStatus.NOT_RUN.value
            elif has_regressions:
                criterion.status = ExecutionStatus.FAILED.value
            else:
                criterion.status = ExecutionStatus.PASSED.value
            continue

        criterion_tokens = _tokens(criterion.text)
        matched: list[str] = []
        for rel in test_files:
            path = workspace / rel
            if not path.is_file():
                continue
            for test_name, words in _test_vocabulary(path).items():
                if len(criterion_tokens & words) >= MIN_SHARED_TOKENS:
                    matched.append(f"{rel}::{test_name}")

        criterion.verified_by = sorted(set(matched))
        if not criterion.verified_by:
            criterion.status = ExecutionStatus.NOT_RUN.value
            continue

        linked_outcomes = [outcomes.get(n) for n in criterion.verified_by]
        observed = [o for o in linked_outcomes if o]
        if not observed:
            # Tests exist for it but none of them ran in this execution.
            criterion.status = ExecutionStatus.NOT_RUN.value
        elif any(o in (TestOutcome.FAILED.value, TestOutcome.ERROR.value) for o in observed):
            criterion.status = ExecutionStatus.FAILED.value
        elif any(o == TestOutcome.PASSED.value for o in observed):
            criterion.status = ExecutionStatus.PASSED.value
        else:
            criterion.status = ExecutionStatus.SKIPPED.value
    return criteria


def requirement_coverage(criteria: list[Criterion]) -> float | None:
    """Verified criteria / total criteria. None when there are none."""
    if not criteria:
        return None
    return round(sum(1 for c in criteria if c.verified) / len(criteria), 4)
