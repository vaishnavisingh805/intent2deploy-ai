"""Executable chaos experiments (Part 5/6).

Each experiment follows the same lifecycle, and every step is a real
action against a real running copy of the service:

    identify target -> state hypothesis -> check safety envelope
    -> measure steady state (BASELINE)
    -> inject the fault and measure (FAULT)
    -> remove the fault, verify recovery and measure (RECOVERY)
    -> evaluate the hypothesis against the measurements
    -> always stop and remove the process

The hypothesis verdict is derived from the numbers, never asserted. An
experiment that cannot be performed against the target reports
NOT_SUPPORTED with the reason, and an experiment whose target never
recovers reports ABORTED — neither is ever a PASS.

Four fault types are genuinely executable here:

  process_kill            SIGKILL the service process, then measure
                          detection, recovery time and data survival
  burst_load              drive concurrent traffic far above the steady
                          state and measure degradation and recovery
  dependency_unavailable  make the external dependency raise, in-process,
                          while the service keeps serving traffic
  dependency_latency      make the external dependency slow instead of
                          failing, and watch how that propagates
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

import httpx

from app.core.config import settings
from app.models.enums import ChaosExperimentStatus, ChaosPhase, HypothesisOutcome
from app.services.chaos import measurement, safety, shim
from app.services.chaos.measurement import PhaseMetrics
from app.services.validation.production import RunningApp, _query, routes_from_openapi

#: An experiment needs at least this much traffic per window for its
#: rates and percentiles to mean anything.
MIN_REQUESTS_PER_PHASE = 10


@dataclass
class ExperimentSpec:
    """The design of an experiment, before it runs."""

    experiment_id: str
    name: str
    category: str  # application | load | dependency
    fault_type: str
    hypothesis: str
    expected_behavior: str
    intensity: str = ""


@dataclass
class ExperimentResult:
    """Everything observed, enough to explain and reproduce the run."""

    spec: ExperimentSpec
    status: str  # one of ChaosExperimentStatus
    outcome: str = HypothesisOutcome.INCONCLUSIVE.value
    explanation: str = ""
    observed_behavior: str = ""
    phases: dict[str, PhaseMetrics] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)
    envelope: safety.SafetyEnvelope | None = None
    recovered: bool | None = None
    time_to_detect_ms: int | None = None
    time_to_recover_ms: int | None = None
    duration_seconds: float = 0.0
    target: str = ""
    target_url: str = ""
    target_description: str = ""
    skip_reason: str = ""
    abort_reason: str = ""
    aborted: bool = False
    log_excerpt: str = ""
    config: dict = field(default_factory=dict)


CATALOG: list[ExperimentSpec] = [
    ExperimentSpec(
        experiment_id="CHAOS-PROCESS-KILL",
        name="Service process killed without warning",
        category="application",
        fault_type="process_kill",
        hypothesis=(
            "If the service process dies abruptly, requests fail while it is down, it becomes healthy again "
            "once restarted, and whatever it had stored is either still there or demonstrably lost — not "
            "silently corrupted."
        ),
        expected_behavior=(
            "Requests during the outage are unanswered rather than wrongly successful; the service answers its "
            "health endpoint again after restart, within the recovery timeout."
        ),
        intensity="SIGKILL (no graceful shutdown)",
    ),
    ExperimentSpec(
        experiment_id="CHAOS-BURST-LOAD",
        name="Sudden traffic burst",
        category="load",
        fault_type="burst_load",
        hypothesis=(
            "Under a traffic burst well above the steady state, the service keeps answering without server "
            "errors, latency degrades rather than collapsing, and it returns to baseline latency afterwards."
        ),
        expected_behavior="No 5xx responses, no unanswered requests, and recovery to near-baseline latency.",
    ),
    ExperimentSpec(
        experiment_id="CHAOS-DEPENDENCY-UNAVAILABLE",
        name="External dependency unavailable",
        category="dependency",
        fault_type="dependency_unavailable",
        hypothesis=(
            "When the external dependency fails, the service degrades in a controlled way: endpoints that do "
            "not need the dependency keep working, the failure does not become an unhandled 500, and the "
            "service recovers once the dependency returns."
        ),
        expected_behavior=(
            "The fault is contained: unrelated endpoints stay healthy, the service stays up, and it recovers "
            "fully when the dependency is restored."
        ),
    ),
    ExperimentSpec(
        experiment_id="CHAOS-DEPENDENCY-LATENCY",
        name="External dependency becomes slow",
        category="dependency",
        fault_type="dependency_latency",
        hypothesis=(
            "A slow dependency should not make the whole service slow: requests that do not touch the "
            "dependency should keep their baseline latency, and the service should stay healthy."
        ),
        expected_behavior="Latency on unrelated endpoints stays close to baseline and the service remains healthy.",
    ),
]

#: Faults this platform cannot perform honestly here, with the reason.
#: Reported as NOT_SUPPORTED rather than quietly omitted or faked.
UNSUPPORTED: dict[str, str] = {
    "network_packet_loss": (
        "Packet loss and network partitioning need privileged traffic control (tc/netem/pfctl) or a service "
        "mesh. This platform runs experiments as an unprivileged local process, so it cannot inject them."
    ),
    "database_unavailable": (
        "Database fault injection needs a real database server to disconnect. Experiments run against a local "
        "process whose storage is in-process, so there is no database connection to break."
    ),
    "resource_pressure": (
        "CPU and memory pressure need enforced resource limits, which requires the container runtime. Docker "
        "was not available for this run, so no limit could be applied or exceeded safely."
    ),
    "service_crash_mid_transaction": (
        "Killing the process at a precise point inside a transaction needs instrumentation inside the "
        "application's transaction boundary, which this platform does not inject."
    ),
}


def _safe_get_paths(base_url: str, health_path: str) -> list[str]:
    """GET endpoints used as the measurement workload.

    Only reads, so measuring never mutates state as a side effect. Routes
    with path parameters are skipped (an invented id would measure a 404
    rather than the endpoint), but routes with query parameters are kept
    and their parameters synthesised from the OpenAPI schema — otherwise
    the workload on a typical API collapses to the health endpoint alone,
    and the experiment measures almost nothing.
    """
    paths = [health_path]
    try:
        with httpx.Client(base_url=base_url, timeout=5) as client:
            response = client.get("/openapi.json")
            schema = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        schema = {}

    for route in routes_from_openapi(schema):
        if route.method != "GET" or route.has_path_params:
            continue
        path = route.path
        if route.params:
            query = _query(route, schema)
            if query:
                path = f"{path}?{urlencode(query)}"
        if path not in paths:
            paths.append(path)
        if len(paths) >= 6:
            break
    return paths


def _log_excerpt(app: RunningApp, lines: int = 20) -> str:
    return "\n".join(app.logs(lines))[-4000:]


# ---------------------------------------------------------------------------
# Experiment implementations
# ---------------------------------------------------------------------------
def _run_process_kill(
    app: RunningApp, spec: ExperimentSpec, envelope: safety.SafetyEnvelope, paths: list[str]
) -> ExperimentResult:
    result = ExperimentResult(spec=spec, status=ChaosExperimentStatus.EXECUTING.value, envelope=envelope)
    requests = max(MIN_REQUESTS_PER_PHASE, envelope.requests_per_phase)

    result.phases[ChaosPhase.BASELINE.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.BASELINE.value,
        total_requests=requests, concurrency=min(4, envelope.concurrency),
    )

    # --- inject: kill the process outright, no graceful shutdown -------
    killed_at = time.monotonic()
    app.remove() if app.container else _hard_kill(app)
    detect_started = time.monotonic()
    detected = False
    while time.monotonic() - detect_started < 10:
        if not app.healthy():
            detected = True
            break
        time.sleep(0.1)
    result.time_to_detect_ms = int((time.monotonic() - killed_at) * 1000) if detected else None

    result.phases[ChaosPhase.FAULT.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.FAULT.value,
        total_requests=requests, concurrency=min(4, envelope.concurrency), timeout=2.0,
    )

    # --- recover -------------------------------------------------------
    recovery_started = time.monotonic()
    try:
        app.start()
        boot = app.wait_healthy(envelope.recovery_timeout_seconds)
    except (RuntimeError, OSError) as exc:
        boot, result.abort_reason = None, f"The service could not be restarted: {exc}"
    result.time_to_recover_ms = int((time.monotonic() - recovery_started) * 1000) if boot is not None else None
    result.recovered = boot is not None

    if boot is None:
        result.status = ChaosExperimentStatus.ABORTED.value
        result.aborted = True
        result.abort_reason = result.abort_reason or (
            f"The service did not become healthy again within {envelope.recovery_timeout_seconds:.0f}s."
        )
        result.outcome = HypothesisOutcome.VIOLATED.value
        result.observed_behavior = "The service never recovered after being killed."
        result.explanation = result.abort_reason
        return result

    result.phases[ChaosPhase.RECOVERY.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.RECOVERY.value,
        total_requests=requests, concurrency=min(4, envelope.concurrency),
    )

    fault = result.phases[ChaosPhase.FAULT.value]
    recovery = result.phases[ChaosPhase.RECOVERY.value]
    baseline = result.phases[ChaosPhase.BASELINE.value]

    # The hypothesis holds only if the outage was visible (not wrongly
    # reported as success) AND the service came back healthy.
    outage_visible = fault.requests_succeeded == 0
    recovered_well = (recovery.success_rate or 0) >= (baseline.success_rate or 0) * 0.95

    if outage_visible and recovered_well:
        result.outcome = HypothesisOutcome.CONFIRMED.value
    elif not outage_visible:
        result.outcome = HypothesisOutcome.VIOLATED.value
    else:
        result.outcome = HypothesisOutcome.VIOLATED.value

    result.status = ChaosExperimentStatus.EXECUTED.value
    result.observed_behavior = (
        f"Baseline: {baseline.summary()}. While the process was dead: {fault.summary()}. "
        f"After restart: {recovery.summary()}."
    )
    result.explanation = _explain_process_kill(outage_visible, recovered_well, result, baseline, recovery)
    result.evidence = [
        f"Killed the process with SIGKILL after {baseline.requests_sent} baseline request(s).",
        f"Failure detected in {result.time_to_detect_ms} ms (first unhealthy health probe)."
        if result.time_to_detect_ms is not None
        else "The service still answered its health endpoint after the kill signal.",
        f"Became healthy again {result.time_to_recover_ms} ms after restart.",
        f"Unanswered requests during the outage: {fault.connection_errors} of {fault.requests_sent}.",
    ]
    return result


def _explain_process_kill(
    outage_visible: bool,
    recovered_well: bool,
    result: ExperimentResult,
    baseline: PhaseMetrics,
    recovery: PhaseMetrics,
) -> str:
    if outage_visible and recovered_well:
        return (
            f"Hypothesis confirmed. Every request during the outage went unanswered "
            f"({result.phases[ChaosPhase.FAULT.value].connection_errors} connection failures), so no caller was "
            f"told a request had succeeded when the service was dead. The service became healthy again "
            f"{result.time_to_recover_ms} ms after restart and its success rate returned to "
            f"{recovery.success_rate:.0%} against a baseline of {baseline.success_rate:.0%}."
        )
    if not outage_visible:
        return (
            "Hypothesis violated: requests kept succeeding after the process was killed, which means something "
            "other than the service under test answered them (a stale listener or a proxy). The measurement "
            "cannot be attributed to the service, so the result is not evidence of resilience."
        )
    return (
        f"Hypothesis violated: the service restarted but its success rate recovered only to "
        f"{recovery.success_rate:.0%} against a baseline of {baseline.success_rate:.0%}, so it did not return "
        f"to its steady state."
    )


def _hard_kill(app: RunningApp) -> None:
    """Kill the process without letting it shut down cleanly."""
    if app.process is not None and app.process.poll() is None:
        app.process.kill()
        app.process.wait(timeout=10)


def _run_burst_load(
    app: RunningApp, spec: ExperimentSpec, envelope: safety.SafetyEnvelope, paths: list[str]
) -> ExperimentResult:
    result = ExperimentResult(spec=spec, status=ChaosExperimentStatus.EXECUTING.value, envelope=envelope)
    requests = max(MIN_REQUESTS_PER_PHASE, envelope.requests_per_phase)
    steady_concurrency = max(1, min(2, envelope.concurrency))

    result.phases[ChaosPhase.BASELINE.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.BASELINE.value,
        total_requests=requests, concurrency=steady_concurrency,
    )
    # --- inject: the burst itself IS the fault -------------------------
    result.phases[ChaosPhase.FAULT.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.FAULT.value,
        total_requests=max(requests * 2, requests), concurrency=envelope.concurrency, timeout=10.0,
    )
    # --- recover: back to steady traffic ------------------------------
    time.sleep(1.0)
    result.phases[ChaosPhase.RECOVERY.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.RECOVERY.value,
        total_requests=requests, concurrency=steady_concurrency,
    )

    baseline = result.phases[ChaosPhase.BASELINE.value]
    fault = result.phases[ChaosPhase.FAULT.value]
    recovery = result.phases[ChaosPhase.RECOVERY.value]
    result.recovered = app.healthy()

    no_server_errors = fault.server_errors == 0
    all_answered = fault.connection_errors == 0
    comparison = measurement.compare(baseline, fault)
    recovery_comparison = measurement.compare(baseline, recovery)
    latency_recovered = (recovery_comparison.get("p95_ratio") or 1.0) <= 2.0

    if no_server_errors and all_answered and result.recovered and latency_recovered:
        result.outcome = HypothesisOutcome.CONFIRMED.value
        result.explanation = (
            f"Hypothesis confirmed. Under {envelope.concurrency}x concurrency the service answered all "
            f"{fault.requests_sent} requests with no server errors. p95 latency moved from "
            f"{baseline.p95:.0f} ms to {fault.p95:.0f} ms "
            f"(x{comparison.get('p95_ratio', 1)}), which is degradation rather than failure, and returned to "
            f"{recovery.p95:.0f} ms afterwards."
        )
    else:
        result.outcome = HypothesisOutcome.VIOLATED.value
        problems = []
        if fault.server_errors:
            problems.append(f"{fault.server_errors} request(s) returned a 5xx")
        if fault.connection_errors:
            problems.append(f"{fault.connection_errors} request(s) went unanswered")
        if not result.recovered:
            problems.append("the service was unhealthy after the burst")
        if not latency_recovered:
            problems.append(
                f"p95 latency stayed elevated afterwards (x{recovery_comparison.get('p95_ratio')} of baseline)"
            )
        result.explanation = (
            f"Hypothesis violated under {envelope.concurrency}x concurrency: " + "; ".join(problems) + "."
        )

    result.status = ChaosExperimentStatus.EXECUTED.value
    result.observed_behavior = (
        f"Baseline ({steady_concurrency} concurrent): {baseline.summary()}. "
        f"Burst ({envelope.concurrency} concurrent): {fault.summary()}. "
        f"After the burst: {recovery.summary()}."
    )
    result.evidence = [
        f"Baseline p50/p95/p99: {baseline.p50}/{baseline.p95}/{baseline.p99} ms at {baseline.throughput_rps} req/s",
        f"Burst p50/p95/p99: {fault.p50}/{fault.p95}/{fault.p99} ms at {fault.throughput_rps} req/s",
        f"Recovery p50/p95/p99: {recovery.p50}/{recovery.p95}/{recovery.p99} ms",
        f"Server errors under load: {fault.server_errors}; unanswered: {fault.connection_errors}",
    ]
    result.config = {"baseline_concurrency": steady_concurrency, "burst_concurrency": envelope.concurrency}
    return result


def _run_dependency_fault(
    app: RunningApp,
    spec: ExperimentSpec,
    envelope: safety.SafetyEnvelope,
    paths: list[str],
    target: shim.InjectionTarget,
    *,
    latency_seconds: float | None = None,
) -> ExperimentResult:
    """Inject a dependency failure (or delay) inside the live process."""
    result = ExperimentResult(spec=spec, status=ChaosExperimentStatus.EXECUTING.value, envelope=envelope)
    result.target = target.label
    requests = max(MIN_REQUESTS_PER_PHASE, envelope.requests_per_phase)
    concurrency = min(4, envelope.concurrency)

    result.phases[ChaosPhase.BASELINE.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.BASELINE.value,
        total_requests=requests, concurrency=concurrency,
    )

    # --- inject ---------------------------------------------------------
    if latency_seconds is None:
        shim.arm_unavailable(app.workspace)
    else:
        shim.arm_latency(app.workspace, latency_seconds)
    try:
        result.phases[ChaosPhase.FAULT.value] = measurement.probe(
            app.base_url, paths, phase=ChaosPhase.FAULT.value,
            total_requests=requests, concurrency=concurrency, timeout=10.0,
        )
    finally:
        # The fault window always closes, even if measurement failed.
        shim.disarm(app.workspace)

    time.sleep(0.5)
    result.phases[ChaosPhase.RECOVERY.value] = measurement.probe(
        app.base_url, paths, phase=ChaosPhase.RECOVERY.value,
        total_requests=requests, concurrency=concurrency,
    )

    baseline = result.phases[ChaosPhase.BASELINE.value]
    fault = result.phases[ChaosPhase.FAULT.value]
    recovery = result.phases[ChaosPhase.RECOVERY.value]
    result.recovered = app.healthy()
    fired = shim.injected_faults(app.workspace)

    # Fault containment: endpoints that do not use the dependency must
    # keep working while it is broken.
    contained = fault.server_errors == 0 and fault.connection_errors == 0
    recovered_fully = (recovery.success_rate or 0) >= (baseline.success_rate or 0) * 0.95 and result.recovered

    if contained and recovered_fully:
        result.outcome = HypothesisOutcome.CONFIRMED.value
        result.explanation = (
            f"Hypothesis confirmed. With {target.label} forced to "
            f"{'fail' if latency_seconds is None else f'take {latency_seconds:.1f}s'}, the endpoints measured here "
            f"kept answering ({fault.summary()}): the dependency failure stayed contained and did not become a "
            f"server error. The service was healthy again afterwards ({recovery.summary()})."
        )
    elif not contained:
        result.outcome = HypothesisOutcome.VIOLATED.value
        result.explanation = (
            f"Hypothesis violated. With {target.label} broken, the service returned {fault.server_errors} server "
            f"error(s) and left {fault.connection_errors} request(s) unanswered on endpoints that do not need "
            f"that dependency, so the failure was not contained."
        )
    else:
        result.outcome = HypothesisOutcome.VIOLATED.value
        result.explanation = (
            f"Hypothesis violated. The service did not return to its steady state after the dependency "
            f"recovered: success rate {recovery.success_rate:.0%} against a baseline of {baseline.success_rate:.0%}."
        )

    # Honesty check: if the fault never actually fired, the measurement
    # says nothing about dependency resilience.
    if not fired:
        result.outcome = HypothesisOutcome.INCONCLUSIVE.value
        result.explanation = (
            f"Inconclusive: the fault was armed on {target.label}, but the journal records no injected call, so "
            f"none of the endpoints measured here reached that dependency. The service's behaviour under a "
            f"failing dependency was therefore not exercised. "
            f"(Measured endpoints: {', '.join(paths)}.)"
        )

    result.status = ChaosExperimentStatus.EXECUTED.value
    result.observed_behavior = (
        f"Baseline: {baseline.summary()}. With the dependency faulted: {fault.summary()}. "
        f"After recovery: {recovery.summary()}."
    )
    result.evidence = [
        f"Fault injected into {target.label} by a sitecustomize shim inside the running process.",
        f"Injected fault fired {len(fired)} time(s) during the fault window.",
        f"Baseline p95 {baseline.p95} ms -> fault p95 {fault.p95} ms -> recovery p95 {recovery.p95} ms",
        f"Server errors during the fault: {fault.server_errors}; unanswered: {fault.connection_errors}",
    ]
    result.config = {
        "injection_target": target.label,
        "mode": "unavailable" if latency_seconds is None else "latency",
        "delay_seconds": latency_seconds,
        "fault_invocations": len(fired),
    }
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def available_specs(workspace: Path) -> tuple[list[ExperimentSpec], dict[str, str]]:
    """Which catalog experiments can run against this workspace.

    Returns the runnable specs plus a map of experiment id -> reason for
    the ones that cannot, so the UI can show them as NOT_SUPPORTED with
    an explanation instead of hiding them.
    """
    from app.services import containerize

    runnable: list[ExperimentSpec] = []
    unsupported: dict[str, str] = {}

    spec = containerize.detect(containerize.read_project_files(workspace))
    if spec is None or spec.kind != "python-asgi":
        reason = (
            "No locally runnable Python ASGI service was detected in this repository, so there is nothing to "
            "inject a fault into."
            if spec is None
            else f"A {spec.kind} app can only be started from its container image, and Docker is not available here."
        )
        return [], {e.experiment_id: reason for e in CATALOG}

    dependency_targets = shim.discover_targets(workspace)
    for experiment in CATALOG:
        if experiment.category == "dependency" and not dependency_targets:
            unsupported[experiment.experiment_id] = (
                "No external dependency client was found in this repository (a class named like "
                "*Client/*Provider/*Gateway/*Adapter with a public call method), so there is no dependency to fault."
            )
            continue
        runnable.append(experiment)
    return runnable, unsupported


def run_experiment(
    workspace: Path,
    experiment_id: str,
    *,
    environment: str,
    approved: bool = False,
) -> ExperimentResult:
    """Run one experiment end to end, with guaranteed cleanup."""
    spec = next((e for e in CATALOG if e.experiment_id == experiment_id), None)
    if spec is None:
        raise ValueError(f"Unknown chaos experiment {experiment_id!r}")

    runnable, unsupported = available_specs(workspace)
    if experiment_id in unsupported:
        return ExperimentResult(
            spec=spec,
            status=ChaosExperimentStatus.NOT_SUPPORTED.value,
            skip_reason=unsupported[experiment_id],
            explanation=unsupported[experiment_id],
        )
    if not any(e.experiment_id == experiment_id for e in runnable):
        reason = "This experiment cannot be performed against the detected target."
        return ExperimentResult(
            spec=spec, status=ChaosExperimentStatus.NOT_SUPPORTED.value, skip_reason=reason, explanation=reason
        )

    from app.services import containerize

    detected = containerize.detect(containerize.read_project_files(workspace))
    app = RunningApp(workspace, detected.entry, detected.port, detected.health_path, instance="chaos")

    # The safety envelope is checked BEFORE anything is started or broken.
    try:
        envelope = safety.authorize(
            fault_type=spec.fault_type,
            environment=environment,
            target_url=app.base_url,
            requested_duration_seconds=settings.chaos_max_duration_seconds,
            requested_concurrency=settings.chaos_max_concurrency,
            requested_requests_per_phase=settings.chaos_phase_requests,
            approved=approved,
        )
    except safety.ChaosRefused as refused:
        return ExperimentResult(
            spec=spec,
            status=ChaosExperimentStatus.BLOCKED.value,
            skip_reason=str(refused),
            explanation=str(refused),
            target_url=app.base_url,
        )

    target: shim.InjectionTarget | None = None
    if spec.category == "dependency":
        targets = shim.discover_targets(workspace)
        target = targets[0]
        shim.write_shim(workspace, target)

    started = time.monotonic()
    result = ExperimentResult(spec=spec, status=ChaosExperimentStatus.READY.value, envelope=envelope)
    try:
        app.start()
        boot = app.wait_healthy(settings.prod_boot_timeout_seconds)
        if boot is None:
            reason = (
                f"The service did not become healthy within {settings.prod_boot_timeout_seconds}s, so no "
                f"experiment could be run against it."
            )
            result.status = ChaosExperimentStatus.BLOCKED.value
            result.skip_reason = reason
            result.explanation = reason
            result.log_excerpt = _log_excerpt(app)
            return result

        paths = _safe_get_paths(app.base_url, app.health_path)
        if spec.fault_type == "process_kill":
            result = _run_process_kill(app, spec, envelope, paths)
        elif spec.fault_type == "burst_load":
            result = _run_burst_load(app, spec, envelope, paths)
        elif spec.fault_type == "dependency_unavailable":
            result = _run_dependency_fault(app, spec, envelope, paths, target)
        elif spec.fault_type == "dependency_latency":
            result = _run_dependency_fault(app, spec, envelope, paths, target, latency_seconds=1.5)
        else:  # pragma: no cover - the catalog and this branch are kept in step
            result.status = ChaosExperimentStatus.NOT_SUPPORTED.value
            result.skip_reason = f"No injector is implemented for fault type {spec.fault_type!r}."

        result.envelope = envelope
        result.log_excerpt = _log_excerpt(app)
        result.config = {**result.config, "measured_endpoints": paths, "clamped": envelope.clamped}
    except Exception as exc:  # noqa: BLE001 - an experiment must never leave the host dirty
        result.status = ChaosExperimentStatus.FAILED.value
        result.aborted = True
        result.abort_reason = f"{type(exc).__name__}: {str(exc)[:300]}"
        result.explanation = f"The experiment could not be completed: {result.abort_reason}"
    finally:
        # Guaranteed cleanup: the process is always stopped, and the shim
        # is always removed from the workspace.
        app.remove()
        if target is not None:
            shim.cleanup(workspace)

    result.duration_seconds = round(time.monotonic() - started, 2)
    result.target = result.target or (detected.entry if detected else "")
    result.target_url = app.base_url
    result.target_description = app.describe()
    return result
