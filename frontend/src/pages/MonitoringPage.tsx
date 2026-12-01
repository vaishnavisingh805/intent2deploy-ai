import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import type { AlertCounts, AlertItem, PreviewInfo } from "../types";

type Deployment = PreviewInfo & { key: string };

const SEVERITY_CLASS: Record<string, string> = { CRITICAL: "danger", WARNING: "warn", INFO: "success" };

function ago(seconds: number | null | undefined): string {
  if (!seconds) return "—";
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  return `${Math.round(s / 3600)}h ago`;
}

/** Live deployments (what users see right now) and the alerts they raised. */
export function MonitoringPage() {
  const [deployments, setDeployments] = useState<Deployment[] | null>(null);
  const [alerts, setAlerts] = useState<AlertItem[] | null>(null);
  const [open, setOpen] = useState<AlertCounts | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [d, a] = await Promise.all([api.listDeployments(), api.listAlerts(!showAll)]);
      setDeployments(d.deployments);
      setAlerts(a.alerts);
      setOpen(a.open);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [showAll]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 10000);
    return () => clearInterval(timer);
  }, [load]);

  async function ack(id?: string) {
    if (id) await api.ackAlert(id);
    else await api.ackAllAlerts();
    load();
  }

  return (
    <div>
      <div className="rm-banner">
        <div className="rm-banner-main">
          <span className="rm-banner-kicker">Blue-Green Watchdog &amp; Reliability</span>
          <h1 className="rm-banner-title">
            Monitoring &amp; Alerts
            <span className={`rm-accent-badge ${(open?.CRITICAL ?? 0) > 0 ? "rose" : "green"}`}>
              {(open?.CRITICAL ?? 0) > 0 ? "● Incidents Active" : "● Nominal"}
            </span>
          </h1>
          <p className="rm-banner-sub">
            Running deployments are released blue-green with a hot standby and watched continuously. Failures raise alerts here — they don't take the site down.
          </p>
        </div>
        <div className="rm-banner-stats">
          <div className="rm-mini-stat">
            <div className="val">{deployments?.length ?? 0}</div>
            <div className="lbl">Deployments</div>
          </div>
          <div className="rm-mini-stat">
            <div className="val" style={{ color: (open?.CRITICAL ?? 0) > 0 ? "var(--danger)" : "var(--text)" }}>
              {open?.CRITICAL ?? 0}
            </div>
            <div className="lbl">Critical</div>
          </div>
          <div className="rm-mini-stat">
            <div className="val" style={{ color: (open?.WARNING ?? 0) > 0 ? "var(--warn)" : "var(--text)" }}>
              {open?.WARNING ?? 0}
            </div>
            <div className="lbl">Warnings</div>
          </div>
        </div>
      </div>

      {error && <div className="callout callout-danger">{error}</div>}

      <div className="sec-header">
        <span className="sec-header-title">Live Deployments &amp; Standby Topology</span>
      </div>
      {deployments && deployments.length === 0 && (
        <div className="card empty-state" style={{ marginBottom: 18 }}>
          Nothing is deployed right now. Run a staging preview from a workflow's GitHub panel to deploy it here.
        </div>
      )}
      {deployments?.map((d) => {
        const m = d.monitor;
        const healthy = d.running && (m?.consecutive_failures ?? 0) === 0 && !m?.down_since;
        const availPct = m?.availability != null ? Math.max(0, Math.min(100, m.availability)) : 0;
        return (
          <div key={d.key} className="card" style={{ borderTop: `2px solid ${healthy ? "var(--success)" : "var(--danger)"}` }}>
            <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 12 }}>
              <span className={`tag ${healthy ? "success" : "danger"}`}>{healthy ? "● Healthy" : "● Degraded"}</span>
              <strong style={{ fontSize: 14.5 }}>{d.key}</strong>
              <a href={d.open_url ?? d.url} target="_blank" rel="noreferrer" className="mono">{d.url}</a>
              <span className="tag accent">{d.strategy}</span>
              <span className="tag" style={{ marginLeft: "auto" }}>Release #{d.release} · {d.sha}</span>
            </div>

            <div className="grid grid-3" style={{ gap: 12 }}>
              <div className="rm-meter-card">
                <div className="rm-meter-head">
                  <span style={{ color: "var(--text-muted)", fontWeight: 600 }}>Availability ({m?.checks ?? 0} checks)</span>
                  <span className="mono" style={{ fontWeight: 700, color: m?.availability != null && m.availability < 99.9 ? "var(--warn)" : "var(--success)" }}>
                    {m?.availability != null ? `${m.availability}%` : "—"}
                  </span>
                </div>
                <div className="rm-meter-track">
                  <div className={`rm-meter-fill ${availPct < 99.9 ? "warn" : "green"}`} style={{ width: `${availPct}%` }} />
                </div>
              </div>

              <div className="rm-meter-card">
                <div className="rm-meter-head">
                  <span style={{ color: "var(--text-muted)", fontWeight: 600 }}>Last Probe Latency</span>
                  <span className="mono" style={{ fontWeight: 700 }}>{m?.last_latency_ms != null ? `${m.last_latency_ms} ms` : "—"}</span>
                </div>
                <div style={{ fontSize: 11.5, color: "var(--text-faint)" }}>Last check {ago(m?.last_check)}</div>
              </div>

              <div className="rm-meter-card">
                <div className="rm-meter-head">
                  <span style={{ color: "var(--text-muted)", fontWeight: 600 }}>Standby &amp; Failovers</span>
                  <span className={`tag ${d.standby ? "success" : "warn"}`}>{d.standby ? "Hot Standby Ready" : "No Standby"}</span>
                </div>
                <div style={{ fontSize: 11.5, color: "var(--text-faint)" }}>
                  {d.traffic?.failovers ?? 0} failovers · {d.traffic?.requests ?? 0} requests served
                </div>
              </div>
            </div>

            <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 12, display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
              <span>
                {d.previous
                  ? <>Previous release #{d.previous.number} (<code>{d.previous.sha}</code>) {d.previous.warm ? "is warm for instant rollback" : "can be restarted for rollback"}.</>
                  : "No previous release yet."}
              </span>
              <button className="btn btn-sm" onClick={() => setExpanded(expanded === d.key ? null : d.key)}>
                {expanded === d.key ? "Hide history" : "Releases & incidents"}
              </button>
            </div>

            {expanded === d.key && (
              <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--border)", fontSize: 12.5 }}>
                {d.releases?.map((r) => (
                  <div key={r.number} style={{ padding: "5px 0", borderBottom: "1px solid var(--border-subtle)" }}>
                    <span className={`tag ${r.status === "live" ? "success" : r.status === "blocked" ? "danger" : ""}`}>{r.status}</span>{" "}
                    #{r.number} <code>{r.sha}</code> · {ago(r.created_at)}
                    {r.reason && <span style={{ color: "var(--danger)" }}> — {r.reason}</span>}
                  </div>
                ))}
                {(m?.incidents.length ?? 0) > 0 && <div className="eyebrow" style={{ marginTop: 10 }}>Incidents</div>}
                {m?.incidents.map((i) => (
                  <div key={i.at + i.text} style={{ fontSize: 12, marginTop: 4 }}>{ago(i.at)} — {i.text}</div>
                ))}
              </div>
            )}
          </div>
        );
      })}

      <div className="sec-header" style={{ margin: "20px 0 10px", display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <span className="sec-header-title">Alerts Feed</span>
        {open && (
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
            {open.CRITICAL} critical · {open.WARNING} warning · {open.INFO} info open
          </span>
        )}
        <label className="check" style={{ marginLeft: "auto", fontSize: 12.5 }}>
          <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} /> Show acknowledged
        </label>
        <button className="btn btn-sm" onClick={() => ack()}>Acknowledge all</button>
      </div>

      {alerts && alerts.length === 0 && <div className="card empty-state">No open alerts.</div>}
      {alerts?.map((a) => (
        <div key={a.id} className="rm-guardrail-box" style={{ opacity: a.acknowledged ? 0.55 : 1, borderLeftColor: a.severity === "CRITICAL" ? "var(--danger)" : a.severity === "WARNING" ? "var(--warn)" : "var(--success)" }}>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <span className={`tag ${SEVERITY_CLASS[a.severity] ?? ""}`}>{a.severity}</span>
            <strong style={{ fontSize: 13.5 }}>{a.title}</strong>
            <span style={{ fontSize: 12, color: "var(--text-faint)" }}>
              {new Date(a.created_at).toLocaleString()} · {a.source}
              {a.deployment && <> · {a.deployment}</>}
              {a.delivered_to && <> · sent to {a.delivered_to}</>}
            </span>
            {a.workflow_id && <Link to={`/workflows/${a.workflow_id}`} style={{ fontSize: 12 }}>open workflow →</Link>}
            {!a.acknowledged && (
              <button className="btn btn-sm" style={{ marginLeft: "auto" }} onClick={() => ack(a.id)}>
                Acknowledge
              </button>
            )}
          </div>
          {a.detail && <pre className="mono-block" style={{ marginTop: 8, maxHeight: 160 }}>{a.detail}</pre>}
        </div>
      ))}
    </div>
  );
}
