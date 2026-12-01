"""Safety envelope for chaos experiments (Part 5.3).

Chaos engineering means deliberately breaking something. That is only
acceptable inside a boundary that is checked before anything is broken,
so every experiment passes through `authorize()` first and is refused
with a reason if it falls outside.

The boundary:

* **Environment allowlist.** Production is not on it and cannot be put on
  it by configuration alone — `Environment.PRODUCTION` is rejected
  explicitly, after the allowlist check, so a mis-set env var cannot
  enable production chaos.
* **Loopback only.** The target must be a process this platform started
  on 127.0.0.1. No experiment ever reaches another host.
* **Bounded blast radius.** Duration, concurrency and request count are
  clamped to configured ceilings, and the clamp is recorded.
* **Human approval** for high-risk faults (killing a process, resource
  pressure).
* **Kill switch.** `CHAOS_ENABLED=false` refuses everything.
* **Guaranteed cleanup.** The runner always stops and removes the
  process it started, and verifies recovery afterwards.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from urllib.parse import urlparse

from app.core.config import settings
from app.models.enums import Environment

#: Faults that can leave the target unusable if something goes wrong, and
#: therefore need an explicit human decision before they run.
HIGH_RISK_FAULTS = {"process_kill", "resource_pressure"}

#: Hosts an experiment may target. Deliberately only loopback.
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}


class ChaosRefused(Exception):
    """Raised when an experiment falls outside the safety envelope."""


@dataclass
class SafetyEnvelope:
    """The limits actually applied to one run, after clamping."""

    environment: str
    duration_seconds: float
    concurrency: int
    requests_per_phase: int
    recovery_timeout_seconds: float
    blast_radius: str
    constraints: list[str] = field(default_factory=list)
    requires_approval: bool = False
    clamped: list[str] = field(default_factory=list)


def allowed_environments() -> set[str]:
    """Environments configured as permissible, minus production.

    Production is subtracted here rather than merely omitted from the
    default, so adding it to CHAOS_ALLOWED_ENVIRONMENTS has no effect.
    """
    configured = {e.strip().lower() for e in settings.chaos_allowed_environments.split(",") if e.strip()}
    return configured - {Environment.PRODUCTION.value}


def _check_target(target_url: str) -> None:
    parsed = urlparse(target_url)
    host = parsed.hostname or ""
    if host in _ALLOWED_HOSTS:
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise ChaosRefused(
        f"Refused: the chaos target must be a local process on 127.0.0.1, but the target was {host or target_url!r}. "
        "Experiments never reach another host."
    )


def authorize(
    *,
    fault_type: str,
    environment: str,
    target_url: str,
    requested_duration_seconds: float,
    requested_concurrency: int,
    requested_requests_per_phase: int,
    approved: bool = False,
) -> SafetyEnvelope:
    """Check an experiment against the safety envelope and clamp it.

    Raises `ChaosRefused` when the experiment must not run at all.
    Returns the envelope that will actually be applied otherwise.
    """
    if not settings.chaos_enabled:
        raise ChaosRefused("Refused: chaos experiments are disabled (CHAOS_ENABLED=false).")

    normalized = (environment or "").strip().lower()
    if normalized == Environment.PRODUCTION.value:
        raise ChaosRefused(
            "Refused: chaos experiments are never run against production. This is not configurable."
        )
    permitted = allowed_environments()
    if normalized not in permitted:
        raise ChaosRefused(
            f"Refused: environment {environment!r} is not in the chaos allowlist ({', '.join(sorted(permitted))})."
        )

    _check_target(target_url)

    clamped: list[str] = []

    duration = float(requested_duration_seconds)
    if duration > settings.chaos_max_duration_seconds:
        clamped.append(
            f"duration {duration:.0f}s reduced to the {settings.chaos_max_duration_seconds:.0f}s ceiling"
        )
        duration = settings.chaos_max_duration_seconds
    if duration <= 0:
        raise ChaosRefused("Refused: an experiment needs a positive duration.")

    concurrency = int(requested_concurrency)
    if concurrency > settings.chaos_max_concurrency:
        clamped.append(f"concurrency {concurrency} reduced to the {settings.chaos_max_concurrency} ceiling")
        concurrency = settings.chaos_max_concurrency
    concurrency = max(1, concurrency)

    requests_per_phase = int(requested_requests_per_phase)
    if requests_per_phase > settings.chaos_max_requests:
        clamped.append(f"requests {requests_per_phase} reduced to the {settings.chaos_max_requests} ceiling")
        requests_per_phase = settings.chaos_max_requests
    requests_per_phase = max(1, requests_per_phase)

    requires_approval = fault_type in HIGH_RISK_FAULTS and settings.chaos_require_approval_for_high_risk
    if requires_approval and not approved:
        raise ChaosRefused(
            f"Refused: the {fault_type!r} fault is high risk and needs explicit human approval before it runs."
        )

    return SafetyEnvelope(
        environment=normalized,
        duration_seconds=duration,
        concurrency=concurrency,
        requests_per_phase=requests_per_phase,
        recovery_timeout_seconds=settings.chaos_recovery_timeout_seconds,
        blast_radius=(
            "One copy of the service under test, started by this platform on 127.0.0.1 inside the workflow's "
            "isolated workspace. No shared infrastructure, no other host, no user data."
        ),
        constraints=[
            f"environment must be one of: {', '.join(sorted(permitted))} (production excluded unconditionally)",
            "target must be a loopback address",
            f"duration <= {settings.chaos_max_duration_seconds:.0f}s",
            f"concurrency <= {settings.chaos_max_concurrency}",
            f"requests per phase <= {settings.chaos_max_requests}",
            f"recovery must complete within {settings.chaos_recovery_timeout_seconds:.0f}s or the run is ABORTED",
            "the process started for the experiment is always stopped and removed afterwards",
        ],
        requires_approval=requires_approval,
        clamped=clamped,
    )
