"""Property-based tests (Part 3, Layer D).

An example-based test states "f(2, 10) == 1.8". If the model that wrote
`f` also wrote that expectation, the test proves only that the model is
self-consistent. A property states something that must hold for *every*
input — "the stored quantity is never negative", "doing this twice is
the same as doing it once" — and Hypothesis then searches for a
counterexample.

That makes the oracle independent of the implementation: the invariant
comes from the domain, and the inputs come from Hypothesis, not from the
model.

Properties are only emitted when a matching construct is actually found
in the changed code, by AST inspection. When nothing matches, the result
is NOT_SUPPORTED with the reason — never a passing property that checks
nothing.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.models.enums import ExecutionStatus
from app.services.verification.provenance import PROPERTY_TEST_MARKER

#: Where generated property tests are written inside the workspace.
PROPERTY_TEST_FILE = "tests/test_i2d_properties.py"

#: Quantities that must never go negative, by parameter/function naming.
_NON_NEGATIVE_HINTS = re.compile(
    r"(stock|quantity|qty|inventory|balance|count|total|amount|available|remaining)", re.I
)
_IDEMPOTENCY_HINTS = re.compile(r"(idempotency[_-]?key|request[_-]?id|dedup\w*|transaction[_-]?id)", re.I)
_ROUND_TRIP_PAIRS = (
    ("to_dict", "from_dict"),
    ("serialize", "deserialize"),
    ("encode", "decode"),
    ("dumps", "loads"),
)

#: Hypothesis strategy for each annotation we can generate values for.
#: An unannotated or unsupported parameter makes the function ineligible,
#: rather than being guessed at.
_STRATEGIES = {
    "int": "st.integers(min_value=-1000, max_value=1000)",
    "float": "st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False)",
    "str": "st.text(max_size=64)",
    "bool": "st.booleans()",
}
_NON_NEGATIVE_STRATEGIES = {
    "int": "st.integers(min_value=0, max_value=1000)",
    "float": "st.floats(min_value=0, max_value=1e6, allow_nan=False, allow_infinity=False)",
}


@dataclass
class PropertyCandidate:
    property_id: str
    name: str
    invariant: str
    target: str  # "module.function"
    source: str  # the generated test function source


@dataclass
class PropertyReport:
    status: str  # one of ExecutionStatus
    candidates: list[PropertyCandidate] = field(default_factory=list)
    test_file: str = ""
    skip_reason: str = ""
    # Filled in after execution.
    passed: int = 0
    failed: int = 0
    falsifying_examples: list[str] = field(default_factory=list)

    @property
    def generated(self) -> int:
        return len(self.candidates)


def _annotation_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Subscript):
        return _annotation_name(node.value)
    return ""


def _module_path(file: str) -> str:
    return ".".join(Path(file.replace("\\", "/")).with_suffix("").parts)


def _is_importable_module(file: str) -> bool:
    """Whether `file` can be reached by a plain `import a.b.c`.

    Every path segment has to be a valid Python identifier. Repository
    paths frequently are not — `.github/scripts/production_check.py`
    becomes `.github.scripts.production_check`, and emitting
    `import .github.scripts.production_check` produces a module that
    does not parse. A single unparseable test module makes pytest abort
    collection for the WHOLE suite, which would turn the verification
    run into a false "0% coverage, nothing tested" result. So anything
    not importable is excluded from property generation.
    """
    if not file.endswith(".py"):
        return False
    parts = Path(file.replace("\\", "/")).with_suffix("").parts
    return bool(parts) and all(part.isidentifier() for part in parts)


@dataclass
class _Function:
    name: str
    module: str
    args: list[tuple[str, str]]  # (name, annotation)
    returns: str
    is_method: bool
    lineno: int
    raises: set[str]


def _scan_functions(workspace: Path, changed_files: list[str]) -> list[_Function]:
    functions: list[_Function] = []
    for file in changed_files:
        if not _is_importable_module(file):
            continue
        path = workspace / file
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, SyntaxError):
            continue
        module = _module_path(file)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_"):
                continue
            args = [(a.arg, _annotation_name(a.annotation)) for a in node.args.args]
            is_method = bool(args) and args[0][0] in ("self", "cls")
            if is_method:
                args = args[1:]
            raised = {
                _annotation_name(sub.exc.func) if isinstance(sub.exc, ast.Call) else _annotation_name(sub.exc)
                for sub in ast.walk(node)
                if isinstance(sub, ast.Raise) and sub.exc is not None
            }
            functions.append(
                _Function(
                    name=node.name,
                    module=module,
                    args=args,
                    returns=_annotation_name(node.returns),
                    is_method=is_method,
                    lineno=node.lineno,
                    raises={r for r in raised if r},
                )
            )
    return functions


def _strategy_for(arg_name: str, annotation: str, *, non_negative: bool) -> str | None:
    if non_negative and _NON_NEGATIVE_HINTS.search(arg_name) and annotation in _NON_NEGATIVE_STRATEGIES:
        return _NON_NEGATIVE_STRATEGIES[annotation]
    return _STRATEGIES.get(annotation)


def build_candidates(workspace: Path, changed_files: list[str]) -> list[PropertyCandidate]:
    """Derive executable property tests from the changed code's shape."""
    candidates: list[PropertyCandidate] = []
    functions = _scan_functions(workspace, changed_files)
    by_name = {f"{f.module}.{f.name}": f for f in functions}

    def next_id() -> str:
        return f"PROP{len(candidates) + 1:02d}"

    for func in functions:
        if func.is_method or not func.args:
            continue  # methods need an instance; constructing one safely is not generic
        qualified = f"{func.module}.{func.name}"

        # --- Property 1: a quantity-like result is never negative --------
        if _NON_NEGATIVE_HINTS.search(func.name) and func.returns in ("int", "float"):
            strategies = [_strategy_for(a, ann, non_negative=True) for a, ann in func.args]
            if all(strategies):
                args_signature = ", ".join(a for a, _ in func.args)
                candidates.append(
                    PropertyCandidate(
                        property_id=next_id(),
                        name=f"{func.name} never returns a negative quantity",
                        invariant=f"For all valid inputs, {func.name}(...) >= 0.",
                        target=qualified,
                        source=(
                            f"@settings(max_examples=50, deadline=None)\n"
                            f"@given({', '.join(f'{a}={s}' for (a, _), s in zip(func.args, strategies))})\n"
                            f"def test_prop_{func.name}_never_negative({args_signature}):\n"
                            f"    \"\"\"{func.name} must never report a negative quantity.\"\"\"\n"
                            f"    try:\n"
                            f"        result = {func.module}.{func.name}({args_signature})\n"
                            f"    except (ValueError, TypeError, KeyError, ZeroDivisionError):\n"
                            f"        return  # rejecting invalid input is correct behaviour\n"
                            f"    assert result >= 0, f\"{func.name} returned a negative quantity: {{result}}\"\n"
                        ),
                    )
                )

        # --- Property 2: idempotent call ---------------------------------
        if any(_IDEMPOTENCY_HINTS.search(a) for a, _ in func.args):
            strategies = [_strategy_for(a, ann, non_negative=True) for a, ann in func.args]
            if all(strategies):
                args_signature = ", ".join(a for a, _ in func.args)
                candidates.append(
                    PropertyCandidate(
                        property_id=next_id(),
                        name=f"{func.name} is idempotent for a repeated key",
                        invariant=f"Calling {func.name} twice with the same key gives the same result as calling it once.",
                        target=qualified,
                        source=(
                            f"@settings(max_examples=40, deadline=None)\n"
                            f"@given({', '.join(f'{a}={s}' for (a, _), s in zip(func.args, strategies))})\n"
                            f"def test_prop_{func.name}_idempotent({args_signature}):\n"
                            f"    \"\"\"A repeated call with the same key must not produce a second effect.\"\"\"\n"
                            f"    try:\n"
                            f"        first = {func.module}.{func.name}({args_signature})\n"
                            f"        second = {func.module}.{func.name}({args_signature})\n"
                            f"    except (ValueError, TypeError, KeyError):\n"
                            f"        return\n"
                            f"    assert first == second, \"repeating the call with the same key changed the result\"\n"
                        ),
                    )
                )

        # --- Property 3: input robustness --------------------------------
        strategies = [_strategy_for(a, ann, non_negative=False) for a, ann in func.args]
        if all(strategies) and func.args:
            declared = sorted(func.raises & {"ValueError", "TypeError", "KeyError", "LookupError", "ArithmeticError"})
            allowed = ", ".join(declared) or "ValueError, TypeError, KeyError"
            args_signature = ", ".join(a for a, _ in func.args)
            candidates.append(
                PropertyCandidate(
                    property_id=next_id(),
                    name=f"{func.name} fails only in declared ways",
                    invariant=(
                        f"For any input of the declared types, {func.name} either returns or raises "
                        f"one of ({allowed}) — never an unexpected exception."
                    ),
                    target=qualified,
                    source=(
                        f"@settings(max_examples=50, deadline=None)\n"
                        f"@given({', '.join(f'{a}={s}' for (a, _), s in zip(func.args, strategies))})\n"
                        f"def test_prop_{func.name}_controlled_failure({args_signature}):\n"
                        f"    \"\"\"Arbitrary well-typed input must not cause an uncontrolled crash.\"\"\"\n"
                        f"    try:\n"
                        f"        {func.module}.{func.name}({args_signature})\n"
                        f"    except ({allowed}):\n"
                        f"        pass  # a controlled rejection is acceptable\n"
                        f"    except Exception as exc:  # noqa: BLE001 - this is the property under test\n"
                        f"        raise AssertionError(\n"
                        f"            f\"{func.name} raised an undeclared {{type(exc).__name__}}: {{exc}}\"\n"
                        f"        ) from exc\n"
                    ),
                )
            )

    # --- Property 4: serialisation round-trip ----------------------------
    for to_name, from_name in _ROUND_TRIP_PAIRS:
        for qualified, func in by_name.items():
            if func.name != to_name:
                continue
            inverse = f"{func.module}.{from_name}"
            if inverse not in by_name:
                continue
            candidates.append(
                PropertyCandidate(
                    property_id=next_id(),
                    name=f"{to_name}/{from_name} round-trip preserves the value",
                    invariant=f"{from_name}({to_name}(x)) == x for every representable x.",
                    target=qualified,
                    source=(
                        f"@settings(max_examples=40, deadline=None)\n"
                        f"@given(payload=st.dictionaries(st.text(max_size=12), st.integers(), max_size=5))\n"
                        f"def test_prop_{to_name}_{from_name}_round_trip(payload):\n"
                        f"    \"\"\"Encoding then decoding must return the original value.\"\"\"\n"
                        f"    try:\n"
                        f"        encoded = {func.module}.{to_name}(payload)\n"
                        f"        decoded = {func.module}.{from_name}(encoded)\n"
                        f"    except (ValueError, TypeError, KeyError):\n"
                        f"        return\n"
                        f"    assert decoded == payload, \"round-trip did not preserve the value\"\n"
                    ),
                )
            )
    return candidates


