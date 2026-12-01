import { useEffect, useState } from "react";
import { api } from "../services/api";
import type { ComparisonMetricRow, EvaluationCategoryKey, EvaluationCategoryResult, ExperimentComparison, MetricStatusEntry, Workflow, WorkflowEvaluation } from "../types";
import { StatusBadge } from "../components/StatusBadge";
import { Tbl, Expand } from "../components/DataDisplay";

const METRIC_STATUS_LABELS: Record<MetricStatusEntry["status"], string> = {
  measured: "Measured",
  "evidence-based": "Evidence-based",
  ground_truth_dependent: "Ground-truth dependent",
  unavailable: "Unavailable",
};

interface EvalRun {
  timestamp: string;
  tasks_total: number;
  tasks_completed: number;
  task_completion_rate: number;
  validation_success_rate: number;
  avg_human_interventions: number;
  avg_execution_time_ms: number;
  avg_repair_attempts: number;
  regression_rate: number;
  avg_guardrail_warnings?: number;
  avg_guardrail_blocked?: number;
  results: Array<{ task_id: string; title: string; category: string; completed: boolean; final_status: string }>;
}

interface BaselineRun {
  timestamp: string;
  tasks_total: number;
  tasks_completed: number;
  task_completion_rate: number;
  validation_success_rate: number;
  avg_execution_time_ms: number;
  regression_rate: number;
  results: Array<{ task_id: string; title: string; category: string; completed: boolean; final_status: string }>;
}

const BAR_METRICS: { field: string; label: string; normalize: number }[] = [
  { field: "task_completion_rate", label: "Task completion", normalize: 1 },
  { field: "code_correctness_rate", label: "Code correctness", normalize: 1 },
  { field: "avg_unnecessary_modification_ratio_proxy", label: "Unnecessary edits", normalize: 1 },
  { field: "avg_human_interventions", label: "Human checkpoints", normalize: 5 },
];

function fmtVal(row: ComparisonMetricRow, v: number | null): string {
  if (v === null) return "n/a";
  if (row.unit.startsWith("fraction")) return `${(v * 100).toFixed(0)}%`;
  if (row.unit.startsWith("milliseconds")) return `${v.toFixed(0)}ms`;
  return String(v);
}

/** ReadMind Image 2-style grouped vertical bar chart card */
function GroupedBarChart({
  title,
  subtitle,
  badge,
  items,
}: {
  title: string;
  subtitle: string;
  badge: string;
  items: { label: string; baseline: number; system: number; baselineFmt: string; systemFmt: string }[];
}) {
  return (
    <div className="rm-chart-card">
      <div className="rm-chart-head">
        <div>
          <div style={{ fontSize: 13.5, fontWeight: 700, color: "var(--text)" }}>{title}</div>
          <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>{subtitle}</div>
        </div>
        <span className="tag">{badge}</span>
      </div>

      <div className="rm-vchart">
        {items.map((it) => {
          const bh = Math.max(4, Math.min(100, it.baseline * 100));
          const sh = Math.max(4, Math.min(100, it.system * 100));
          return (
            <div key={it.label} className="rm-vchart-group">
              <div className="rm-vchart-bars">
                <div
                  className="rm-vchart-bar baseline"
                  style={{ height: `${bh}%` }}
                  title={`Baseline: ${it.baselineFmt}`}
                />
                <div
                  className="rm-vchart-bar system"
                  style={{ height: `${sh}%` }}
                  title={`Intent2Deploy: ${it.systemFmt}`}
                />
              </div>
            </div>
          );
        })}
      </div>

      <div className="rm-vchart-labels">
        {items.map((it) => (
          <div key={it.label}>
            <div style={{ fontWeight: 600, color: "var(--text)" }}>{it.label}</div>
            <div className="mono" style={{ fontSize: 10.5, color: "var(--text-faint)", marginTop: 2 }}>
              {it.baselineFmt} vs {it.systemFmt}
            </div>
          </div>
        ))}
      </div>

      <div className="rm-chart-legend">
        <span><span className="rm-legend-dot" style={{ background: "#f97316" }} />Baseline (single-shot)</span>
        <span><span className="rm-legend-dot" style={{ background: "#10b981" }} />Intent2Deploy (orchestrated)</span>
      </div>
    </div>
  );
}

