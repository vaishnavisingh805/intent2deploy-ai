"""Mutation testing over the changed code (Part 3, Layer E).

This is the most direct answer available to "can these tests detect a
defect?". Small, realistic defects are injected into the lines this
change touched, and the suite is run against each mutated copy:

  KILLED      a test failed  -> the tests can detect that defect
  SURVIVED    all tests pass -> that defect would ship unnoticed
  NOT_COVERED the mutated line is never executed by any test
  NOT_VIABLE  the mutated source does not even compile
  TIMED_OUT   the mutant made the suite hang; no verdict

Scope and safety:

* Only the changed lines of changed files are mutated, so the run is
  about this change rather than about the whole repository.
* Mutants are applied inside a dedicated copy of the workspace. The
  user's original repository is never mutated.
* Every mutant run has its own timeout, and the session as a whole has a
  mutant budget and a wall-clock budget, so a pathological case cannot
  stall the pipeline.

A mutation score is NOT a measure of correctness, and is deliberately
reported as None rather than 0 when no viable, covered mutant could be
produced.
"""
from __future__ import annotations

import ast
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.models.enums import ExecutionStatus, MutantStatus
from app.services.verification.testrun import run_tests

#: Safety/budget defaults. Overridable by the caller (and by settings).
DEFAULT_MAX_MUTANTS = 24
DEFAULT_TOTAL_BUDGET_SECONDS = 420
DEFAULT_PER_MUTANT_TIMEOUT = 90

_COMPARISON_SWAPS: list[tuple[type[ast.cmpop], type[ast.cmpop], str]] = [
    (ast.Eq, ast.NotEq, "== -> !="),
    (ast.NotEq, ast.Eq, "!= -> =="),
    (ast.Lt, ast.LtE, "< -> <="),
    (ast.LtE, ast.Lt, "<= -> <"),
    (ast.Gt, ast.GtE, "> -> >="),
    (ast.GtE, ast.Gt, ">= -> >"),
    (ast.In, ast.NotIn, "in -> not in"),
    (ast.NotIn, ast.In, "not in -> in"),
    (ast.Is, ast.IsNot, "is -> is not"),
    (ast.IsNot, ast.Is, "is not -> is"),
]

_ARITHMETIC_SWAPS: list[tuple[type[ast.operator], type[ast.operator], str]] = [
    (ast.Add, ast.Sub, "+ -> -"),
    (ast.Sub, ast.Add, "- -> +"),
    (ast.Mult, ast.Div, "* -> /"),
    (ast.Div, ast.Mult, "/ -> *"),
]


@dataclass
class MutantSpec:
    """One planned defect: enough information to reproduce it exactly."""

    mutant_id: str
    file: str
    line: int
    operator: str
    description: str
    original_source: str
    mutated_source: str  # the whole mutated file


@dataclass
class MutantResult:
    spec: MutantSpec
    status: str  # one of MutantStatus
    killed_by: list[str] = field(default_factory=list)
    duration_ms: int = 0


@dataclass
class MutationReport:
    status: str  # one of ExecutionStatus
    engine: str = "ast-mutation-v1"
    results: list[MutantResult] = field(default_factory=list)
    target_files: list[str] = field(default_factory=list)
    test_command: str = ""
    duration_ms: int = 0
    skip_reason: str = ""
    workspace_path: str = ""

    def _count(self, status: MutantStatus) -> int:
        return sum(1 for r in self.results if r.status == status.value)

    @property
    def killed(self) -> int:
        return self._count(MutantStatus.KILLED)

    @property
    def survived(self) -> int:
        return self._count(MutantStatus.SURVIVED)

    @property
    def timed_out(self) -> int:
        return self._count(MutantStatus.TIMED_OUT)

    @property
    def not_viable(self) -> int:
        return self._count(MutantStatus.NOT_VIABLE)

    @property
    def not_covered(self) -> int:
        return self._count(MutantStatus.NOT_COVERED)

    @property
    def mutation_score(self) -> float | None:
        """killed / (killed + survived).

        Deliberately excludes NOT_COVERED, NOT_VIABLE and TIMED_OUT
        mutants: including them would mix "the tests missed a defect"
        with "no defect could be tested here". Returns None when the
        denominator is zero, so the UI can say "not measurable" instead
        of showing 0%.
        """
        decided = self.killed + self.survived
        if decided == 0:
            return None
        return round(self.killed / decided, 4)

    @property
    def surviving_mutants(self) -> list[MutantResult]:
        return [r for r in self.results if r.status == MutantStatus.SURVIVED.value]