def render_module(candidates: list[PropertyCandidate], changed_files: list[str]) -> str:
    """Render the property test module.

    Imports are module-level (`import a.b.c`) so a property can reference
    the target by its full path without needing to know which symbols
    exist.
    """
    modules = sorted({_module_path(f) for f in changed_files if _is_importable_module(f)})
    import_lines = "\n".join(f"import {m}" for m in modules)
    bodies = "\n\n".join(c.source for c in candidates)
    invariants = "\n".join(f"#   {c.property_id}: {c.invariant}" for c in candidates)
    return (
        f'"""Property-based tests generated by Intent2Deploy.\n\n'
        f"Each property states something that must hold for EVERY input, so the\n"
        f"oracle does not depend on the implementation under test. Inputs are\n"
        f"produced by Hypothesis, which actively searches for a counterexample.\n\n"
        f"Properties checked here:\n{invariants}\n"
        f'"""\n'
        f"{PROPERTY_TEST_MARKER}\n"
        f"from __future__ import annotations\n\n"
        f"from hypothesis import given, settings\n"
        f"from hypothesis import strategies as st\n\n"
        f"{import_lines}\n\n\n"
        f"{bodies}"
    )


def write(workspace: Path, changed_files: list[str]) -> PropertyReport:
    """Generate and write the property test module into the workspace."""
    candidates = build_candidates(workspace, changed_files)
    if not candidates:
        return PropertyReport(
            status=ExecutionStatus.NOT_SUPPORTED.value,
            skip_reason=(
                "No construct in the changed code matched a known property template. Property generation "
                "needs a module-level function with type-annotated scalar parameters (a quantity-returning "
                "function, an idempotency-keyed operation, or a serialise/deserialise pair); methods needing "
                "a constructed instance are out of scope."
            ),
        )
    source = render_module(candidates, changed_files)

    # Last line of defence: never write a test module that does not parse.
    # pytest aborts collection for the entire suite on one unparseable
    # module, so a broken generated file would not merely fail itself — it
    # would stop every real test from running and make the verification
    # look like "nothing is covered". Better to report NOT_SUPPORTED.
    try:
        compile(source, PROPERTY_TEST_FILE, "exec")
    except (SyntaxError, ValueError) as exc:
        return PropertyReport(
            status=ExecutionStatus.NOT_SUPPORTED.value,
            skip_reason=(
                f"The generated property module did not compile ({exc}), so it was discarded rather than "
                "written: one unparseable test module would stop the whole suite from running."
            ),
        )

    target = workspace / PROPERTY_TEST_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    return PropertyReport(
        status=ExecutionStatus.NOT_RUN.value, candidates=candidates, test_file=PROPERTY_TEST_FILE
    )