// =============================================================================
// A. WORKFLOW EVALUATION
// =============================================================================

const CATEGORY_ORDER: EvaluationCategoryKey[] = [
  "explanation",
  "code_retrieval",
  "dependency_understanding",
  "bug_analysis",
  "code_generation",
  "refactoring",
  "rag_based_question",
];

const CATEGORY_LABELS: Record<EvaluationCategoryKey, string> = {
  explanation: "Explanation",
  code_retrieval: "Code Retrieval",
  dependency_understanding: "Dependency Understanding",
  bug_analysis: "Bug Analysis",
  code_generation: "Code Generation",
  refactoring: "Refactoring",
  rag_based_question: "RAG-based Question",
};

function categoryStatusDisplay(cat: EvaluationCategoryResult): { icon: string; label: string; cls: string } {
  if (cat.status === "not_applicable") return { icon: "—", label: "Not applicable", cls: "" };
  if (cat.status === "not_evaluated") return { icon: "—", label: "Not evaluated", cls: "" };
  if (cat.is_partial) return { icon: "◐", label: "Partially evaluated", cls: "warn" };
  return { icon: "✓", label: "Evidence-based", cls: "success" };
}

function metricLabel(key: string): string {
  return key.replace(/_/g, " ").replace(/\bk\b/gi, "K").replace(/^./, (c) => c.toUpperCase());
}

