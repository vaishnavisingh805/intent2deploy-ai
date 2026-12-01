import { useCallback, useEffect, useState } from "react";
import { api } from "../services/api";
import { StatusBadge } from "./StatusBadge";
import type { ChaosCatalog, ChaosPhaseMetrics, ChaosRunItem, ChaosSummary } from "../types";

/**
 * The Chaos Engineering panel (Part 7).
 *
 * Shows the experiment catalog, runs experiments against the workflow's
 * isolated workspace, and reports what was measured in each of the three
 * windows — steady state, while the fault was injected, and after it was
 * removed.
 *
 * Everything here reflects real backend state. There are no synthetic
 * graphs and no hardcoded PASS: an experiment that was refused, that the
 * platform cannot perform, or whose fault never actually fired is shown
 * as BLOCKED, NOT_SUPPORTED or INCONCLUSIVE.
 */

const OUTCOME_TONE: Record<string, string> = {
  CONFIRMED: "success",
  VIOLATED: "danger",
  INCONCLUSIVE: "warn",
};

const OUTCOME_COPY: Record<string, string> = {
  CONFIRMED: "The system behaved as the hypothesis predicted.",
  VIOLATED: "The system did not behave as the hypothesis predicted.",
  INCONCLUSIVE: "The experiment ran but produced no verdict — the reason is below.",
};

const PHASE_COPY: Record<string, string> = {
  BASELINE: "Steady state, before any fault",
  FAULT: "While the fault was injected",
  RECOVERY: "After the fault was removed",
};

function percent(value: number | null): string {
  return value === null ? "—" : `${Math.round(value * 100)}%`;
}

function ms(value: number | null): string {
  return value === null ? "—" : `${Math.round(value)} ms`;
}

