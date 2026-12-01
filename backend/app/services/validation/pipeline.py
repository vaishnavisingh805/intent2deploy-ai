"""Configurable validation / CI pipeline (master spec §16; CI/CD phase):

1. Dependency installation (verified, not assumed)
2. Syntax/compile check
3. Lint
4. Type checking
5. Unit tests
6. Integration tests (if available/configured)
7. Build (if a build command is configured)
8. Optional security/static checks
   (+ production verification: the built app is started the way it ships
   and tested live — see app/services/validation/production.py)
9. (Final regression validation is just re-running the same pipeline
   after a repair — see app/services/validation/repair.py)
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.config import settings
from app.services.validation.sandbox import CommandResult, run_command, workspace_path


@dataclass
class StageResult:
    stage: str
    result: CommandResult


def _default_test_command(workspace_root: str) -> str:
    return "python3 -m pytest -q"


def _skipped(command: str, reason: str) -> CommandResult:
    return CommandResult(command=command, exit_code=None, stdout=reason, stderr="", duration_ms=0, skipped=True)


def _dependency_install_stage(workspace: Path) -> CommandResult | None:
    """Verify the target repository's own declared dependencies.

    Node dependencies are workspace-local (`node_modules` lives inside
    this one-off copy of the repository), so a real `npm ci`/`npm
    install` is run for real — it cannot affect any other workflow.

    Python dependencies are NOT workspace-local here: there is no
    per-workflow virtualenv, only this backend's own interpreter
    (`validation/sandbox.py` always resolves "python3" to
    `sys.executable`). A real `pip install` would mutate a Python
    environment every concurrent and future workflow also runs in —
    exactly the shared-state corruption Part 9 asks to avoid. So Python
    dependencies are verified with `pip install --dry-run`: a real
    command, with real dependency resolution and a real exit code, that
    reports whether the declared requirements ARE satisfiable without
    installing anything.
    """
    if (workspace / "package.json").is_file():
        cmd = "npm ci" if (workspace / "package-lock.json").is_file() else "npm install"
        return run_command(workspace, cmd)
    if (workspace / "requirements.txt").is_file():
        return run_command(workspace, "pip install --dry-run -r requirements.txt")
    return None  # no recognised manifest: reported as SKIPPED by the caller


def _type_check_stage(workspace: Path, changed_python_files: list[str]) -> CommandResult | None:
    """Static type checking of the changed Python files, where any exist.

    Advisory, not gating (see `overall_status`): a repository with no
    type annotations will legitimately report many mypy findings, and
    treating those as a hard failure would make type checking punitive
    rather than informative for most target repositories. The same
    treatment Ruff's lint stage already gets.
    """
    py_files = [f for f in changed_python_files if f.endswith(".py")]
    if not py_files:
        return None
    return run_command(workspace, "mypy --ignore-missing-imports --no-error-summary " + " ".join(py_files))


def run_pipeline(
    workflow_id: str,
    changed_python_files: list[str],
    test_command: str = "",
    build_command: str = "",
    lint_enabled: bool = True,
    security_check_enabled: bool = True,
) -> list[StageResult]:
    workspace = workspace_path(workflow_id)
    stages: list[StageResult] = []

    # 0. Dependency installation — verified, not assumed. See
    # `_dependency_install_stage` for why Python dependencies are
    # verified with `pip install --dry-run` rather than actually
    # installed into this (shared) interpreter.
    dep_result = _dependency_install_stage(workspace)
    stages.append(
        StageResult(stage="dependency_install", result=dep_result)
        if dep_result is not None
        else StageResult(stage="dependency_install", result=_skipped("", "No requirements.txt or package.json found."))
    )

    # 1. Syntax/compile check (Python files only; documented limitation for
    # other languages).
    for f in changed_python_files:
        if f.endswith(".py"):
            res = run_command(workspace, f"python3 -m py_compile {f}")
            stages.append(StageResult(stage="syntax", result=res))
            if res.status != "passed":
                # Stop early: nothing downstream can meaningfully run.
                return stages

    # 2. Lint
    if lint_enabled:
        res = run_command(workspace, "ruff check .")
        stages.append(StageResult(stage="lint", result=res))

    # 2b. Type checking — advisory (see `_type_check_stage`), only for the
    # Python files this change actually touched.
    type_result = _type_check_stage(workspace, changed_python_files)
    stages.append(
        StageResult(stage="type_check", result=type_result)
        if type_result is not None
        else StageResult(stage="type_check", result=_skipped("", "No changed Python files to type-check."))
    )

    # 3. Unit tests
    cmd = test_command.strip() or _default_test_command(str(workspace))
    res = run_command(workspace, cmd)
    stages.append(StageResult(stage="unit_tests", result=res))

    # 4. Integration tests: this demo project does not separate
    # integration tests from the unit test run; documented as a
    # configuration option (a distinct `INTEGRATION_TEST_COMMAND` would
    # be added here if the target repository defines one).

    # 5. Build
    if build_command.strip():
        res = run_command(workspace, build_command.strip())
        stages.append(StageResult(stage="build", result=res))

    unit_tests_passed = res.status == "passed"

    # 5b. Container image build: every project ships a Dockerfile; build it
    # when a Docker engine is available, otherwise record why it was skipped
    # (CI builds it on GitHub either way).
    image = ""
    if settings.docker_validation and (workspace / "Dockerfile").is_file():
        from app.services.validation.sandbox import docker_available

        tag = "i2d-validate-" + "".join(ch for ch in workflow_id.lower() if ch.isalnum())[:24]
        available, detail = docker_available()
        if available:
            res = run_command(workspace, f"docker build -t {tag} .", timeout=settings.docker_build_timeout_seconds)
            image = tag if res.status == "passed" else ""
        else:
            res = CommandResult(command=f"docker build -t {tag} .", exit_code=None,
                                stdout=f"Skipped: {detail} The image is built by CI on GitHub.", stderr="",
                                duration_ms=0, skipped=True)
        stages.append(StageResult(stage="docker_build", result=res))

        # 5c. Artifact verification: re-inspect the image that was just
        # built (never the build log's say-so) and capture its real
        # content digest, so the artifact record this produces (see
        # app.services.orchestrator._persist_build_artifact) reflects
        # something actually re-queried from Docker, not the build
        # command's exit code alone.
        if image:
            inspect_res = run_command(workspace, f"docker inspect --format={{{{.Id}}}} {image}")
        else:
            inspect_res = _skipped(
                f"docker inspect --format={{{{.Id}}}} {tag}",
                "No image was built, so there is nothing to verify." if available else detail,
            )
        stages.append(StageResult(stage="artifact_verification", result=inspect_res))

    # 5d. Production verification: boot the app the way it ships (its image
    # when built, else its production server command) and test it live.
    if settings.production_validation:
        from app.services.validation import production

        reason = "" if unit_tests_passed else "Unit tests failed; the running service is tested once they pass."
        for stage, result in production.run(workspace, image=image, skip_reason=reason):
            stages.append(StageResult(stage=stage, result=result))

    # 6. Optional security/static checks (Ruff's flake8-bandit-derived "S"
    # rule set - a real static check, not a simulated one).
    if security_check_enabled:
        res = run_command(workspace, "ruff check --select S .")
        stages.append(StageResult(stage="security", result=res))

    return stages


def overall_status(stages: list[StageResult]) -> str:
    if not stages:
        return "error"
    # type_check is deliberately excluded (advisory — see
    # `_type_check_stage`), matching how `lint`/`security` already behave.
    gating = ("dependency_install", "syntax", "unit_tests", "docker_build", "artifact_verification")
    if all(s.result.status in ("passed", "skipped") for s in stages if s.stage in gating or s.stage.startswith("prod_")):
        return "passed"
    return "failed"
