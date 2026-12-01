"""Real test execution, parsed per test case.

The rest of the platform previously learned only one thing from a test
run: the process exit code. That is not enough to tell a regression from
a pre-existing failure, to trace a requirement to the test that covers
it, or to say which test killed a mutant. So every run here is executed
with `--junit-xml` and parsed into individual test cases.

When the configured test command is not pytest (so no JUnit report is
produced), `junit_available` is False and the run reports only what was
genuinely observed — the exit code — instead of inventing per-test
results.
"""
from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import settings
from app.models.enums import ExecutionStatus, TestOutcome
from app.services.validation.sandbox import CommandResult, run_command

#: Artifacts this module writes go in one directory inside the workspace,
#: so they are easy to exclude from commits and easy to clean up.
ARTIFACT_DIR = ".i2d"

DEFAULT_TEST_COMMAND = "python3 -m pytest -q"


@dataclass
class TestCaseResult:
    nodeid: str
    file: str
    name: str
    outcome: str  # one of TestOutcome
    duration_ms: int = 0
    message: str = ""

    @property
    def failed(self) -> bool:
        return self.outcome in (TestOutcome.FAILED.value, TestOutcome.ERROR.value)


@dataclass
class TestRunResult:
    status: str  # one of ExecutionStatus
    command: str
    exit_code: int | None
    cases: list[TestCaseResult] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    junit_available: bool = False
    note: str = ""

    @property
    def passed(self) -> bool:
        return self.status == ExecutionStatus.PASSED.value

    @property
    def failed_cases(self) -> list[TestCaseResult]:
        return [c for c in self.cases if c.failed]

    def by_nodeid(self) -> dict[str, TestCaseResult]:
        return {c.nodeid: c for c in self.cases}


def _is_pytest_command(command: str) -> bool:
    """Whether `--junit-xml` can be appended to this command.

    Only a pytest invocation accepts it; appending it to `npm test` or a
    custom script would make the command fail outright.
    """
    parts = command.split()
    return "pytest" in parts or ("-m" in parts and "pytest" in parts)


def _status_from(result: CommandResult, cases: list[TestCaseResult]) -> str:
    """Map a command result onto an ExecutionStatus.

    `CommandResult.status` collapses a timeout into "failed" and a
    rejected/missing command into "error"; both of those are distinct
    outcomes here because a timeout produced no verdict at all.
    """
    if result.skipped:
        return ExecutionStatus.SKIPPED.value
    if result.rejected_reason:
        return ExecutionStatus.ERROR.value
    if result.timed_out:
        return ExecutionStatus.TIMED_OUT.value
    if result.exit_code == 0:
        return ExecutionStatus.PASSED.value
    # pytest exit code 5 means "no tests collected": nothing ran, so there
    # is no verdict — reporting FAILED here would be wrong, and reporting
    # PASSED would be far worse.
    if result.exit_code == 5 and not cases:
        return ExecutionStatus.NOT_RUN.value
    # Exit code 2 means pytest was interrupted — in practice an error while
    # COLLECTING a module, which aborts the entire session. None of the
    # repository's tests ran, so this is an ERROR (no verdict), not a test
    # failure. Treating it as FAILED would make every downstream metric
    # ("0 of 235 changed lines covered") look like a real measurement of
    # untested code, when in truth nothing was measured at all.
    if result.exit_code == 2:
        return ExecutionStatus.ERROR.value
    return ExecutionStatus.FAILED.value


def _file_from_classname(classname: str) -> str:
    """Reconstruct a test file path from a JUnit `classname`.

    Only the `xunit1` report family carries a `file` attribute; under
    `xunit2` the module path has to be recovered from the dotted
    classname, where trailing CamelCase components are test *classes*
    rather than directories (`tests.test_cart.TestDiscounts` is
    `tests/test_cart.py`).
    """
    parts = [p for p in classname.split(".") if p]
    while parts and parts[-1][:1].isupper():
        parts.pop()
    return "/".join(parts) + ".py" if parts else ""


def parse_junit(xml_path: Path) -> list[TestCaseResult]:
    """Parse a JUnit XML report into per-test results.

    Returns an empty list if the file is missing or malformed — callers
    then fall back to exit-code-only reporting rather than guessing.
    """
    try:
        tree = ET.parse(xml_path)
    except (OSError, ET.ParseError):
        return []

    cases: list[TestCaseResult] = []
    for element in tree.iter("testcase"):
        classname = element.get("classname") or ""
        name = element.get("name") or ""
        file_attr = element.get("file") or _file_from_classname(classname)
        # Reconstruct the canonical "path::test" node id so ids are
        # comparable across the baseline and post-change runs.
        nodeid = f"{file_attr}::{name}" if file_attr else name

        outcome = TestOutcome.PASSED.value
        message = ""
        for child in element:
            if child.tag == "failure":
                outcome = TestOutcome.FAILED.value
            elif child.tag == "error":
                outcome = TestOutcome.ERROR.value
            elif child.tag == "skipped":
                outcome = TestOutcome.SKIPPED.value
            else:
                continue
            message = (child.get("message") or (child.text or ""))[:2000]
            break

        try:
            duration_ms = int(float(element.get("time") or 0.0) * 1000)
        except ValueError:
            duration_ms = 0

        cases.append(
            TestCaseResult(
                nodeid=nodeid,
                file=file_attr,
                name=name,
                outcome=outcome,
                duration_ms=duration_ms,
                message=message,
            )
        )
    return cases