# ---------------------------------------------------------------------------
# Mutant generation
# ---------------------------------------------------------------------------
class _Mutator(ast.NodeTransformer):
    """Applies exactly one mutation, identified by (variant, occurrence).

    Each visitor counts *only* the sites belonging to its own variant, so
    occurrence N of a variant is stable and independent of how many sites
    the other variants have. (Sharing one counter across variants made
    enumeration stop at the first site of a different kind.)
    """

    def __init__(self, target_index: int, variant: str) -> None:
        self.target_index = target_index
        self.variant = variant
        self.index = -1
        self.sites = 0  # candidate sites seen for this variant
        self.applied: tuple[int, str, str] | None = None  # (line, operator, description)

    def _hit(self) -> bool:
        """Count a candidate site for the active variant and report
        whether it is the one to mutate."""
        self.sites += 1
        self.index += 1
        return self.index == self.target_index

    # -- comparisons ------------------------------------------------------
    def visit_Compare(self, node: ast.Compare) -> ast.AST:  # noqa: N802
        self.generic_visit(node)
        if self.variant != "comparison":
            return node
        for i, op in enumerate(node.ops):
            for original, replacement, label in _COMPARISON_SWAPS:
                if type(op) is original:
                    if self._hit() and self.applied is None:
                        node.ops[i] = replacement()
                        self.applied = (node.lineno, "comparison-operator", f"comparison {label}")
                        return node
                    break
        return node

    # -- boundaries and booleans -----------------------------------------
    def visit_Constant(self, node: ast.Constant) -> ast.AST:  # noqa: N802
        if isinstance(node.value, bool):
            if self.variant == "boolean" and self._hit() and self.applied is None:
                self.applied = (node.lineno, "boolean-literal", f"{node.value} -> {not node.value}")
                return ast.copy_location(ast.Constant(value=not node.value), node)
            return node
        if isinstance(node.value, int):
            if self.variant == "boundary" and self._hit() and self.applied is None:
                self.applied = (node.lineno, "boundary-value", f"{node.value} -> {node.value + 1}")
                return ast.copy_location(ast.Constant(value=node.value + 1), node)
        return node

    # -- arithmetic -------------------------------------------------------
    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:  # noqa: N802
        self.generic_visit(node)
        if self.variant != "arithmetic":
            return node
        for original, replacement, label in _ARITHMETIC_SWAPS:
            if type(node.op) is original:
                if self._hit() and self.applied is None:
                    node.op = replacement()
                    self.applied = (node.lineno, "arithmetic-operator", f"arithmetic {label}")
                break
        return node

    # -- logical ----------------------------------------------------------
    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:  # noqa: N802
        self.generic_visit(node)
        if self.variant != "logical":
            return node
        if self._hit() and self.applied is None:
            label = "and -> or" if isinstance(node.op, ast.And) else "or -> and"
            node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
            self.applied = (node.lineno, "logical-operator", label)
        return node

    # -- removed validation ----------------------------------------------
    def visit_Raise(self, node: ast.Raise) -> ast.AST:  # noqa: N802
        if self.variant != "remove-raise":
            return node
        if self._hit() and self.applied is None:
            self.applied = (node.lineno, "remove-validation", "a raise that rejects invalid input was removed")
            return ast.copy_location(ast.Pass(), node)
        return node

    # -- returned value ---------------------------------------------------
    def visit_Return(self, node: ast.Return) -> ast.AST:  # noqa: N802
        self.generic_visit(node)
        if self.variant != "return-value" or node.value is None:
            return node
        if self._hit() and self.applied is None:
            self.applied = (node.lineno, "return-value", "the returned value was replaced with None")
            return ast.copy_location(ast.Return(value=ast.Constant(value=None)), node)
        return node