/** The three measurement windows, side by side so degradation is visible. */
function PhaseTable({ phases }: { phases: ChaosPhaseMetrics[] }) {
  if (phases.length === 0) {
    return <div className="empty-state">No measurements were taken (the experiment did not run).</div>;
  }
  return (
    <table style={{ width: "100%", fontSize: 12 }}>
      <thead>
        <tr>
          <th>Window</th>
          <th>Requests</th>
          <th>Answered</th>
          <th>4xx</th>
          <th>5xx</th>
          <th>Unanswered</th>
          <th>Availability</th>
          <th>p50</th>
          <th>p95</th>
          <th>p99</th>
          <th>Throughput</th>
        </tr>
      </thead>
      <tbody>
        {phases.map((p) => (
          <tr key={p.phase}>
            <td title={PHASE_COPY[p.phase]}>{p.phase.toLowerCase()}</td>
            <td>{p.requests_sent}</td>
            <td>{p.requests_succeeded}</td>
            <td>{p.client_errors}</td>
            <td style={{ color: p.server_errors ? "var(--danger, #c33)" : undefined }}>{p.server_errors}</td>
            <td style={{ color: p.connection_errors ? "var(--danger, #c33)" : undefined }}>{p.connection_errors}</td>
            <td>{percent(p.availability)}</td>
            <td>{ms(p.latency_p50_ms)}</td>
            <td>{ms(p.latency_p95_ms)}</td>
            <td>{ms(p.latency_p99_ms)}</td>
            <td>{p.throughput_rps === null ? "—" : `${p.throughput_rps}/s`}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RunCard({ run }: { run: ChaosRunItem }) {
  const [open, setOpen] = useState(false);
  const executed = run.status === "EXECUTED";

  return (
    <div className="card" style={{ padding: "12px 14px", marginBottom: 10 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <StatusBadge state={run.status} />
        {executed && <span className={`tag ${OUTCOME_TONE[run.outcome] || "warn"}`}>{run.outcome}</span>}
        <strong style={{ fontSize: 13 }}>{run.name}</strong>
        <code style={{ fontSize: 11 }}>{run.experiment_id}</code>
        <span style={{ flex: 1 }} />
        <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
          {run.finished_at ? new Date(run.finished_at).toLocaleString() : ""}
          {run.duration_seconds ? ` · ${run.duration_seconds}s` : ""}
        </span>
        <button className="ghost" onClick={() => setOpen((v) => !v)} style={{ fontSize: 11.5 }}>
          {open ? "Hide" : "Details"}
        </button>
      </div>

      <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: "8px 0 0" }}>
        {run.explanation || run.skip_reason || OUTCOME_COPY[run.outcome]}
      </p>

      {run.aborted && run.abort_reason && (
        <p style={{ fontSize: 12.5, color: "var(--danger, #c33)", margin: "6px 0 0" }}>
          Aborted: {run.abort_reason}
        </p>
      )}

      {executed && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 8 }}>
          {run.recovered !== null && (
            <span className={`tag ${run.recovered ? "success" : "danger"}`}>
              {run.recovered ? "recovered" : "did not recover"}
            </span>
          )}
          {run.time_to_detect_ms !== null && <span className="tag">detected in {run.time_to_detect_ms} ms</span>}
          {run.time_to_recover_ms !== null && <span className="tag">recovered in {run.time_to_recover_ms} ms</span>}
        </div>
      )}

      {open && (
        <div style={{ marginTop: 12 }}>
          <div className="eyebrow" style={{ marginBottom: 4 }}>Hypothesis</div>
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: "0 0 10px" }}>{run.hypothesis}</p>

          <div className="eyebrow" style={{ marginBottom: 4 }}>Expected behaviour</div>
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: "0 0 10px" }}>{run.expected_behavior}</p>

          <div className="eyebrow" style={{ marginBottom: 4 }}>Measurements</div>
          <PhaseTable phases={run.phases} />

          {run.observed_behavior && (
            <>
              <div className="eyebrow" style={{ margin: "10px 0 4px" }}>Observed</div>
              <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: 0 }}>{run.observed_behavior}</p>
            </>
          )}

          {run.evidence.length > 0 && (
            <>
              <div className="eyebrow" style={{ margin: "10px 0 4px" }}>Evidence</div>
              <ul style={{ paddingLeft: 18, margin: 0 }}>
                {run.evidence.map((e, i) => (
                  <li key={i} style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 2 }}>{e}</li>
                ))}
              </ul>
            </>
          )}

          <div className="eyebrow" style={{ margin: "10px 0 4px" }}>Reproducibility</div>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            <div>Fault: {run.fault_type}{run.intensity ? ` · ${run.intensity}` : ""}</div>
            {run.target && <div>Target: <code style={{ fontSize: 11 }}>{run.target}</code></div>}
            {run.target_description && <div>Ran as: {run.target_description}</div>}
            {run.code_version && <div>Code under test: {run.code_version}</div>}
            <div>Environment: {run.environment}</div>
          </div>

          {run.safety_constraints.length > 0 && (
            <>
              <div className="eyebrow" style={{ margin: "10px 0 4px" }}>Safety limits applied</div>
              <ul style={{ paddingLeft: 18, margin: 0 }}>
                {run.safety_constraints.map((c, i) => (
                  <li key={i} style={{ fontSize: 11.5, color: "var(--text-muted)", marginBottom: 2 }}>{c}</li>
                ))}
              </ul>
              {run.blast_radius && (
                <p style={{ fontSize: 11.5, color: "var(--text-muted)", margin: "6px 0 0" }}>
                  Blast radius: {run.blast_radius}
                </p>
              )}
            </>
          )}

          {run.log_excerpt && (
            <>
              <div className="eyebrow" style={{ margin: "10px 0 4px" }}>Service log</div>
              <pre style={{ fontSize: 11, maxHeight: 180, overflow: "auto", margin: 0 }}>{run.log_excerpt}</pre>
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function ChaosPanel({ workflowId }: { workflowId: string }) {
  const [catalog, setCatalog] = useState<ChaosCatalog | null>(null);
  const [runs, setRuns] = useState<ChaosRunItem[]>([]);
  const [summary, setSummary] = useState<ChaosSummary | null>(null);
  const [running, setRunning] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const [cat, history] = await Promise.all([api.getChaosCatalog(workflowId), api.getChaosRuns(workflowId)]);
      setCatalog(cat);
      setRuns(history.runs);
      setSummary(history.summary);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [workflowId]);

  useEffect(() => {
    void load();
  }, [load]);

  const execute = async (experimentId: string, requiresApproval: boolean) => {
    if (requiresApproval) {
      const ok = window.confirm(
        "This experiment kills the running service process.\n\n" +
          "It runs only against a copy of the service started by this platform on 127.0.0.1, inside this " +
          "workflow's isolated workspace. Nothing outside this machine is affected, and the process is " +
          "restarted and verified afterwards.\n\nRun it?"
      );
      if (!ok) return;
    }
    setRunning(experimentId);
    setError("");
    try {
      await api.runChaosExperiment(workflowId, experimentId, true, "dashboard");
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRunning("");
    }
  };

  if (loading) return <div className="empty-state">Loading chaos experiments…</div>;

  return (
    <div>
      {error && (
        <div className="card" style={{ padding: "10px 12px", marginBottom: 12, borderColor: "var(--danger, #c33)" }}>
          <span style={{ fontSize: 12.5, color: "var(--danger, #c33)" }}>{error}</span>
        </div>
      )}

      {/* Outcome summary — only experiments that actually ran are counted */}
      {summary && summary.total > 0 && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }}>
          <span className="tag">{summary.executed} executed</span>
          {summary.confirmed > 0 && <span className="tag success">{summary.confirmed} hypothesis confirmed</span>}
          {summary.violated > 0 && <span className="tag danger">{summary.violated} violated</span>}
          {summary.inconclusive > 0 && <span className="tag warn">{summary.inconclusive} inconclusive</span>}
          {summary.not_supported > 0 && <span className="tag">{summary.not_supported} not supported</span>}
          {summary.blocked > 0 && <span className="tag">{summary.blocked} refused</span>}
          <span className="tag" title={summary.formula}>
            confirmation rate{" "}
            {summary.hypothesis_confirmation_rate === null
              ? "not measurable"
              : percent(summary.hypothesis_confirmation_rate)}
          </span>
        </div>
      )}

      {/* Safety envelope — stated before anything can be run */}
      {catalog && (
        <div className="card" style={{ padding: "10px 12px", marginBottom: 12 }}>
          <div className="eyebrow" style={{ marginBottom: 6 }}>Safety envelope</div>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            <div>
              Permitted environments: {catalog.safety.allowed_environments.join(", ")} ·{" "}
              <strong>production is never permitted</strong>
            </div>
            <div>
              Limits: at most {catalog.safety.max_duration_seconds}s per experiment,{" "}
              {catalog.safety.max_concurrency} concurrent requests,{" "}
              {catalog.safety.max_requests_per_phase} requests per window; recovery must complete within{" "}
              {catalog.safety.recovery_timeout_seconds}s or the run is aborted.
            </div>
            {catalog.safety.notes.map((n, i) => <div key={i}>{n}</div>)}
          </div>
        </div>
      )}

      {/* Catalog */}
      {catalog && !catalog.available && <div className="empty-state">{catalog.reason}</div>}
      {catalog && catalog.available && (
        <>
          <div className="eyebrow" style={{ marginBottom: 6 }}>Experiment catalog</div>
          <table style={{ width: "100%", fontSize: 12.5, marginBottom: 14 }}>
            <thead>
              <tr><th>Experiment</th><th>Fault</th><th>Category</th><th>Risk</th><th>State</th><th /></tr>
            </thead>
            <tbody>
              {catalog.experiments.map((e) => (
                <tr key={e.experiment_id}>
                  <td title={e.hypothesis}>{e.name}</td>
                  <td><code style={{ fontSize: 11 }}>{e.fault_type}</code></td>
                  <td>{e.category}</td>
                  <td>{e.risk === "high" ? <span className="tag warn">high</span> : <span className="tag">standard</span>}</td>
                  <td><StatusBadge state={e.status} /></td>
                  <td style={{ textAlign: "right" }}>
                    {e.status === "READY" ? (
                      <button
                        className="ghost"
                        disabled={running !== ""}
                        onClick={() => void execute(e.experiment_id, e.requires_approval)}
                        style={{ fontSize: 11.5 }}
                      >
                        {running === e.experiment_id ? "Running…" : e.requires_approval ? "Approve & run" : "Run"}
                      </button>
                    ) : (
                      <span style={{ fontSize: 11, color: "var(--text-muted)" }}>unavailable</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {/* Faults this platform cannot inject, and why */}
      {catalog && catalog.unsupported.length > 0 && (
        <details style={{ marginBottom: 14 }}>
          <summary style={{ fontSize: 12.5, cursor: "pointer", color: "var(--text-muted)" }}>
            {catalog.unsupported.length} fault type(s) this platform cannot inject here — and why
          </summary>
          <ul style={{ paddingLeft: 18, marginTop: 8 }}>
            {catalog.unsupported.map((u, i) => (
              <li key={i} style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 4 }}>
                <code style={{ fontSize: 11 }}>{u.experiment_id || u.fault_type}</code>: {u.reason}
              </li>
            ))}
          </ul>
        </details>
      )}

      {/* History */}
      <div className="eyebrow" style={{ marginBottom: 6 }}>
        Experiment history {runs.length > 0 && `(${runs.length})`}
      </div>
      {runs.length === 0 ? (
        <div className="empty-state">
          No experiment has been executed for this workflow yet. Running one starts a copy of the service on
          127.0.0.1, measures its steady state, injects the fault, and verifies it recovers.
        </div>
      ) : (
        runs.map((run) => <RunCard key={run.id} run={run} />)
      )}
    </div>
  );
}