function CategoryCard({ label, cat }: { label: string; cat?: EvaluationCategoryResult }) {
  if (!cat) {
    return (
      <div className="card" style={{ marginBottom: 0 }}>
        <div className="card-title" style={{ marginBottom: 4 }}>{label}</div>
        <p style={{ fontSize: 13, color: "var(--text-faint)", margin: 0 }}>Not evaluated in this workflow.</p>
      </div>
    );
  }
  const statusDisplay = categoryStatusDisplay(cat);
  const metricEntries = Object.entries(cat.metrics);
  const independentEntries = Object.entries(cat.independent_checks);
  const evidenceEntries = Object.entries(cat.evidence);

  if (cat.status !== "evaluated") {
    return (
      <div className="card" style={{ marginBottom: 0 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", flexWrap: "wrap", gap: 8 }}>
          <div className="card-title" style={{ marginBottom: 0 }}>{label}</div>
          <span className="tag">{statusDisplay.icon} {statusDisplay.label}</span>
        </div>
        <p style={{ fontSize: 12.5, color: "var(--text-faint)", marginTop: 10, marginBottom: 0 }}>{cat.note}</p>
      </div>
    );
  }

  return (
    <div className="card" style={{ marginBottom: 0, borderTop: `2px solid ${cat.is_partial ? "var(--warn)" : "var(--success)"}` }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", flexWrap: "wrap", gap: 8 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>{label}</div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className={`status ${statusDisplay.cls}`}><span className="dot" />{statusDisplay.label}</span>
          <span className="tag accent">{cat.score} / 100</span>
        </div>
      </div>

      {cat.criteria.length > 0 && (
        <div style={{ marginTop: 12, fontSize: 12.5 }}>
          {cat.criteria.map((c) => (
            <div key={c.label} style={{ display: "flex", justifyContent: "space-between", gap: 8, marginBottom: 5 }}>
              <span style={{ color: "var(--text-muted)" }}>{c.label} <span style={{ color: "var(--text-faint)", fontSize: 11 }}>({c.weight}pt)</span></span>
              <span style={{ fontWeight: c.result === "met" ? 600 : 400, color: c.result === "met" ? "var(--success)" : "var(--text-muted)" }}>{c.result}</span>
            </div>
          ))}
        </div>
      )}

      {metricEntries.length > 0 && (
        <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--border-subtle)", fontSize: 12.5 }}>
          {metricEntries.map(([k, v]) => (
            <div key={k} style={{ display: "flex", justifyContent: "space-between", gap: 8, marginBottom: 4 }}>
              <span style={{ color: "var(--text-muted)" }}>{metricLabel(k)}</span>
              <span className="mono">{String(v)}</span>
            </div>
          ))}
        </div>
      )}

      {independentEntries.length > 0 && (
        <div style={{ marginTop: 8, fontSize: 11.5, color: "var(--text-faint)" }}>
          {independentEntries.map(([k, v]) => (
            <div key={k}>{metricLabel(k)}: {v}</div>
          ))}
        </div>
      )}

      <p style={{ fontSize: 11.5, color: "var(--text-faint)", marginTop: 10, marginBottom: 0 }}>{cat.note}</p>

      {evidenceEntries.length > 0 && (
        <details style={{ marginTop: 10 }}>
          <summary style={{ cursor: "pointer", fontSize: 12, fontWeight: 700, color: "var(--accent-strong)" }}>Evidence</summary>
          <pre className="mono-block" style={{ marginTop: 8, fontSize: 11 }}>{JSON.stringify(cat.evidence, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}

function WorkflowEvaluationSection() {
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [evalResult, setEvalResult] = useState<WorkflowEvaluation | null>(null);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    api
      .listWorkflows()
      .then((wfs) => {
        const sorted = wfs.slice().sort((a, b) => +new Date(b.updated_at) - +new Date(a.updated_at));
        const seen = new Set<string>();
        const deduped: Workflow[] = [];
        for (const w of sorted) {
          if (seen.has(w.intent)) continue;
          seen.add(w.intent);
          deduped.push(w);
        }
        setWorkflows(deduped);
        if (deduped.length > 0) setSelectedId(deduped[0].id);
      })
      .catch((e) => setListError(String(e)));
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    setLoading(true);
    setError("");
    setEvalResult(null);
    setWorkflow(null);
    Promise.all([api.getWorkflow(selectedId), api.getWorkflowEvaluation(selectedId)])
      .then(([wf, ev]) => {
        setWorkflow(wf);
        setEvalResult(ev);
      })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, [selectedId]);

  return (
    <>
      <div className="card">
        <div className="sec-header" style={{ marginBottom: 8 }}>
          <span className="sec-header-title">Evaluate a Workflow</span>
          {workflow && <StatusBadge state={workflow.state} />}
        </div>
        {workflows.length === 0 ? (
          <div className="empty-state">{listError || "No workflows found yet."}</div>
        ) : (
          <select value={selectedId} onChange={(e) => setSelectedId(e.target.value)} style={{ width: "100%" }}>
            {workflows.map((w) => (
              <option key={w.id} value={w.id}>
                {w.intent.length > 75 ? `${w.intent.slice(0, 75)}…` : w.intent} — {w.state} — {new Date(w.updated_at).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" })}
              </option>
            ))}
          </select>
        )}

        {workflow && (
          <div className="rm-tech-grid" style={{ marginTop: 14 }}>
            <div className="rm-tech-card" style={{ textAlign: "left" }}>
              <div className="rm-tech-label">WORKFLOW ID</div>
              <div className="mono" style={{ fontSize: 12, marginTop: 6, wordBreak: "break-all" }}>{workflow.id}</div>
            </div>
            <div className="rm-tech-card" style={{ textAlign: "left" }}>
              <div className="rm-tech-label">EXECUTION TIME</div>
              <div className="rm-tech-val" style={{ fontSize: 18 }}>{workflow.total_ms != null ? `${workflow.total_ms}ms` : "—"}</div>
            </div>
            <div className="rm-tech-card" style={{ textAlign: "left" }}>
              <div className="rm-tech-label">VALIDATION</div>
              <div className="rm-tech-val" style={{ fontSize: 18 }}>{workflow.validation_ms != null ? `${workflow.validation_ms}ms` : "Pending"}</div>
            </div>
            <div className="rm-tech-card" style={{ textAlign: "left" }}>
              <div className="rm-tech-label">REPAIRS</div>
              <div className="rm-tech-val" style={{ fontSize: 18 }}>{workflow.repair_attempts}</div>
            </div>
          </div>
        )}
      </div>

      {error && <div className="callout callout-danger">{error}</div>}
      {loading && <div className="card"><div className="empty-state">Evaluating…</div></div>}

      {!loading && workflows.length === 0 && (
        <div className="card"><div className="empty-state">Select a completed workflow to evaluate its performance.</div></div>
      )}

      {!loading && evalResult && !evalResult.available && (
        <div className="card">
          <div className="empty-state">
            {evalResult.message || "Evaluation is not available yet. Complete the workflow and required validation stages first."}
          </div>
        </div>
      )}

      {!loading && evalResult && evalResult.available && (
        <>
          <div className="rm-stat-grid">
            <div className="rm-accent-card green">
              <div className="rm-accent-head">
                <span>Overall Evidence Score</span>
                <span className="rm-accent-badge green">COMPOSITE</span>
              </div>
              <div className="rm-accent-num">
                {evalResult.overall_score !== null ? `${evalResult.overall_score}/100` : "—"}
              </div>
              <div className="rm-accent-desc">
                {evalResult.overall_score === null
                  ? evalResult.overall_score_message || "Insufficient measurable evidence."
                  : "Computed strictly from categories with valid persisted evidence."}
              </div>
            </div>

            <div className="rm-accent-card blue">
              <div className="rm-accent-head">
                <span>Evaluated Categories</span>
                <span className="rm-accent-badge blue">COVERAGE</span>
              </div>
              <div className="rm-accent-num">
                {evalResult.evaluated_categories} / {evalResult.total_categories ?? 7}
              </div>
              <div className="rm-accent-desc">Not-applicable and not-evaluated categories never penalize the score.</div>
            </div>

            <div className="rm-accent-card teal">
              <div className="rm-accent-head">
                <span>Measured Metrics</span>
                <span className="rm-accent-badge green">OBSERVED</span>
              </div>
              <div className="rm-accent-num">{evalResult.metrics_summary.measured_count}</div>
              <div className="rm-accent-desc">Direct runtime measurements recorded across workflow stages.</div>
            </div>

            <div className="rm-accent-card amber">
              <div className="rm-accent-head">
                <span>Unavailable Metrics</span>
                <span className="rm-accent-badge amber">DISCLOSED</span>
              </div>
              <div className="rm-accent-num">{evalResult.metrics_summary.unavailable_count}</div>
              <div className="rm-accent-desc">Tracked dynamically from the Metric Status table below.</div>
            </div>
          </div>

          <div className="sec-header" style={{ marginTop: 8 }}>
            <span className="sec-header-title">7-Category Evaluation Breakdown</span>
          </div>
          <div className="grid grid-2" style={{ marginBottom: 18 }}>
            {CATEGORY_ORDER.map((key) => (
              <CategoryCard key={key} label={CATEGORY_LABELS[key]} cat={evalResult.categories[key]} />
            ))}
          </div>

          <div className="grid grid-2">
            <div className="card">
              <div className="card-title">Measured in this workflow ({evalResult.metrics_summary.measured_count})</div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {evalResult.metrics_summary.measured.map((m) => (
                  <span key={m} className="tag success">✓ {m}</span>
                ))}
              </div>
            </div>

            <div className="card">
              <div className="card-title">Ground-truth dependent ({evalResult.metrics_summary.ground_truth_dependent_count})</div>
              <p style={{ fontSize: 12, color: "var(--text-faint)", marginTop: 0 }}>
                Well-defined formula requiring an independently-labelled reference this workflow does not have.
              </p>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {evalResult.metrics_summary.ground_truth_dependent.map((m) => (
                  <span key={m} className="tag warn">• {m}</span>
                ))}
              </div>
            </div>
          </div>

          <div className="card">
            <Expand title={`Metric status table (${evalResult.metric_status.length} metrics)`} defaultOpen>
              <Tbl
                headers={["Metric", "Status", "Value", "Evidence"]}
                rows={evalResult.metric_status.map((m) => [m.metric, METRIC_STATUS_LABELS[m.status], m.value, m.evidence])}
              />
            </Expand>

            {Object.keys(evalResult.guardrail_metrics).length > 0 && evalResult.guardrail_metrics.total > 0 && (
              <Expand title={`Guardrail metrics (${evalResult.guardrail_metrics.total} checks)`}>
                <p style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
                  Passed: {evalResult.guardrail_metrics.passed} · Warnings: {evalResult.guardrail_metrics.warnings} · Blocked: {evalResult.guardrail_metrics.blocked} ·
                  Failed: {evalResult.guardrail_metrics.failed} · Not applicable: {evalResult.guardrail_metrics.not_applicable} · Approval required: {evalResult.guardrail_metrics.approval_required}
                </p>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {Object.entries(evalResult.guardrail_metrics.by_category).map(([cat, n]) => (
                    <span key={cat} className="tag">{cat}: {n}</span>
                  ))}
                </div>
              </Expand>
            )}
          </div>

          {evalResult.measurement_limitations.length > 0 && (
            <div className="card">
              <div className="card-title">Measurement limitations</div>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {evalResult.measurement_limitations.map((l, i) => (
                  <li key={i} style={{ fontSize: 12.5, color: "var(--text-muted)", marginBottom: 6 }}>{l}</li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </>
  );
}

// =============================================================================
// B. BENCHMARK / RESEARCH EVALUATION (Image 2 grouped bar charts!)
// =============================================================================

function BenchmarkEvaluationSection() {
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [baselineRuns, setBaselineRuns] = useState<BaselineRun[]>([]);
  const [comparison, setComparison] = useState<ExperimentComparison | null>(null);
  const [message, setMessage] = useState("");

  useEffect(() => {
    api
      .getEvaluationResults()
      .then((r) => {
        setRuns((r.runs as EvalRun[]) || []);
        if ((r as { message?: string }).message) setMessage((r as { message?: string }).message || "");
      })
      .catch((e) => setMessage(String(e)));
    api.getBaselineResults().then((r) => setBaselineRuns((r.runs as BaselineRun[]) || [])).catch(() => {});
    api.getEvaluationComparison().then(setComparison).catch(() => {});
  }, []);

  const chartItems = comparison?.available
    ? BAR_METRICS.map((m) => {
        const row = comparison.comparison_table?.find((r) => r.field === m.field);
        if (!row) return null;
        return {
          label: m.label,
          baseline: (row.baseline ?? 0) / m.normalize,
          system: (row.intent2deploy ?? 0) / m.normalize,
          baselineFmt: fmtVal(row, row.baseline),
          systemFmt: fmtVal(row, row.intent2deploy),
        };
      }).filter((x): x is NonNullable<typeof x> => x !== null)
    : [];

  return (
    <div>
      {comparison?.available ? (
        <div className="card">
          <div className="sec-header">
            <span className="sec-header-title">Experiment Design</span>
            <span className="tag accent">{comparison.tasks_total_intent2deploy} Benchmark Tasks</span>
          </div>
          <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
            <p style={{ margin: "0 0 6px" }}>
              <strong style={{ color: "var(--text)" }}>Research question:</strong> {comparison.research_question}
            </p>
            <p style={{ margin: "0 0 4px" }}>
              <strong>Baseline:</strong> single-shot LLM code generation from naive keyword-matched file selection — no retrieval pipeline, no planning stage, no approval checkpoints, no guardrails.
            </p>
            <p style={{ margin: 0 }}>
              <strong>Intent2Deploy:</strong> indexing → ChromaDB hybrid retrieval → planning → human approval → codegen → testgen → validation → guardrails → readiness.
            </p>
          </div>
        </div>
      ) : (
        <div className="card">
          <div className="empty-state">
            {comparison?.message || "No comparison found. Run both evaluation arms, then `python scripts/compare_evaluation_runs.py`."}
          </div>
        </div>
      )}

      {comparison?.available && (
        <>
          <div className="grid grid-2" style={{ marginBottom: 16 }}>
            <GroupedBarChart
              title="Benchmark Comparison (% / Normalized)"
              subtitle="Controlled comparison on identical ShopFlow tasks"
              badge="Higher / Controlled is Better"
              items={chartItems}
            />
            <div className="card" style={{ marginBottom: 0 }}>
              <div className="card-title">Baseline vs. Intent2Deploy</div>
              <table>
                <thead>
                  <tr>
                    <th>Metric</th>
                    <th>Baseline</th>
                    <th>Intent2Deploy</th>
                    <th>Abs. diff</th>
                    <th>% change</th>
                  </tr>
                </thead>
                <tbody>
                  {comparison.comparison_table?.map((row) => (
                    <tr key={row.field}>
                      <td>{row.metric}</td>
                      <td className="mono">{fmtVal(row, row.baseline)}</td>
                      <td className="mono" style={{ color: "var(--success)", fontWeight: 600 }}>{fmtVal(row, row.intent2deploy)}</td>
                      <td className="mono">{row.absolute_difference ?? "n/a"}</td>
                      <td className="mono">{row.percent_improvement !== null ? `${row.percent_improvement}%` : "n/a"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="grid grid-2" style={{ marginBottom: 16 }}>
            <div className="card" style={{ marginBottom: 0 }}>
              <div className="card-title">Key Metrics &amp; Formulas</div>
              {comparison.comparison_table?.map((row, i) => (
                <div key={row.field} style={{ padding: "8px 0", borderBottom: i < (comparison.comparison_table?.length ?? 0) - 1 ? "1px solid var(--border-subtle)" : "none" }}>
                  <div style={{ fontSize: 12.5, fontWeight: 600 }}>
                    {row.metric} <span style={{ fontWeight: 400, color: "var(--text-faint)" }}>({row.unit})</span>
                  </div>
                  <div style={{ fontSize: 11.5, color: "var(--accent-strong)", marginTop: 2 }}>
                    <code>{row.formula}</code>
                  </div>
                  <div style={{ fontSize: 11.5, color: "var(--text-faint)", marginTop: 2 }}>{row.interpretation_note}</div>
                </div>
              ))}
            </div>

            <div className="card" style={{ marginBottom: 0 }}>
              <div className="card-title">Interpretation</div>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {comparison.interpretation?.map((line, i) => (
                  <li key={i} style={{ fontSize: 13, color: "var(--text-muted)", marginBottom: 8 }}>{line}</li>
                ))}
              </ul>
              <p style={{ fontSize: 11.5, color: "var(--text-faint)", marginTop: 10, marginBottom: 0 }}>{comparison.statistical_note}</p>
            </div>
          </div>

          <div className="card">
            <div className="card-title">Research Question Alignment</div>
            <table>
              <thead>
                <tr>
                  <th>Concept</th>
                  <th>Hypothesis</th>
                  <th>Measured result</th>
                </tr>
              </thead>
              <tbody>
                {comparison.research_question_alignment?.map((row) => (
                  <tr key={row.concept}>
                    <td style={{ fontWeight: 600, whiteSpace: "nowrap" }}>{row.concept}</td>
                    <td style={{ fontSize: 12.5, color: "var(--text-muted)" }}>{row.hypothesis}</td>
                    <td style={{ fontSize: 12.5 }}>{row.result}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="card">
            <div className="card-title">Failure Analysis</div>
            {(comparison.failure_analysis?.length ?? 0) === 0 ? (
              <div className="empty-state">No failure cases — every task completed in both arms.</div>
            ) : (
              comparison.failure_analysis?.map((c) => (
                <div key={c.task_id} style={{ padding: "10px 0", borderBottom: "1px solid var(--border-subtle)" }}>
                  <div style={{ fontSize: 13, fontWeight: 600 }}>
                    <code>{c.task_id}</code> {c.title} <span style={{ fontWeight: 400, color: "var(--text-faint)" }}>({c.category})</span>
                  </div>
                  <div style={{ fontSize: 12.5, marginTop: 4 }}>
                    <span className={`status ${c.baseline_completed ? "success" : "danger"}`}>
                      <span className="dot" /> baseline {c.baseline_completed ? "completed" : "failed"}
                    </span>
                    {c.baseline_failure_reason && <span style={{ color: "var(--text-muted)" }}> — {c.baseline_failure_reason}</span>}
                  </div>
                  <div style={{ fontSize: 12.5, marginTop: 4 }}>
                    <span className={`status ${c.intent2deploy_completed ? "success" : "danger"}`}>
                      <span className="dot" /> Intent2Deploy {c.intent2deploy_completed ? "completed" : "failed"}
                    </span>
                    {c.intent2deploy_failure_reason && <span style={{ color: "var(--text-muted)" }}> — {c.intent2deploy_failure_reason}</span>}
                  </div>
                </div>
              ))
            )}
          </div>
        </>
      )}

      <div className="card-title" style={{ marginTop: 18 }}>Run history — Intent2Deploy</div>
      {runs.length === 0 && (
        <div className="card">
          <div className="empty-state">{message || "No evaluation runs found yet. Run `python scripts/run_evaluation.py`."}</div>
        </div>
      )}
      {runs.map((run, i) => (
        <div className="card" key={i}>
          <div className="card-title">Run: {new Date(run.timestamp).toLocaleString()}</div>
          <div className="metrics-strip" style={{ margin: 0 }}>
            <div className="metric"><span className="stat-value">{(run.task_completion_rate * 100).toFixed(0)}%</span><span className="stat-label">Task completion rate</span></div>
            <div className="metric"><span className="stat-value">{(run.validation_success_rate * 100).toFixed(0)}%</span><span className="stat-label">Validation success rate</span></div>
            <div className="metric"><span className="stat-value">{run.avg_human_interventions.toFixed(1)}</span><span className="stat-label">Avg. human interventions</span></div>
            <div className="metric"><span className="stat-value">{run.avg_repair_attempts.toFixed(2)}</span><span className="stat-label">Avg. repair attempts</span></div>
          </div>
          <table style={{ marginTop: 16 }}>
            <thead><tr><th>Task</th><th>Category</th><th>Completed</th><th>Final status</th></tr></thead>
            <tbody>
              {run.results.map((r) => (
                <tr key={r.task_id}>
                  <td>{r.title}</td>
                  <td><span className="tag">{r.category}</span></td>
                  <td><span className={`tag ${r.completed ? "success" : "danger"}`}>{r.completed ? "yes" : "no"}</span></td>
                  <td className="mono">{r.final_status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}

      <div className="card-title" style={{ marginTop: 18 }}>Run history — baseline</div>
      {baselineRuns.length === 0 && (
        <div className="card">
          <div className="empty-state">No baseline runs found yet. Run `python scripts/run_baseline_evaluation.py`.</div>
        </div>
      )}
      {baselineRuns.map((run, i) => (
        <div className="card" key={i}>
          <div className="card-title">Run: {new Date(run.timestamp).toLocaleString()}</div>
          <div className="metrics-strip" style={{ margin: 0 }}>
            <div className="metric"><span className="stat-value">{(run.task_completion_rate * 100).toFixed(0)}%</span><span className="stat-label">Task completion rate</span></div>
            <div className="metric"><span className="stat-value">{(run.validation_success_rate * 100).toFixed(0)}%</span><span className="stat-label">Validation success rate</span></div>
            <div className="metric"><span className="stat-value">{(run.avg_execution_time_ms / 1000).toFixed(2)}s</span><span className="stat-label">Avg. execution time</span></div>
            <div className="metric"><span className="stat-value">{(run.regression_rate * 100).toFixed(0)}%</span><span className="stat-label">Regression rate</span></div>
          </div>
          <table style={{ marginTop: 16 }}>
            <thead><tr><th>Task</th><th>Category</th><th>Completed</th><th>Final status</th></tr></thead>
            <tbody>
              {run.results.map((r) => (
                <tr key={r.task_id}>
                  <td>{r.title}</td>
                  <td><span className="tag">{r.category}</span></td>
                  <td><span className={`tag ${r.completed ? "success" : "danger"}`}>{r.completed ? "yes" : "no"}</span></td>
                  <td className="mono">{r.final_status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  );
}

// =============================================================================
// Page
// =============================================================================

type EvalTabKey = "workflow" | "benchmark";

export function EvaluationPage() {
  const [tab, setTab] = useState<EvalTabKey>("workflow");

  return (
    <div>
      <div className="rm-banner">
        <div className="rm-banner-main">
          <span className="rm-banner-kicker">Quantitative Evidence &amp; Grounding</span>
          <h1 className="rm-banner-title">Evaluation</h1>
          <p className="rm-banner-sub">
            Evaluate one workflow against the seven faculty-defined categories using persisted evidence, or inspect the controlled 21-task research benchmark.
          </p>
        </div>
        <div className="rm-subnav">
          <button className={`rm-subtab ${tab === "workflow" ? "active" : ""}`} onClick={() => setTab("workflow")}>
            Workflow Evaluation
          </button>
          <button className={`rm-subtab ${tab === "benchmark" ? "active" : ""}`} onClick={() => setTab("benchmark")}>
            Benchmark / Research
          </button>
        </div>
      </div>

      {tab === "workflow" ? <WorkflowEvaluationSection /> : <BenchmarkEvaluationSection />}
    </div>
  );
}