_VARIANTS = ("comparison", "boundary", "boolean", "logical", "arithmetic", "remove-raise", "return-value")


def generate_mutants(
    workspace: Path,
    changed_lines: dict[str, list[int]],
    *,
    covered_lines: dict[str, set[int]] | None = None,
    max_mutants: int = DEFAULT_MAX_MUTANTS,
) -> list[MutantSpec]:
    """Plan mutants for the changed lines of the changed files.

    Mutants are produced per (file, variant, occurrence) and filtered to
    the lines this change actually touched, so the run measures the
    tests' sensitivity to *this* change.
    """
    specs: list[MutantSpec] = []
    counter = 0
    for file in sorted(changed_lines):
        if not file.endswith(".py"):
            continue
        path = workspace / file
        if not path.is_file():
            continue
        try:
            original_source = path.read_text(encoding="utf-8")
            baseline_tree = ast.parse(original_source)
        except (OSError, SyntaxError):
            continue

        wanted_lines = set(changed_lines[file])
        for variant in _VARIANTS:
            # Count how many candidate sites this variant has, then
            # produce one mutant per site that falls on a changed line.
            for occurrence in range(40):  # hard ceiling per variant/file
                mutator = _Mutator(occurrence, variant)
                try:
                    tree = mutator.visit(ast.parse(original_source))
                except (SyntaxError, RecursionError):
                    break
                if occurrence >= mutator.sites:
                    break  # this variant has no further site in this file
                if mutator.applied is None:
                    continue  # site exists but produced no usable mutation
                line, operator, description = mutator.applied
                if line not in wanted_lines:
                    continue
                try:
                    ast.fix_missing_locations(tree)
                    mutated_source = ast.unparse(tree)
                except (AttributeError, ValueError, RecursionError):
                    continue
                if mutated_source == ast.unparse(baseline_tree):
                    continue  # no observable change

                counter += 1
                status_hint_uncovered = (
                    covered_lines is not None and line not in covered_lines.get(file, set())
                )
                specs.append(
                    MutantSpec(
                        mutant_id=f"M{counter:03d}",
                        file=file,
                        line=line,
                        operator=operator + ("|uncovered" if status_hint_uncovered else ""),
                        description=description,
                        original_source=_line_text(original_source, line),
                        mutated_source=mutated_source,
                    )
                )
    # Prefer covered mutants (they carry real information) and spread
    # across files/operators rather than exhausting one operator first.
    specs.sort(key=lambda s: ("|uncovered" in s.operator, s.file, s.line))
    return specs[:max_mutants]


def _line_text(source: str, line: int) -> str:
    lines = source.splitlines()
    return lines[line - 1].strip()[:300] if 0 < line <= len(lines) else ""


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------
def _prepare_mutation_workspace(workspace: Path, destination: Path) -> Path:
    """Copy the validated workspace into a dedicated mutation workspace.

    Mutation never touches `workspace` itself (which is what gets
    committed) and never touches the user's original repository.
    """
    if destination.exists():
        shutil.rmtree(destination, ignore_errors=True)
    # `__pycache__`/`*.pyc` are excluded deliberately: a stale cached
    # bytecode file can shadow a mutated source (see the note on
    # PYTHONDONTWRITEBYTECODE below), which would turn a mutant that was
    # never executed into a false SURVIVED verdict.
    shutil.copytree(
        workspace,
        destination,
        ignore=shutil.ignore_patterns("node_modules", "__pycache__", ".venv", "venv", "*.pyc", ".git", ".i2d"),
    )
    return destination


