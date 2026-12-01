"""Environment configuration validation (Part 3).

Every assertion here is against the service's real, read-only checks —
nothing is faked except the one thing genuinely outside this process's
control (whether a Docker daemon happens to be running).
"""
from __future__ import annotations

from app.models.enums import ConfigValidationStatus, Environment
from app.services import environment_config as ec


def test_mock_mode_is_ready_with_no_credentials_at_all(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_mode", "mock")
    report = ec.validate(Environment.SANDBOX.value)
    assert report.status == ConfigValidationStatus.READY.value
    assert report.ready is True


def test_live_mode_without_an_api_key_is_not_configured_never_silently_mocked(monkeypatch):
    """The central claim of Phase 3: production/live configuration must
    never silently fall back to mock output."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_mode", "live")
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    report = ec.validate(Environment.SANDBOX.value)
    assert report.status == ConfigValidationStatus.NOT_CONFIGURED.value
    assert any("ANTHROPIC_API_KEY" in r for r in report.reasons())


def test_live_mode_with_a_key_present_is_ready(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_mode", "live")
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-fake-for-config-check-only")
    report = ec.validate(Environment.SANDBOX.value)
    assert report.status == ConfigValidationStatus.READY.value


def test_an_unknown_provider_name_is_not_configured(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_mode", "live")
    monkeypatch.setattr(settings, "llm_provider", "not-a-real-provider")
    report = ec.validate(Environment.SANDBOX.value)
    assert report.status == ConfigValidationStatus.NOT_CONFIGURED.value


def test_production_is_unconditionally_blocked_regardless_of_configuration(monkeypatch):
    """Even a fully-configured, live, credentialed setup must never make
    production READY through this service."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_mode", "live")
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-fake")
    monkeypatch.setattr(settings, "github_token", "ghp_fake")
    monkeypatch.setattr(settings, "github_owner", "acme")
    monkeypatch.setattr(settings, "github_repo", "demo")
    report = ec.validate(Environment.PRODUCTION.value)
    assert report.status == ConfigValidationStatus.BLOCKED.value
    assert report.ready is False


def test_github_not_configured_is_reported_but_does_not_block_staging(monkeypatch):
    """Missing GitHub credentials make GitHub-dependent features
    unavailable (NOT_CONFIGURED), which is a lesser severity than BLOCKED
    — local pipeline execution is unaffected."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "github_token", "")
    monkeypatch.setattr(settings, "github_owner", "")
    monkeypatch.setattr(settings, "github_repo", "")
    report = ec.validate(Environment.STAGING.value)
    assert report.status != ConfigValidationStatus.BLOCKED.value
    assert any("github" in r.lower() for r in report.reasons())


def test_an_unrecognised_environment_name_is_not_configured_not_an_exception():
    report = ec.validate("not-a-real-environment")
    assert report.status == ConfigValidationStatus.NOT_CONFIGURED.value


def test_validate_all_covers_every_environment_except_production():
    reports = ec.validate_all()
    assert Environment.PRODUCTION.value not in reports
    assert set(reports) == {e.value for e in Environment if e != Environment.PRODUCTION}


def test_workspace_writability_is_a_real_filesystem_check(tmp_path, monkeypatch):
    from app.core.config import settings

    unwritable = tmp_path / "ro"
    unwritable.mkdir()
    unwritable.chmod(0o400)
    monkeypatch.setattr(settings, "workspaces_dir", str(unwritable / "workspaces"))
    try:
        report = ec.validate(Environment.SANDBOX.value)
        workspace_check = next(c for c in report.checks if c.name == "workspace_writable")
        assert workspace_check.status == ConfigValidationStatus.NOT_CONFIGURED.value
    finally:
        unwritable.chmod(0o700)  # restore so tmp_path cleanup can remove it
