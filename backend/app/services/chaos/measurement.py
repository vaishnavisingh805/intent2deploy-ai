"""Reliability measurement for chaos experiments (Part 6).

An experiment is only informative if the same things are measured before,
during and after the fault. This module drives real HTTP traffic at the
running service and records what actually happened.

Two deliberate choices:

* A 4xx response is counted separately from a 5xx. Under a dependency
  fault, a controlled 503 or a 400 is often the *correct* behaviour,
  while a 500 with a stack trace is not. Collapsing them into one
  "errors" number would hide the distinction the hypothesis turns on.
* A metric the available instrumentation cannot produce is left as None.
  There is no attempt to estimate CPU, memory or queue depth from
  outside the process.
"""
from __future__ import annotations

import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx


@dataclass
class PhaseMetrics:
    """What was observed in one measurement window."""

    phase: str
    requests_sent: int = 0
    requests_succeeded: int = 0  # 2xx/3xx
    client_errors: int = 0       # 4xx — frequently the correct answer under fault
    server_errors: int = 0       # 5xx — the service itself failed
    connection_errors: int = 0   # refused/reset/timeout: nothing answered
    latencies_ms: list[float] = field(default_factory=list)
    duration_ms: int = 0
    observations: dict = field(default_factory=dict)

    @property
    def requests_failed(self) -> int:
        return self.server_errors + self.connection_errors

    @property
    def success_rate(self) -> float | None:
        if not self.requests_sent:
            return None
        return round(self.requests_succeeded / self.requests_sent, 4)

    @property
    def error_rate(self) -> float | None:
        if not self.requests_sent:
            return None
        return round(self.requests_failed / self.requests_sent, 4)

    @property
    def availability(self) -> float | None:
        """Fraction of requests that got any answer from the service.

        A 4xx counts as available: the service was up and answered.
        """
        if not self.requests_sent:
            return None
        answered = self.requests_sent - self.connection_errors
        return round(answered / self.requests_sent, 4)

    def percentile(self, p: float) -> float | None:
        if not self.latencies_ms:
            return None
        ordered = sorted(self.latencies_ms)
        index = min(len(ordered) - 1, int(round(p / 100 * (len(ordered) - 1))))
        return round(ordered[index], 2)

    @property
    def p50(self) -> float | None:
        return round(statistics.median(self.latencies_ms), 2) if self.latencies_ms else None

    @property
    def p95(self) -> float | None:
        return self.percentile(95)

    @property
    def p99(self) -> float | None:
        return self.percentile(99)

    @property
    def throughput_rps(self) -> float | None:
        if not self.duration_ms or not self.requests_sent:
            return None
        return round(self.requests_sent / (self.duration_ms / 1000), 2)

    def summary(self) -> str:
        parts = [
            f"{self.requests_sent} request(s)",
            f"{self.requests_succeeded} ok",
        ]
        if self.client_errors:
            parts.append(f"{self.client_errors} 4xx")
        if self.server_errors:
            parts.append(f"{self.server_errors} 5xx")
        if self.connection_errors:
            parts.append(f"{self.connection_errors} unanswered")
        if self.p95 is not None:
            parts.append(f"p95 {self.p95:.0f}ms")
        return ", ".join(parts)


def probe(
    base_url: str,
    paths: list[str],
    *,
    phase: str,
    total_requests: int,
    concurrency: int,
    timeout: float = 5.0,
) -> PhaseMetrics:
    """Send `total_requests` GETs across `paths` and record the outcome."""
    metrics = PhaseMetrics(phase=phase)
    if not paths:
        return metrics

    started = time.monotonic()
    lock_free_latencies: list[float] = []

    def one(index: int) -> None:
        path = paths[index % len(paths)]
        request_started = time.monotonic()
        try:
            with httpx.Client(base_url=base_url, timeout=timeout) as client:
                response = client.get(path)
            elapsed = (time.monotonic() - request_started) * 1000
            lock_free_latencies.append(elapsed)
            if response.status_code >= 500:
                metrics.server_errors += 1
            elif response.status_code >= 400:
                metrics.client_errors += 1
            else:
                metrics.requests_succeeded += 1
        except httpx.HTTPError:
            # Nothing answered: refused, reset or timed out.
            lock_free_latencies.append((time.monotonic() - request_started) * 1000)
            metrics.connection_errors += 1

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(one, range(total_requests)))

    metrics.requests_sent = total_requests
    metrics.latencies_ms = lock_free_latencies
    metrics.duration_ms = int((time.monotonic() - started) * 1000)
    return metrics


def compare(baseline: PhaseMetrics, other: PhaseMetrics) -> dict:
    """Describe how a phase differs from the steady state.

    Only ratios that both phases actually measured are produced.
    """
    result: dict = {}
    if baseline.success_rate is not None and other.success_rate is not None:
        result["success_rate_delta"] = round(other.success_rate - baseline.success_rate, 4)
    if baseline.p95 and other.p95:
        result["p95_ratio"] = round(other.p95 / baseline.p95, 2)
    if baseline.throughput_rps and other.throughput_rps:
        result["throughput_ratio"] = round(other.throughput_rps / baseline.throughput_rps, 2)
    if baseline.availability is not None and other.availability is not None:
        result["availability_delta"] = round(other.availability - baseline.availability, 4)
    return result
