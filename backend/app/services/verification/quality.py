"""Deterministic test-quality assessment (Part 3.2).

Every finding here comes from parsing the test's own source with `ast`
and comparing it against facts about the change. Nothing in this module
asks a model whether a test is good — a model that wrote a wrong
implementation and wrong tests to match would also rate those tests
highly, so its opinion cannot be the acceptance authority. The
`advisory` flag on a finding exists for optional LLM-sourced signals;
the gate never treats an advisory finding as sufficient to block or to
pass.

The rules answer concrete questions:

  does the test assert anything at all?
  is the assertion trivially or tautologically true?
  does it reach the code this change actually touched?
  does it mock away the very behaviour it claims to verify?
  does it accept almost any outcome?
  does it exercise error paths and boundaries?
  does it merely restate an implementation detail?
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from app.models.enums import Severity

# ---------------------------------------------------------------------------
# Rule catalogue. Each entry documents what the rule proves, because a
# finding that cannot be explained is not usable engineering evidence.
# ---------------------------------------------------------------------------
RULES: dict[str, dict] = {
    "TQ-NO-ASSERTION": {
        "name": "Test asserts nothing",
        "severity": Severity.CRITICAL.value,
        "explains": "The test executes code but checks no outcome, so it passes whatever the code does.",
    },
    "TQ-TRIVIAL-ASSERTION": {
        "name": "Assertion is trivially true",
        "severity": Severity.CRITICAL.value,
        "explains": "An assertion on a constant (assert True, assert 1) cannot fail and proves nothing.",
    },
    "TQ-TAUTOLOGY": {
        "name": "Assertion compares a value with itself",
        "severity": Severity.CRITICAL.value,
        "explains": "Both sides of the comparison are the same expression, so it holds regardless of behaviour.",
    },
    "TQ-NO-TARGET-REFERENCE": {
        "name": "Test never references the changed code",
        "severity": Severity.HIGH.value,
        "explains": "The test imports nothing from the files this change touched, so it cannot be evidence about the change.",
    },
    "TQ-NO-TARGET-CALL": {
        "name": "Changed code imported but never called",
        "severity": Severity.HIGH.value,
        "explains": "The symbol under test is imported but never invoked, so the changed logic does not run.",
    },
    "TQ-MOCKS-TARGET": {
        "name": "Test mocks the behaviour it should verify",
        "severity": Severity.HIGH.value,
        "explains": "The changed code itself is patched out, so the assertion checks the mock rather than the implementation.",
    },
    "TQ-OVERLY-PERMISSIVE": {
        "name": "Assertion accepts almost any result",
        "severity": Severity.MEDIUM.value,
        "explains": "Assertions such as `is not None`, `len(x) >= 0` or a wide set of accepted status codes pass for both correct and incorrect behaviour.",
    },
    "TQ-IMPLEMENTATION-DETAIL": {
        "name": "Test asserts on an implementation detail",
        "severity": Severity.LOW.value,
        "explains": "Asserting on private attributes or call counts couples the test to how the code is written, not to what it does.",
    },
    "TQ-NO-ERROR-PATH": {
        "name": "No error path is exercised",
        "severity": Severity.MEDIUM.value,
        "explains": "No test in this file checks a rejection, exception or error status, so failure handling is unverified.",
    },
    "TQ-NO-BOUNDARY": {
        "name": "No boundary or edge value is exercised",
        "severity": Severity.LOW.value,
        "explains": "No test in this file uses a boundary value (zero, negative, empty, limit), so edge behaviour is unverified.",
    },
    "TQ-REDUNDANT": {
        "name": "Test duplicates an existing test",
        "severity": Severity.LOW.value,
        "explains": "An existing repository test already makes the same assertions, so this adds no new evidence.",
    },
    "TQ-UNPARSEABLE": {
        "name": "Test file does not parse",
        "severity": Severity.CRITICAL.value,
        "explains": "The generated test file is not valid Python, so it cannot run at all.",
    },
}

#: Names that indicate an assertion is checking an error/rejection path.
_ERROR_PATH_NAMES = {"raises", "warns", "fail", "pytest_raises"}
_ERROR_STATUS_CODES = {400, 401, 402, 403, 404, 405, 409, 410, 415, 422, 429, 500, 502, 503, 504}
#: Values whose presence suggests a deliberate boundary case.
_BOUNDARY_LITERALS = {0, -1, 1, "", None}
#: A status-code assertion accepting this many alternatives is not a check.
_PERMISSIVE_STATUS_CHOICES = 3


@dataclass
class QualityFinding:
    rule_id: str
    test_file: str
    nodeid: str = ""
    detail: str = ""
    evidence: list[str] = field(default_factory=list)
    advisory: bool = False

    @property
    def rule_name(self) -> str:
        return RULES.get(self.rule_id, {}).get("name", self.rule_id)

    @property
    def severity(self) -> str:
        return RULES.get(self.rule_id, {}).get("severity", Severity.LOW.value)


@dataclass
class TestFunctionQuality:
    nodeid: str
    name: str
    assertion_count: int = 0
    calls_target: bool = False
    references_target: bool = False
    exercises_error_path: bool = False
    uses_boundary_value: bool = False
    mocks_target: bool = False


@dataclass
class FileQuality:
    test_file: str
    parsed: bool = True
    functions: list[TestFunctionQuality] = field(default_factory=list)
    findings: list[QualityFinding] = field(default_factory=list)

    @property
    def assertion_count(self) -> int:
        return sum(f.assertion_count for f in self.functions)

    @property
    def assertion_density(self) -> float | None:
        """Assertions per test function; None when the file has no tests."""
        if not self.functions:
            return None
        return round(self.assertion_count / len(self.functions), 2)


# ---------------------------------------------------------------------------
# Changed-code identifiers
# ---------------------------------------------------------------------------
def target_identifiers(changed_files: list[str]) -> tuple[set[str], set[str]]:
    """Module paths and module base names for the changed files.

    A test may import `src.shopflow.services.payment_service`,
    `shopflow.services.payment_service` or just `payment_service`, so
    every suffix is treated as a reference to the changed code.
    """
    modules: set[str] = set()
    basenames: set[str] = set()
    for file in changed_files:
        if not file.endswith(".py"):
            continue
        parts = Path(file.replace("\\", "/")).with_suffix("").parts
        if not parts:
            continue
        basenames.add(parts[-1])
        for i in range(len(parts)):
            modules.add(".".join(parts[i:]))
    return modules, basenames


def _symbols_defined_in(workspace: Path, changed_files: list[str]) -> set[str]:
    """Top-level function/class names defined in the changed files.

    Used to tell "called the changed code" from "imported the module and
    called something else".
    """
    symbols: set[str] = set()
    for file in changed_files:
        if not file.endswith(".py"):
            continue
        path = workspace / file
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                symbols.add(node.name)
    return symbols


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------
def _dotted(node: ast.AST) -> str:
    """Render an attribute/name chain as a dotted string."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _is_constant_truthy(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and bool(node.value) and not isinstance(node.value, str)