#: Strips pytest's failure-report gutter ("E   ") from a captured line.
_GUTTER_RE = re.compile(r"^\s*E\s{0,8}")


def falsifying_examples(stdout: str) -> list[str]:
    """Extract Hypothesis counterexamples from pytest output.

    Hypothesis prints a counterexample over several lines, and pytest
    prefixes each one with its own "E   " gutter:

        E       Falsifying example: test_x(
        E           quantity=0,
        E           reserved=1,
        E       )

    The input values are the whole point of the evidence, so the block is
    collected line by line until its closing parenthesis. (A regex with a
    lookahead stops at the gutter `E` instead, keeping only the header.)
    """
    examples: list[str] = []
    lines = (stdout or "").splitlines()
    for i, raw in enumerate(lines):
        if "Falsifying example:" not in raw:
            continue
        header = _GUTTER_RE.sub("", raw).split("Falsifying example:", 1)[1].strip()
        parts = [header]
        for follow in lines[i + 1 : i + 15]:
            text = _GUTTER_RE.sub("", follow).strip()
            if not text:
                break
            parts.append(text)
            if text.endswith(")"):
                break
        examples.append(" ".join(parts)[:300])
    return examples[:10]


def record_execution(report: PropertyReport, stdout: str, outcomes: dict[str, str]) -> PropertyReport:
    """Attach real execution results to a property report.

    `outcomes` maps node id -> TestOutcome from the actual run, so a
    property is only reported as holding if its test genuinely passed.
    """
    if not report.candidates:
        return report
    prefix = f"{report.test_file}::"
    relevant = {n: o for n, o in outcomes.items() if n.startswith(prefix)}
    report.passed = sum(1 for o in relevant.values() if o == "PASSED")
    report.failed = sum(1 for o in relevant.values() if o in ("FAILED", "ERROR"))
    report.falsifying_examples = falsifying_examples(stdout)
    if not relevant:
        report.status = ExecutionStatus.NOT_RUN.value
    elif report.failed:
        report.status = ExecutionStatus.FAILED.value
    else:
        report.status = ExecutionStatus.PASSED.value
    return report
