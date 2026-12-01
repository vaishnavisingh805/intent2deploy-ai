import { useEffect, useState } from "react";
import { api } from "../services/api";
import { StatusBadge } from "./StatusBadge";
import type { CIPipelineRun, DeliveryGateResult } from "../types";

/**
 * The CI/CD pipeline and delivery gate panel (CI/CD Phases 1/6/7).
 *
 * Shows real pipeline run history — one entry per validation attempt,
 * each with its real stage results, its build artifact (if any genuinely
 * built and verified), and the delivery gate's verdict for that attempt.
 * Everything here is read from persisted rows; nothing is computed in
 * the browser and nothing is ever drawn as a green success indicator
 * without a real executed stage behind it.
 */

const GATE_TONE: Record<string, string> = {
  READY: "success",
  READY_WITH_WARNINGS: "warn",
  BLOCKED: "danger",
  INCONCLUSIVE: "warn",
  NOT_RUN: "",
};

const GATE_COPY: Record<string, string> = {
  READY: "Every check passed — this attempt's artifact may proceed toward deployment.",
  READY_WITH_WARNINGS: "Proceeding is possible, but not without open warnings — see the reasons below.",
  BLOCKED: "A critical failure blocks this attempt from proceeding toward deployment.",
  INCONCLUSIVE: "No evidence exists yet to decide either way.",
  NOT_RUN: "The delivery gate has not been evaluated for this workflow yet.",
};

// Mirrors backend/app/services/validation/pipeline.py::overall_status —
// lint/type_check/security are advisory and deliberately excluded from
// gating there (a repository with no type annotations will legitimately
// report many findings; treating that as a hard failure would make the
// stage punitive rather than informative). A run can legitimately show
// `decision: "passed"` while one of these stages reports "failed"; the
// callout below must not contradict that, or it reads as the website
// being broken when the pipeline is actually behaving as designed.
const GATING_STAGES = new Set(["dependency_install", "syntax", "unit_tests", "docker_build", "artifact_verification"]);