def run_tests(
    workspace: Path,
    test_command: str = "",
    *,
    tag: str = "run",
    timeout: int | None = None,
    extra_args: str = "",
    extra_env: dict[str, str] | None = None,
) -> TestRunResult:
    """Execute the test suite in `workspace` and parse each test case.

    `tag` names this run's JUnit report so a baseline run and a
    post-change run in the same workspace do not overwrite each other.
    """
    command = (test_command or "").strip() or DEFAULT_TEST_COMMAND
    report_rel = f"{ARTIFACT_DIR}/junit-{tag}.xml"
    report_path = workspace / report_rel
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if report_path.exists():
        report_path.unlink()

    note = ""
    if _is_pytest_command(command):
        # xunit1 carries the `file` attribute, so node ids map to real files.
        full = f"{command} --junit-xml={report_rel} -o junit_family=xunit1 -p no:cacheprovider"
        if extra_args:
            full = f"{full} {extra_args}"
    else:
        full = command
        note = (
            f"The configured test command ({command!r}) is not a pytest invocation, so no per-test "
            "report is available; only its exit code was observed."
        )

    result = run_command(workspace, full, timeout=timeout, extra_env=extra_env)
    cases = parse_junit(report_path) if report_path.exists() else []
    status = _status_from(result, cases)

    if status == ExecutionStatus.ERROR.value and result.exit_code == 2:
        note = (
            "pytest could not collect the test suite, so none of the repository's tests ran. "
            "Nothing was measured for this run: coverage and mutation results are reported as unavailable "
            "rather than as zero."
        )
    elif _is_pytest_command(command) and not cases and status not in (
        ExecutionStatus.NOT_RUN.value,
        ExecutionStatus.ERROR.value,
        ExecutionStatus.TIMED_OUT.value,
        ExecutionStatus.SKIPPED.value,
    ):
        note = "pytest produced no JUnit report, so per-test results are unavailable for this run."

    return TestRunResult(
        status=status,
        command=full,
        exit_code=result.exit_code,
        cases=cases,
        stdout=result.stdout,
        stderr=result.stderr,
        duration_ms=result.duration_ms,
        junit_available=bool(cases),
        note=note,
    )


def run_tests_with_coverage(
    workspace: Path,
    test_command: str = "",
    *,
    tag: str = "cov",
    timeout: int | None = None,
) -> tuple[TestRunResult, Path | None]:
    """Run the suite under coverage.py, returning the run and the path to
    its JSON coverage report (None when coverage could not be measured).

    Branch coverage is enabled so the gate can report branch data rather
    than only statement data.
    """
    command = (test_command or "").strip() or DEFAULT_TEST_COMMAND
    if not _is_pytest_command(command):
        result = run_tests(workspace, command, tag=tag, timeout=timeout)
        result.note = (
            result.note or ""
        ) + " Coverage was not measured because the test command is not a pytest invocation."
        return result, None

    # `coverage run` replaces the leading interpreter invocation:
    #   python3 -m pytest -q   ->   python3 -m coverage run --branch -m pytest -q
    parts = command.split()
    try:
        module_flag = parts.index("-m")
        pytest_args = parts[module_flag + 2 :]
    except (ValueError, IndexError):
        pytest_args = [p for p in parts if p != "pytest"][1:] if len(parts) > 1 else []

    report_rel = f"{ARTIFACT_DIR}/junit-{tag}.xml"
    report_path = workspace / report_rel
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if report_path.exists():
        report_path.unlink()

    data_file = f"{ARTIFACT_DIR}/.coverage-{tag}"
    run_cmd = (
        f"python3 -m coverage run --branch --data-file={data_file} -m pytest "
        f"{' '.join(pytest_args)} --junit-xml={report_rel} -o junit_family=xunit1 -p no:cacheprovider"
    ).strip()

    result = run_command(workspace, run_cmd, timeout=timeout)
    cases = parse_junit(report_path) if report_path.exists() else []
    run_result = TestRunResult(
        status=_status_from(result, cases),
        command=run_cmd,
        exit_code=result.exit_code,
        cases=cases,
        stdout=result.stdout,
        stderr=result.stderr,
        duration_ms=result.duration_ms,
        junit_available=bool(cases),
    )

    json_rel = f"{ARTIFACT_DIR}/coverage-{tag}.json"
    export = run_command(
        workspace,
        f"python3 -m coverage json --data-file={data_file} -o {json_rel}",
        timeout=timeout,
    )
    json_path = workspace / json_rel
    if export.exit_code != 0 or not json_path.is_file():
        run_result.note = (
            "Tests ran, but coverage.py could not produce a report "
            f"({(export.stderr or export.stdout or 'no output').strip()[:200]}); "
            "changed-line coverage is reported as unavailable rather than 0%."
        )
        return run_result, None
    return run_result, json_path


def cleanup_artifacts(workspace: Path) -> None:
    """Remove this module's artifacts from the workspace.

    Called before committing so coverage data and JUnit reports are never
    part of a proposed change.
    """
    target = workspace / ARTIFACT_DIR
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)


def default_timeout() -> int:
    return settings.command_timeout_seconds
