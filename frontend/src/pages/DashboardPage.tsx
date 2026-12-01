import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../services/api";
import type { AttentionItem, DashboardAttention, DashboardSummary } from "../types";
import { StatusBadge } from "../components/StatusBadge";

function relTime(iso: string): string {
  const s = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

function actionChipClass(state: string): string {
  if (state.startsWith("AWAITING_") || state === "REPAIRING") return "approval";
  if (state === "VALIDATION_FAILED" || state === "FAILED" || state.endsWith("_REJECTED")) return "failure";
  return "info";
}

function KPIStrip({ summary }: { summary: DashboardSummary }) {
  return (
    <div className="rm-stat-grid">
      <div className="rm-accent-card blue">
        <div className="rm-accent-head">
          <span>Active Workflows</span>
          <span className="rm-accent-badge blue">RUNNING</span>
        </div>
        <div className="rm-accent-num">{summary.active_workflows}</div>
        <div className="rm-accent-desc">
          Workflows currently indexing, planning, generating diffs, or executing sandbox validation.
        </div>
        <div className="rm-accent-foot">
          <Link to="/workflows">Explore active →</Link>
        </div>
      </div>

      <div className="rm-accent-card amber">
        <div className="rm-accent-head">
          <span>Awaiting Approval</span>
          <span className="rm-accent-badge amber">HUMAN GATE</span>
        </div>
        <div className="rm-accent-num">{summary.awaiting_approval}</div>
        <div className="rm-accent-desc">
          Runs paused at mandatory human supervision checkpoints for plan, diff, or commit sign-off.
        </div>
        <div className="rm-accent-foot">
          <Link to="/workflows">Review queue →</Link>
        </div>
      </div>

      <div className="rm-accent-card rose">
        <div className="rm-accent-head">
          <span>Failed / Blocked</span>
          <span className="rm-accent-badge rose">ATTENTION</span>
        </div>
        <div className="rm-accent-num">{summary.failed_workflows}</div>
        <div className="rm-accent-desc">
          Workflows stopped by validation failures, rejected proposals, or guardrail blocks.
        </div>
        <div className="rm-accent-foot">
          <Link to="/workflows">Inspect failures →</Link>
        </div>
      </div>

      <div className="rm-accent-card green">
        <div className="rm-accent-head">
          <span>Completed Runs</span>
          <span className="rm-accent-badge green">DELIVERED</span>
        </div>
        <div className="rm-accent-num">{summary.completed_workflows}</div>
        <div className="rm-accent-desc">
          Verified software changes that cleared Test Trust, readiness, and delivery gates.
        </div>
        <div className="rm-accent-foot">
          <Link to="/workflows">View history →</Link>
        </div>
      </div>
    </div>
  );
}

function AttentionList({
  items,
  emptyMsg,
}: {
  items: AttentionItem[];
  emptyMsg: string;
}) {
  const navigate = useNavigate();
  if (items.length === 0) {
    return <div className="empty-state">{emptyMsg}</div>;
  }
  return (
    <div>
      {items.map((item) => (
        <div
          key={item.id}
          className="attention-row"
          onClick={() => navigate(`/workflows/${item.id}`)}
          role="link"
          tabIndex={0}
          onKeyDown={(e) => e.key === "Enter" && navigate(`/workflows/${item.id}`)}
        >
          <div style={{ minWidth: 0 }}>
            <div className="attention-intent" title={item.intent}>
              {item.intent.length > 84 ? item.intent.slice(0, 84) + "…" : item.intent}
            </div>
            <div className="attention-meta">
              {item.project_name} · <span className="mono" style={{ fontSize: 11 }}>{item.repository_name}</span> · {relTime(item.updated_at)}
              {item.repair_attempts > 0 && (
                <span style={{ marginLeft: 8, color: "var(--warn)" }}>
                  {item.repair_attempts} repair{item.repair_attempts !== 1 ? "s" : ""}
                </span>
              )}
            </div>
          </div>
          <StatusBadge state={item.state} />
          {item.awaiting_action ? (
            <span className={`action-chip ${actionChipClass(item.state)}`}>
              {item.awaiting_action}
            </span>
          ) : (
            <span style={{ width: 80 }} />
          )}
        </div>
      ))}
    </div>
  );
}

export function DashboardPage() {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [attention, setAttention] = useState<DashboardAttention | null>(null);
  const [health, setHealth] = useState<{ llm_provider: string; llm_mode: string; is_mock: boolean } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([
      api.getDashboardSummary(),
      api.getDashboardAttention(),
      api.health(),
    ])
      .then(([s, a, h]) => {
        setSummary(s);
        setAttention(a);
        setHealth(h);
      })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, []);

  if (loading) {
    return (
      <div>
        <div className="rm-banner">
          <div className="rm-banner-main">
            <h1 className="rm-banner-title">Intent2Deploy Control Plane</h1>
            <p className="rm-banner-sub">Loading workflow telemetry and supervision queues…</p>
          </div>
        </div>
      </div>
    );
  }

  const totalWorkflows = summary
    ? summary.active_workflows + summary.awaiting_approval + summary.failed_workflows + summary.completed_workflows
    : 0;

  return (
    <div>
      <div className="rm-banner">
        <div className="rm-banner-main">
          <span className="rm-banner-kicker">AI Software Delivery Control Plane</span>
          <h1 className="rm-banner-title">
            Pipeline &amp; Supervision Overview
            {health && (
              <span className={`rm-accent-badge ${health.is_mock ? "amber" : "green"}`}>
                {health.is_mock ? `MOCK MODE · ${health.llm_provider}` : `LIVE · ${health.llm_provider}`}
              </span>
            )}
          </h1>
          <p className="rm-banner-sub">
            Human-supervised workflow orchestration spanning hybrid RAG retrieval, planning, diff review,
            sandboxed validation, Test Trust verification, chaos experiments, and CI/CD delivery gates.
          </p>
        </div>
        <div className="rm-banner-stats">
          <div className="rm-mini-stat">
            <div className="val">{totalWorkflows}</div>
            <div className="lbl">Total Runs</div>
          </div>
          <div className="rm-mini-stat">
            <div className="val" style={{ color: "var(--success)" }}>
              {summary?.validation_pass_rate != null ? `${Math.round(summary.validation_pass_rate * 100)}%` : "—"}
            </div>
            <div className="lbl">CI Pass Rate</div>
          </div>
          <div className="rm-mini-stat">
            <div className="val">
              {summary?.avg_execution_time_ms != null ? `${(summary.avg_execution_time_ms / 1000).toFixed(1)}s` : "—"}
            </div>
            <div className="lbl">Avg Runtime</div>
          </div>
        </div>
      </div>

      {health?.is_mock && (
        <div className="callout callout-mock">
          <strong>Mock mode</strong> — {health.llm_provider} configured, no live API calls.
          Set <code>LLM_MODE=live</code> with a provider key for real generation.
        </div>
      )}

      {error && <div className="callout callout-danger">{error}</div>}

      {summary && <KPIStrip summary={summary} />}

      <div className="card">
        <div className="sec-header">
          <span className="sec-header-title">
            Needs Attention
            {attention?.attention.length ? (
              <span className="tag amber" style={{ marginLeft: 8 }}>{attention.attention.length}</span>
            ) : null}
          </span>
          <Link to="/workflows" className="sec-link">View all runs →</Link>
        </div>
        {!attention ? (
          <div className="empty-state">Loading…</div>
        ) : (
          <AttentionList
            items={attention.attention}
            emptyMsg="Nothing needs attention right now."
          />
        )}
      </div>

      {attention?.recent_completed && attention.recent_completed.length > 0 && (
        <div className="card">
          <div className="sec-header">
            <span className="sec-header-title">Recently Completed</span>
            <Link to="/workflows" className="sec-link">History →</Link>
          </div>
          <AttentionList
            items={attention.recent_completed}
            emptyMsg="No completed workflows yet."
          />
        </div>
      )}

      {summary?.has_data && (
        <div className="card">
          <div className="sec-header">
            <span className="sec-header-title">System Architecture &amp; Telemetry</span>
            <span style={{ fontSize: 12, color: "var(--text-faint)" }}>Aggregated across recorded runs</span>
          </div>
          <div className="rm-tech-grid cols-5">
            <div className="rm-tech-card">
              <div className="rm-tech-label">AVG EXECUTION</div>
              <div className="rm-tech-val">
                {summary.avg_execution_time_ms != null
                  ? `${(summary.avg_execution_time_ms / 1000).toFixed(1)}s`
                  : "—"}
              </div>
              <div className="rm-tech-sub">End-to-end runtime</div>
            </div>
            <div className="rm-tech-card">
              <div className="rm-tech-label">GUARDRAIL VIOLATIONS</div>
              <div className="rm-tech-val" style={{ color: summary.guardrail_violations > 0 ? "var(--danger)" : "var(--success)" }}>
                {summary.guardrail_violations}
              </div>
              <div className="rm-tech-sub">Blocked policy checks</div>
            </div>
            <div className="rm-tech-card">
              <div className="rm-tech-label">HUMAN INTERVENTIONS</div>
              <div className="rm-tech-val">{summary.human_interventions}</div>
              <div className="rm-tech-sub">Approval checkpoints</div>
            </div>
            <div className="rm-tech-card">
              <div className="rm-tech-label">AVG REPAIRS / RUN</div>
              <div className="rm-tech-val" style={{ color: (summary.avg_repair_attempts ?? 0) > 1 ? "var(--warn)" : "var(--text)" }}>
                {summary.avg_repair_attempts != null ? summary.avg_repair_attempts.toFixed(1) : "—"}
              </div>
              <div className="rm-tech-sub">Bounded repair cycles</div>
            </div>
            <div className="rm-tech-card">
              <div className="rm-tech-label">CI PASS RATE</div>
              <div className="rm-tech-val" style={{ color: (summary.validation_pass_rate ?? 0) < 0.5 ? "var(--danger)" : "var(--success)" }}>
                {summary.validation_pass_rate != null ? `${Math.round(summary.validation_pass_rate * 100)}%` : "—"}
              </div>
              <div className="rm-tech-sub">Sandboxed validation</div>
            </div>
          </div>
        </div>
      )}

      {!summary?.has_data && !loading && (
        <div className="card">
          <div className="empty-state" style={{ padding: "32px 0" }}>
            No workflows yet.{" "}
            <Link to="/new-workflow">Start your first workflow →</Link>
          </div>
        </div>
      )}
    </div>
  );
}