def _same_expression(a: ast.AST, b: ast.AST) -> bool:
    try:
        return ast.dump(a) == ast.dump(b)
    except (RecursionError, ValueError):
        return False


def _literal_values(node: ast.AST) -> list[object]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant)]


def _imported_names(tree: ast.Module, modules: set[str], basenames: set[str]) -> set[str]:
    """Names bound by importing the changed code."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module in modules or module.split(".")[-1] in basenames:
                for alias in node.names:
                    bound.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in modules or alias.name.split(".")[-1] in basenames:
                    bound.add(alias.asname or alias.name.split(".")[-1])
    return bound


# ---------------------------------------------------------------------------
# Per-test analysis
# ---------------------------------------------------------------------------
def _analyse_function(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    test_file: str,
    target_names: set[str],
    target_symbols: set[str],
    modules: set[str],
    basenames: set[str],
    findings: list[QualityFinding],
) -> TestFunctionQuality:
    nodeid = f"{test_file}::{func.name}"
    quality = TestFunctionQuality(nodeid=nodeid, name=func.name)

    assertions: list[ast.AST] = []
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            assertions.append(node)
        elif isinstance(node, ast.Call):
            called = _dotted(node.func)
            tail = called.split(".")[-1]
            root = called.split(".")[0]
            # pytest.raises / pytest.warns count as assertions about an error path.
            if tail in _ERROR_PATH_NAMES:
                assertions.append(node)
                quality.exercises_error_path = True
            # unittest-style self.assertX
            if tail.startswith("assert") and tail != "assert":
                assertions.append(node)
            if root in target_names or tail in target_symbols:
                quality.calls_target = True
            # Mocking the changed code out.
            if tail in ("patch", "setattr", "patch_object"):
                patched = " ".join(
                    str(a.value) for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)
                ) + " " + " ".join(_dotted(a) for a in node.args if not isinstance(a, ast.Constant))
                if any(m in patched for m in modules) or any(
                    b and b in patched.split(".") for b in basenames
                ):
                    quality.mocks_target = True
                    findings.append(
                        QualityFinding(
                            rule_id="TQ-MOCKS-TARGET",
                            test_file=test_file,
                            nodeid=nodeid,
                            detail=f"{func.name} patches the changed code ({patched.strip()[:120]}), so the assertion checks the patch, not the implementation.",
                            evidence=[patched.strip()[:200]],
                        )
                    )
        elif isinstance(node, ast.Name) and node.id in target_names:
            quality.references_target = True
        elif isinstance(node, ast.Attribute) and _dotted(node).split(".")[0] in target_names:
            quality.references_target = True

    if quality.calls_target:
        quality.references_target = True
    quality.assertion_count = len(assertions)

    # --- assertion-level rules ---
    for node in assertions:
        if not isinstance(node, ast.Assert):
            continue
        test = node.test
        if isinstance(test, ast.Constant):
            findings.append(
                QualityFinding(
                    rule_id="TQ-TRIVIAL-ASSERTION",
                    test_file=test_file,
                    nodeid=nodeid,
                    detail=f"{func.name} asserts the constant {test.value!r}, which cannot fail.",
                    evidence=[f"line {node.lineno}: assert {test.value!r}"],
                )
            )
        elif _is_constant_truthy(test):
            findings.append(
                QualityFinding(
                    rule_id="TQ-TRIVIAL-ASSERTION",
                    test_file=test_file,
                    nodeid=nodeid,
                    detail=f"{func.name} asserts a constant truthy value.",
                    evidence=[f"line {node.lineno}"],
                )
            )
        elif isinstance(test, ast.Compare) and len(test.comparators) == 1:
            left, right, op = test.left, test.comparators[0], test.ops[0]
            if _same_expression(left, right):
                findings.append(
                    QualityFinding(
                        rule_id="TQ-TAUTOLOGY",
                        test_file=test_file,
                        nodeid=nodeid,
                        detail=f"{func.name} compares an expression with itself, so the assertion always holds.",
                        evidence=[f"line {node.lineno}"],
                    )
                )
            # `is not None` / `>= 0` / `in (many statuses)`
            if isinstance(op, ast.IsNot) and isinstance(right, ast.Constant) and right.value is None:
                findings.append(
                    QualityFinding(
                        rule_id="TQ-OVERLY-PERMISSIVE",
                        test_file=test_file,
                        nodeid=nodeid,
                        detail=f"{func.name} only checks the result is not None, which holds for a wrong value too.",
                        evidence=[f"line {node.lineno}"],
                    )
                )
            if isinstance(op, ast.GtE) and isinstance(right, ast.Constant) and right.value == 0 and "len" in _dotted(left):
                findings.append(
                    QualityFinding(
                        rule_id="TQ-OVERLY-PERMISSIVE",
                        test_file=test_file,
                        nodeid=nodeid,
                        detail=f"{func.name} asserts a length is >= 0, which is true of every sequence.",
                        evidence=[f"line {node.lineno}"],
                    )
                )
            if isinstance(op, ast.In) and isinstance(right, (ast.Tuple, ast.List, ast.Set)):
                codes = [v for v in _literal_values(right) if isinstance(v, int)]
                mixes_success_and_error = any(c < 400 for c in codes) and any(c in _ERROR_STATUS_CODES for c in codes)
                if len(right.elts) >= _PERMISSIVE_STATUS_CHOICES or mixes_success_and_error:
                    findings.append(
                        QualityFinding(
                            rule_id="TQ-OVERLY-PERMISSIVE",
                            test_file=test_file,
                            nodeid=nodeid,
                            detail=(
                                f"{func.name} accepts {len(right.elts)} different results"
                                + (" including both success and error statuses" if mixes_success_and_error else "")
                                + ", so it passes whether the behaviour is right or wrong."
                            ),
                            evidence=[f"line {node.lineno}: accepted {codes or len(right.elts)}"],
                        )
                    )

        # error paths and boundaries, from the assertion's literals
        for value in _literal_values(node):
            if isinstance(value, int) and value in _ERROR_STATUS_CODES:
                quality.exercises_error_path = True
            if value in _BOUNDARY_LITERALS or (isinstance(value, str) and value == ""):
                quality.uses_boundary_value = True

        # implementation-detail assertions
        for sub in ast.walk(node):
            dotted = _dotted(sub) if isinstance(sub, (ast.Attribute, ast.Name)) else ""
            tail = dotted.split(".")[-1] if dotted else ""
            if tail.startswith("_") and not tail.startswith("__"):
                findings.append(
                    QualityFinding(
                        rule_id="TQ-IMPLEMENTATION-DETAIL",
                        test_file=test_file,
                        nodeid=nodeid,
                        detail=f"{func.name} asserts on the private member `{dotted}`.",
                        evidence=[f"line {node.lineno}: {dotted}"],
                    )
                )
                break
            if tail in ("call_count", "called", "call_args", "assert_called_once_with", "mock_calls"):
                findings.append(
                    QualityFinding(
                        rule_id="TQ-IMPLEMENTATION-DETAIL",
                        test_file=test_file,
                        nodeid=nodeid,
                        detail=f"{func.name} asserts on mock call bookkeeping (`{tail}`) rather than on behaviour.",
                        evidence=[f"line {node.lineno}"],
                    )
                )
                break

    # boundary values anywhere in the test body (arguments, not just asserts)
    if not quality.uses_boundary_value:
        for value in _literal_values(func):
            if value in _BOUNDARY_LITERALS:
                quality.uses_boundary_value = True
                break

    if not quality.assertion_count:
        findings.append(
            QualityFinding(
                rule_id="TQ-NO-ASSERTION",
                test_file=test_file,
                nodeid=nodeid,
                detail=f"{func.name} runs code but asserts nothing, so it passes for any behaviour.",
                evidence=[f"line {func.lineno}"],
            )
        )

    return quality


def _assertion_signature(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """A normalized fingerprint of a test's assertions, for redundancy
    detection — the test's name and variable names are ignored, so a
    renamed copy of an existing test is still recognised."""
    parts = [ast.dump(n.test, annotate_fields=False) for n in ast.walk(func) if isinstance(n, ast.Assert)]
    return "|".join(sorted(parts))


def analyse_file(
    test_file: str,
    source: str,
    *,
    workspace: Path,
    changed_files: list[str],
    existing_signatures: dict[str, str] | None = None,
) -> FileQuality:
    """Assess one test file against the change it is supposed to verify."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return FileQuality(
            test_file=test_file,
            parsed=False,
            findings=[
                QualityFinding(
                    rule_id="TQ-UNPARSEABLE",
                    test_file=test_file,
                    detail=f"{test_file} is not valid Python: {exc.msg} (line {exc.lineno}).",
                    evidence=[str(exc)],
                )
            ],
        )

    modules, basenames = target_identifiers(changed_files)
    target_symbols = _symbols_defined_in(workspace, changed_files)
    target_names = _imported_names(tree, modules, basenames) | basenames

    findings: list[QualityFinding] = []
    functions: list[TestFunctionQuality] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            functions.append(
                _analyse_function(
                    node,
                    test_file=test_file,
                    target_names=target_names,
                    target_symbols=target_symbols,
                    modules=modules,
                    basenames=basenames,
                    findings=findings,
                )
            )

    result = FileQuality(test_file=test_file, functions=functions, findings=findings)

    # --- file-level rules ---
    if functions and changed_files:
        if not any(f.references_target for f in functions):
            findings.append(
                QualityFinding(
                    rule_id="TQ-NO-TARGET-REFERENCE",
                    test_file=test_file,
                    detail=(
                        f"No test in {test_file} imports or references the changed files "
                        f"({', '.join(changed_files[:3])}), so this file is not evidence about this change."
                    ),
                    evidence=changed_files[:5],
                )
            )
        elif not any(f.calls_target for f in functions):
            findings.append(
                QualityFinding(
                    rule_id="TQ-NO-TARGET-CALL",
                    test_file=test_file,
                    detail=f"{test_file} references the changed code but never calls it, so the changed logic does not execute.",
                    evidence=sorted(target_names)[:5],
                )
            )

    if functions and not any(f.exercises_error_path for f in functions):
        findings.append(
            QualityFinding(
                rule_id="TQ-NO-ERROR-PATH",
                test_file=test_file,
                detail=f"No test in {test_file} checks a rejection, exception or error status.",
            )
        )
    if functions and not any(f.uses_boundary_value for f in functions):
        findings.append(
            QualityFinding(
                rule_id="TQ-NO-BOUNDARY",
                test_file=test_file,
                detail=f"No test in {test_file} exercises a boundary value (zero, negative, empty).",
            )
        )

    # redundancy against the repository's own tests
    if existing_signatures:
        for node in ast.walk(tree):
            if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")):
                continue
            signature = _assertion_signature(node)
            if not signature:
                continue
            duplicate_of = existing_signatures.get(signature)
            if duplicate_of and duplicate_of != f"{test_file}::{node.name}":
                findings.append(
                    QualityFinding(
                        rule_id="TQ-REDUNDANT",
                        test_file=test_file,
                        nodeid=f"{test_file}::{node.name}",
                        detail=f"{node.name} makes the same assertions as the existing test {duplicate_of}.",
                        evidence=[duplicate_of],
                    )
                )
    return result


def signatures_for_existing_tests(root: Path, test_files: set[str]) -> dict[str, str]:
    """Assertion fingerprints of the repository's pre-existing tests, so
    a generated test that merely restates one can be flagged."""
    signatures: dict[str, str] = {}
    for rel in sorted(test_files):
        path = root / rel
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                signature = _assertion_signature(node)
                if signature:
                    signatures.setdefault(signature, f"{rel}::{node.name}")
    return signatures