def run(
    workspace: Path,
    changed_lines: dict[str, list[int]],
    *,
    mutation_workspace: Path,
    test_command: str = "",
    covered_lines: dict[str, set[int]] | None = None,
    max_mutants: int = DEFAULT_MAX_MUTANTS,
    total_budget_seconds: int = DEFAULT_TOTAL_BUDGET_SECONDS,
    per_mutant_timeout: int = DEFAULT_PER_MUTANT_TIMEOUT,
) -> MutationReport:
    """Run mutation testing, returning a report with per-mutant verdicts."""
    started = time.monotonic()
    python_changes = {f: lines for f, lines in changed_lines.items() if f.endswith(".py")}
    if not python_changes:
        return MutationReport(
            status=ExecutionStatus.SKIPPED.value,
            skip_reason="This change touches no Python source lines, so there is nothing to mutate.",
        )

    specs = generate_mutants(workspace, python_changes, covered_lines=covered_lines, max_mutants=max_mutants)
    if not specs:
        return MutationReport(
            status=ExecutionStatus.SKIPPED.value,
            target_files=sorted(python_changes),
            skip_reason=(
                "No mutable construct was found on the changed lines (the change contains no comparison, "
                "boundary, boolean, arithmetic, validation or return statement to mutate)."
            ),
        )

    mutation_root = _prepare_mutation_workspace(workspace, mutation_workspace)
    report = MutationReport(
        status=ExecutionStatus.RUNNING.value,
        target_files=sorted({s.file for s in specs}),
        test_command=test_command,
        workspace_path=str(mutation_root),
    )

    originals: dict[str, str] = {}
    for spec in specs:
        if time.monotonic() - started > total_budget_seconds:
            report.skip_reason = (
                f"Mutation budget of {total_budget_seconds}s was reached after {len(report.results)} of "
                f"{len(specs)} planned mutants; the score covers only the mutants that ran."
            )
            break

        target = mutation_root / spec.file
        if spec.file not in originals:
            try:
                originals[spec.file] = target.read_text(encoding="utf-8")
            except OSError:
                continue

        if "|uncovered" in spec.operator:
            report.results.append(MutantResult(spec=spec, status=MutantStatus.NOT_COVERED.value))
            continue

        try:
            compile(spec.mutated_source, str(target), "exec")
        except (SyntaxError, ValueError):
            report.results.append(MutantResult(spec=spec, status=MutantStatus.NOT_VIABLE.value))
            continue

        mutant_started = time.monotonic()
        target.write_text(spec.mutated_source, encoding="utf-8")
        try:
            # `-x` stops at the first failure: a single failing test is
            # enough to call the mutant killed, and it keeps the run fast.
            #
            # PYTHONDONTWRITEBYTECODE is essential, not an optimisation.
            # CPython validates a cached .pyc against the source's size
            # and its mtime *in whole seconds*. Mutants are written to the
            # same path within the same second, and an operator swap such
            # as `a * b` -> `a / b` leaves the file byte-for-byte the same
            # length — so the stale .pyc looks valid, the mutated source
            # is never executed, the suite passes, and the mutant is
            # wrongly reported as SURVIVED. Disabling the cache keeps every
            # verdict a real measurement of the mutated code.
            result = run_tests(
                mutation_root,
                test_command,
                tag=f"mut-{spec.mutant_id}",
                timeout=per_mutant_timeout,
                extra_args="-x",
                extra_env={"PYTHONDONTWRITEBYTECODE": "1"},
            )
        finally:
            target.write_text(originals[spec.file], encoding="utf-8")

        duration_ms = int((time.monotonic() - mutant_started) * 1000)
        if result.status == ExecutionStatus.TIMED_OUT.value:
            status = MutantStatus.TIMED_OUT.value
        elif result.status == ExecutionStatus.ERROR.value:
            status = MutantStatus.NOT_VIABLE.value
        elif result.status == ExecutionStatus.PASSED.value:
            status = MutantStatus.SURVIVED.value
        else:
            status = MutantStatus.KILLED.value

        report.results.append(
            MutantResult(
                spec=spec,
                status=status,
                killed_by=[c.nodeid for c in result.failed_cases][:5],
                duration_ms=duration_ms,
            )
        )

    report.duration_ms = int((time.monotonic() - started) * 1000)
    report.status = ExecutionStatus.PASSED.value if report.results else ExecutionStatus.SKIPPED.value
    shutil.rmtree(mutation_root, ignore_errors=True)
    return report