function RunCard({ run }: { run: CIPipelineRun }) {
  const [open, setOpen] = useState(false);
  const nonPassing = run.stages.filter((s) => s.status !== "passed" && s.status !== "skipped");
  const failedStages = nonPassing.filter((s) => GATING_STAGES.has(s.stage) || s.stage.startsWith("prod_"));
  const advisoryStages = nonPassing.filter((s) => !GATING_STAGES.has(s.stage) && !s.stage.startsWith("prod_"));

  return (
    <div className="card" style={{ padding: "12px 14px", marginBottom: 10 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <StatusBadge state={run.decision === "passed" ? "PASSED" : "FAILED"} />
        <strong style={{ fontSize: 13 }}>
          Run {run.attempt} <span style={{ color: "var(--text-muted)", fontWeight: 400 }}>({run.trigger})</span>
        </strong>
        {run.delivery_gate && (
          <span className={`tag ${GATE_TONE[run.delivery_gate.decision] || ""}`}>
            gate: {run.delivery_gate.decision.replace(/_/g, " ").toLowerCase()}
          </span>
        )}
        {run.artifact && (
          <span className={`tag ${run.artifact.verified ? "success" : "warn"}`}>
            {run.artifact.kind.replace(/_/g, " ")} {run.artifact.verified ? "verified" : "unverified"}
          </span>
        )}
        <span style={{ flex: 1 }} />
        <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
          {new Date(run.finished_at).toLocaleString()}
        </span>
        <button className="ghost" onClick={() => setOpen((v) => !v)} style={{ fontSize: 11.5 }}>
          {open ? "Hide" : "Details"}
        </button>
      </div>

      {failedStages.length > 0 && (
        <p style={{ fontSize: 12.5, color: "var(--danger, #c33)", margin: "8px 0 0" }}>
          {failedStages.length} stage(s) did not pass: {failedStages.map((s) => s.stage).join(", ")}
        </p>
      )}
      {advisoryStages.length > 0 && (
        <p style={{ fontSize: 12.5, color: "var(--warn)", margin: "8px 0 0" }}>
          {advisoryStages.length} advisory stage(s) reported findings (does not block this run):{" "}
          {advisoryStages.map((s) => s.stage).join(", ")}
        </p>
      )}

      {open && (
        <div style={{ marginTop: 12 }}>
          <table style={{ width: "100%", fontSize: 12 }}>
            <thead><tr><th>Stage</th><th>Status</th><th>Duration</th><th>Command</th></tr></thead>
            <tbody>
              {run.stages.map((s, i) => (
                <tr key={i}>
                  <td>{s.stage.replace(/_/g, " ")}</td>
                  <td><StatusBadge state={s.status} /></td>
                  <td>{s.duration_ms} ms</td>
                  <td><code style={{ fontSize: 11 }}>{s.command || "—"}</code></td>
                </tr>
              ))}
            </tbody>
          </table>

          {run.artifact && (
            <>
              <div className="eyebrow" style={{ margin: "10px 0 4px" }}>Build artifact</div>
              <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                {run.artifact.name} · <code style={{ fontSize: 11 }}>{run.artifact.digest || "no digest"}</code>
                {" · "}{run.artifact.verified ? "re-inspected and confirmed" : "not independently verified"}
              </div>
            </>
          )}

          {run.delivery_gate && (
            <>
              <div className="eyebrow" style={{ margin: "10px 0 4px" }}>
                Delivery gate → {run.delivery_gate.target_environment}
              </div>
              <ul style={{ paddingLeft: 18, margin: 0 }}>
                {run.delivery_gate.reasons.map((r, i) => (
                  <li key={i} style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 2 }}>{r}</li>
                ))}
              </ul>
            </>
          )}

          <div className="eyebrow" style={{ margin: "10px 0 4px" }}>Reproducibility</div>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            {run.branch && <div>Branch: <code style={{ fontSize: 11 }}>{run.branch}</code></div>}
            {run.commit && <div>Commit: <code style={{ fontSize: 11 }}>{run.commit}</code></div>}
            <div>Environment: {run.environment}</div>
          </div>
        </div>
      )}
    </div>
  );
}

export function DeliveryPanel({ workflowId }: { workflowId: string }) {
  const [runs, setRuns] = useState<CIPipelineRun[] | null>(null);
  const [gate, setGate] = useState<DeliveryGateResult | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([api.getCIPipelineRuns(workflowId), api.getDeliveryGate(workflowId)])
      .then(([runsBody, gateBody]) => {
        if (!active) return;
        setRuns(runsBody.runs);
        setGate(gateBody);
      })
      .catch((e: Error) => active && setError(e.message))
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
    };
  }, [workflowId]);

  if (loading) return <div className="empty-state">Loading the CI/CD pipeline…</div>;
  if (error) return <div className="empty-state">Could not load pipeline data: {error}</div>;
  if (!runs || runs.length === 0) {
    return <div className="empty-state">No pipeline run has been executed for this workflow yet.</div>;
  }

  return (
    <div>
      {gate && (
        <div className="card" style={{ padding: "12px 14px", marginBottom: 14 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 6 }}>
            <span className={`tag ${GATE_TONE[gate.decision] || ""}`} style={{ fontSize: 13 }}>
              Delivery gate: {gate.decision.replace(/_/g, " ")}
            </span>
            {gate.target_environment && <span className="tag">→ {gate.target_environment}</span>}
          </div>
          <p style={{ fontSize: 13, color: "var(--text-muted)", margin: 0 }}>{GATE_COPY[gate.decision]}</p>
        </div>
      )}

      <div className="eyebrow" style={{ marginBottom: 6 }}>Pipeline run history ({runs.length})</div>
      {runs.map((run) => <RunCard key={run.run_id} run={run} />)}
    </div>
  );
}
