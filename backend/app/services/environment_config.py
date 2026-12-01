"""Environment configuration validation (CI/CD Phase 3).

Before this module, each subsystem checked its own prerequisite lazily —
`AnthropicProvider` already refuses to start with no API key,
`github_ops.is_configured()` already checks for a token, `preview.py`
already falls back to uvicorn when Docker is unreachable. Those checks
are correct, but scattered: there was nowhere to ask, up front and for
one named target environment, "is this environment actually ready to
use, and if not, exactly why".

This module answers that question without performing any side effect of
its own — it only reads configuration and probes read-only facts
(whether a directory is writable, whether the Docker daemon answers),
never starts a workflow, never calls an LLM, never deploys anything.

Three outcomes, matching `ConfigValidationStatus`:

  READY           every setting this environment needs is present and
                   sane
  BLOCKED          a setting is present but unsafe (e.g. environment is
                   production) — this can never be fixed by configuration
  NOT_CONFIGURED   a setting this environment needs is simply absent
                   (e.g. no GitHub token) — fixable by configuring it

A production configuration is never allowed to silently fall back to a
mock/local value: if LLM_MODE=live, the configured provider's own key
must be present, or this reports NOT_CONFIGURED rather than letting a
workflow start and fail deep inside its first LLM call.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import settings
from app.models.enums import ConfigValidationStatus, Environment


@dataclass
class CheckResult:
    name: str
    status: str  # one of ConfigValidationStatus
    detail: str


@dataclass
class EnvironmentConfigReport:
    environment: str
    status: str  # one of ConfigValidationStatus — the worst of its checks
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return self.status == ConfigValidationStatus.READY.value

    def reasons(self) -> list[str]:
        return [f"[{c.status}] {c.name}: {c.detail}" for c in self.checks if c.status != ConfigValidationStatus.READY.value]


def _worst(statuses: list[str]) -> str:
    """BLOCKED outranks NOT_CONFIGURED, which outranks READY — the same
    "critical failures are never hidden by good ones" rule every other
    gate in this platform already follows."""
    if ConfigValidationStatus.BLOCKED.value in statuses:
        return ConfigValidationStatus.BLOCKED.value
    if ConfigValidationStatus.NOT_CONFIGURED.value in statuses:
        return ConfigValidationStatus.NOT_CONFIGURED.value
    return ConfigValidationStatus.READY.value


def _check_workspace_writable() -> CheckResult:
    try:
        root = Path(settings.workspaces_dir)
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".i2d-config-check"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return CheckResult("workspace_writable", ConfigValidationStatus.READY.value, str(root))
    except OSError as exc:
        return CheckResult(
            "workspace_writable", ConfigValidationStatus.NOT_CONFIGURED.value, f"{settings.workspaces_dir}: {exc}"
        )


def _check_llm_provider() -> CheckResult:
    if settings.is_mock:
        return CheckResult(
            "llm_provider", ConfigValidationStatus.READY.value, "LLM_MODE=mock — deterministic, no credential needed."
        )
    provider = settings.llm_provider.lower()
    if provider == "anthropic" and not settings.anthropic_api_key:
        return CheckResult(
            "llm_provider",
            ConfigValidationStatus.NOT_CONFIGURED.value,
            "LLM_MODE=live with LLM_PROVIDER=anthropic, but ANTHROPIC_API_KEY is not set. "
            "This is never silently substituted with mock output.",
        )
    if provider == "openai" and not settings.openai_api_key:
        return CheckResult(
            "llm_provider",
            ConfigValidationStatus.NOT_CONFIGURED.value,
            "LLM_MODE=live with LLM_PROVIDER=openai, but OPENAI_API_KEY is not set.",
        )
    if provider not in ("anthropic", "openai", "local"):
        return CheckResult(
            "llm_provider", ConfigValidationStatus.NOT_CONFIGURED.value, f"Unknown LLM_PROVIDER '{settings.llm_provider}'."
        )
    return CheckResult("llm_provider", ConfigValidationStatus.READY.value, f"LLM_MODE=live, provider={provider}, key present.")


def _check_github() -> CheckResult:
    from app.services.github import github_ops

    if github_ops.is_configured():
        return CheckResult(
            "github", ConfigValidationStatus.READY.value, f"{settings.github_owner}/{settings.github_repo}"
        )
    return CheckResult(
        "github",
        ConfigValidationStatus.NOT_CONFIGURED.value,
        "GITHUB_TOKEN/GITHUB_OWNER/GITHUB_REPO are not all set — PR creation, CI status polling and preview "
        "announcement on GitHub are unavailable (local pipeline execution is unaffected).",
    )


def _check_docker() -> CheckResult:
    from app.services.validation.sandbox import docker_available

    available, detail = docker_available()
    # Informational, not blocking: every stage that uses Docker already
    # has a documented, honest skip path when it is unreachable.
    status = ConfigValidationStatus.READY.value if available else ConfigValidationStatus.NOT_CONFIGURED.value
    return CheckResult("docker", status, detail)


def _check_staging_branch() -> CheckResult:
    if settings.staging_branch.strip():
        return CheckResult("staging_branch", ConfigValidationStatus.READY.value, settings.staging_branch)
    return CheckResult(
        "staging_branch",
        ConfigValidationStatus.NOT_CONFIGURED.value,
        "STAGING_BRANCH is empty — feature PRs target main directly, with no staging/preview step.",
    )


#: Which checks matter for which target environment. An environment not
#: in this map (only PRODUCTION) is blocked unconditionally below.
_CHECKS_BY_ENVIRONMENT: dict[str, list] = {
    Environment.LOCAL.value: [_check_workspace_writable, _check_llm_provider],
    Environment.SANDBOX.value: [_check_workspace_writable, _check_llm_provider],
    Environment.TEST.value: [_check_workspace_writable, _check_llm_provider],
    Environment.CI.value: [_check_workspace_writable, _check_llm_provider, _check_docker],
    Environment.STAGING.value: [_check_workspace_writable, _check_llm_provider, _check_github, _check_staging_branch, _check_docker],
    Environment.PREVIEW.value: [_check_workspace_writable, _check_github, _check_staging_branch, _check_docker],
    Environment.PRODUCTION_SIMULATION.value: [_check_workspace_writable, _check_llm_provider, _check_docker],
}


def validate(environment: str) -> EnvironmentConfigReport:
    """Validate configuration for one named target environment.

    Read-only: no workflow is started, no credential is used to make a
    real call, nothing is deployed. `environment` is matched against
    `Environment` values; an unrecognised value is reported the same way
    an unconfigured one is, rather than raising.
    """
    if environment == Environment.PRODUCTION.value:
        # Unconditional: production is never READY through this path,
        # regardless of how complete the configuration is, mirroring
        # Guardrail 02 and chaos.safety's unconditional production
        # exclusion elsewhere in this platform.
        return EnvironmentConfigReport(
            environment=environment,
            status=ConfigValidationStatus.BLOCKED.value,
            checks=[
                CheckResult(
                    "production_target",
                    ConfigValidationStatus.BLOCKED.value,
                    "Production is never a validated target through this service — it is unconditionally blocked, "
                    "not configuration-dependent.",
                )
            ],
        )

    checks_fns = _CHECKS_BY_ENVIRONMENT.get(environment)
    if checks_fns is None:
        return EnvironmentConfigReport(
            environment=environment,
            status=ConfigValidationStatus.NOT_CONFIGURED.value,
            checks=[
                CheckResult(
                    "unknown_environment",
                    ConfigValidationStatus.NOT_CONFIGURED.value,
                    f"'{environment}' is not a recognised environment.",
                )
            ],
        )

    checks = [fn() for fn in checks_fns]
    return EnvironmentConfigReport(environment=environment, status=_worst([c.status for c in checks]), checks=checks)


def validate_all() -> dict[str, EnvironmentConfigReport]:
    """Validate every non-production environment, for an at-a-glance view."""
    return {env.value: validate(env.value) for env in Environment if env != Environment.PRODUCTION}
