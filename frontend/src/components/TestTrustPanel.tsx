import { useEffect, useState } from "react";
import { api } from "../services/api";
import { StatusBadge } from "./StatusBadge";
import type { TestTrustReport, TrustMetric } from "../types";

/**
 * The Test Trust panel (Part 4).
 *
 * The question a developer actually needs answered is "can I trust these
 * tests?", so this panel leads with the gate's verdict and then shows the
 * evidence behind it: which tests are independent of the model that wrote
 * the code, whether the change caused a regression, whether the changed
 * lines were executed, whether the tests can detect an injected defect,
 * and which acceptance criteria remain unverified.
 *
 * Two rules it follows throughout:
 *  - a metric that could not be measured says so, and is never drawn as 0%
 *  - every number can be expanded to show the formula that produced it
 */

const TRUST_COPY: Record<string, { label: string; tone: string; meaning: string }> = {
  VERIFIED: {
    label: "Verified",
    tone: "success",
    meaning:
      "Independent tests, changed-line coverage, defect-detection (mutation) and regression attribution all produced a verdict, and all of them passed.",
  },
  PARTIALLY_VERIFIED: {
    label: "Partially verified",
    tone: "warn",
    meaning: "Some independent evidence exists, but not all of it — see which metrics could not be measured below.",
  },
  UNVERIFIED: {
    label: "Unverified",
    tone: "danger",
    meaning: "The evidence does not support this change. The gate blocked it; the reasons are listed below.",
  },
  INSUFFICIENT_EVIDENCE: {
    label: "Insufficient evidence",
    tone: "danger",
    meaning:
      "Too little was measured to say anything either way. A passing test run on its own does not establish correctness.",
  },
};

const DECISION_TONE: Record<string, string> = { PASS: "success", WARN: "warn", BLOCK: "danger" };

function percent(value: number | string | boolean | null | undefined): string {
  if (typeof value !== "number") return "—";
  return `${Math.round(value * 100)}%`;
}

/** A metric tile that can show its own formula. Unmeasured is visibly not zero. */
function MetricTile({ metric }: { metric: TrustMetric }) {
  const [showFormula, setShowFormula] = useState(false);
  const isRate = /coverage|rate|score/.test(metric.key);
  const display = !metric.available
    ? "Not measured"
    : typeof metric.value === "number"
      ? isRate
        ? percent(metric.value)
        : String(metric.value)
      : typeof metric.value === "boolean"
        ? metric.value
          ? "Yes"
          : "No"
        : String(metric.value ?? "—");

  return (
    <div
      className="card"
      style={{ padding: "10px 12px", marginBottom: 0, minWidth: 190, flex: "1 1 190px", cursor: "help" }}
      onClick={() => setShowFormula((v) => !v)}
      title="Click to show how this is calculated"
    >
      <div className="eyebrow" style={{ marginBottom: 4 }}>{metric.label}</div>
      <div
        style={{
          fontSize: 20,
          fontWeight: 600,
          color: metric.available ? "var(--text)" : "var(--text-muted)",
          fontStyle: metric.available ? "normal" : "italic",
        }}
      >
        {display}
      </div>
      {metric.detail && metric.available && (
        <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 3 }}>{metric.detail}</div>
      )}
      {!metric.available && (
        <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 3 }}>{metric.unavailable_reason}</div>
      )}
      {showFormula && (
        <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 6, borderTop: "1px solid var(--border)", paddingTop: 6 }}>
          <div><strong>Formula:</strong> {metric.formula}</div>
          <div style={{ marginTop: 2 }}><strong>Source:</strong> {metric.source}</div>
        </div>
      )}
    </div>
  );
}

function Section({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <div style={{ marginTop: 18 }}>
      <div className="eyebrow" style={{ marginBottom: 6 }}>{title}</div>
      {note && <p style={{ fontSize: 12, color: "var(--text-muted)", margin: "0 0 8px" }}>{note}</p>}
      {children}
    </div>
  );
}

export function TestTrustPanel({ workflowId }: { workflowId: string }) {
  const [report, setReport] = useState<TestTrustReport | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .getTestTrust(workflowId)
      .then((r) => active && setReport(r))
      .catch((e: Error) => active && setError(e.message))
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
    };
  }, [workflowId]);

  if (loading) return <div className="empty-state">Loading the test-trust evidence…</div>;
  if (error) return <div className="empty-state">Could not load the test-trust report: {error}</div>;
  if (!report) return <div className="empty-state">No test-trust report.</div>;
  if (!report.available) return <div className="empty-state">{report.reason}</div>;

  const trust = TRUST_COPY[report.trust_level || ""] || {
    label: report.trust_level || "Unknown",
    tone: "warn",
    meaning: "",
  };
  const metrics = Object.values(report.metrics || {});
  const headline = ["independent_evidence_present", "changed_line_coverage", "mutation_score", "requirement_coverage", "regressions"];
  const primary = headline.map((k) => report.metrics?.[k]).filter(Boolean) as TrustMetric[];
  const secondary = metrics.filter((m) => !headline.includes(m.key));

  const mutation = report.mutation;
  const coverage = report.coverage;
  const regressions = report.regressions;

  return (
    <div>
      {/* Verdict */}
      <div className="card" style={{ padding: "12px 14px", marginBottom: 14 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 6 }}>
          <span className={`tag ${DECISION_TONE[report.decision || ""] || "warn"}`}>
            Gate: {report.decision}
          </span>
          <span className={`tag ${trust.tone}`}>Evidence: {trust.label}</span>
          <span className="tag">{report.risk_tier} policy</span>
          {report.created_at && (
            <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
              {new Date(report.created_at).toLocaleString()}
            </span>
          )}
        </div>
        <p style={{ fontSize: 13, color: "var(--text-muted)", margin: 0 }}>{trust.meaning}</p>
      </div>

      {/* Headline metrics */}
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
        {primary.map((m) => <MetricTile key={m.key} metric={m} />)}
      </div>

      {/* Why the gate decided what it did */}
      {report.reasons && report.reasons.length > 0 && (
        <Section
          title="Why the gate decided this"
          note="Each line is one policy rule, its verdict, and the measurement behind it."
        >
          <ul style={{ paddingLeft: 18, margin: 0 }}>
            {report.reasons.map((reason, i) => (
              <li key={i} style={{ fontSize: 12.5, marginBottom: 4, color: "var(--text-muted)" }}>{reason}</li>
            ))}
          </ul>
        </Section>
      )}

      {/* What is still not verified — as important as the verdict */}
      {report.unverified && report.unverified.length > 0 && (
        <Section
          title="Still unverified"
          note="Behaviour the evidence does not cover. These are not failures — they are things nothing has checked."
        >
          <ul style={{ paddingLeft: 18, margin: 0 }}>
            {report.unverified.map((item, i) => (
              <li key={i} style={{ fontSize: 12.5, marginBottom: 4, color: "var(--text-muted)" }}>{item}</li>
            ))}
          </ul>
        </Section>
      )}

      {/* Provenance: existing vs generated */}
      {report.tests && report.tests.by_provenance.length > 0 && (
        <Section title="Where these tests came from" note={report.tests.note}>
          <table style={{ width: "100%", fontSize: 12.5 }}>
            <thead>
              <tr><th>Origin</th><th>Independent?</th><th>Tests</th><th>Passed</th><th>Failed</th><th>Skipped</th></tr>
            </thead>
            <tbody>
              {report.tests.by_provenance.map((b) => (
                <tr key={b.provenance}>
                  <td>{b.provenance.replace(/_/g, " ").toLowerCase()}</td>
                  <td>{b.independent ? <span className="tag success">independent</span> : <span className="tag warn">same model</span>}</td>
                  <td>{b.total}</td>
                  <td>{b.passed}</td>
                  <td>{b.failed}</td>
                  <td>{b.skipped}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {/* Regressions vs pre-existing failures */}
      {regressions && (
        <Section title="Regression attribution" note={regressions.note}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
            <span className={`tag ${regressions.regressions.length ? "danger" : "success"}`}>
              {regressions.regressions.length} regression(s)
            </span>
            <span className="tag">{regressions.pre_existing_failures.length} already failing before this change</span>
            {regressions.fixed.length > 0 && <span className="tag success">{regressions.fixed.length} fixed</span>}
            {regressions.new_tests_failing.length > 0 && (
              <span className="tag danger">{regressions.new_tests_failing.length} new test(s) failing</span>
            )}
            <span className="tag">{regressions.new_tests_passing_count} new test(s) passing</span>
          </div>
          {regressions.regressions.length > 0 && (
            <table style={{ width: "100%", fontSize: 12 }}>
              <thead><tr><th>Test</th><th>Before</th><th>After</th></tr></thead>
              <tbody>
                {regressions.regressions.slice(0, 12).map((d) => (
                  <tr key={d.nodeid}>
                    <td><code style={{ fontSize: 11 }}>{d.nodeid}</code></td>
                    <td><StatusBadge state={d.baseline_outcome} /></td>
                    <td><StatusBadge state={d.post_change_outcome} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Section>
      )}

      {/* Changed-line coverage */}
      {coverage && (
        <Section title="Changed-line coverage" note={coverage.note}>
          {!coverage.available ? (
            <div className="empty-state">{coverage.reason}</div>
          ) : (
            <>
              <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: "0 0 8px" }}>
                {coverage.covered_changed_lines} of {coverage.changed_lines} changed lines were executed by a test
                ({percent(coverage.coverage)}), measured by {coverage.measured_by}.
              </p>
              <table style={{ width: "100%", fontSize: 12 }}>
                <thead><tr><th>File</th><th>Changed</th><th>Covered</th><th>Coverage</th><th>Branches</th></tr></thead>
                <tbody>
                  {coverage.files.map((f) => (
                    <tr key={f.file}>
                      <td><code style={{ fontSize: 11 }}>{f.file}</code></td>
                      <td>{f.changed_lines}</td>
                      <td>{f.covered_lines}</td>
                      <td>{f.coverage === null ? "—" : percent(f.coverage)}</td>
                      <td>{f.changed_branches ? `${f.covered_branches}/${f.changed_branches}` : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
          {coverage.excluded_files && coverage.excluded_files.length > 0 && (
            <p style={{ fontSize: 11.5, color: "var(--text-muted)", margin: "8px 0 0" }}>
              Not measured (delivery scaffolding, run by CI rather than by this repository's test suite):{" "}
              {coverage.excluded_files.join(", ")}
            </p>
          )}
        </Section>
      )}

      {/* Mutation testing: can the tests detect a defect at all? */}
      {mutation && (
        <Section title="Can these tests detect a defect?" note={mutation.note}>
          {!mutation.available ? (
            <div className="empty-state">
              Mutation testing produced no verdict{mutation.status ? ` (${mutation.status})` : ""}.
              {mutation.reason ? ` ${mutation.reason}` : ""}
            </div>
          ) : (
            <>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
                <span className="tag">
                  mutation score {percent(mutation.mutation_score)}
                </span>
                <span className="tag success">{mutation.killed} detected</span>
                <span className={`tag ${mutation.survived ? "danger" : "success"}`}>{mutation.survived} undetected</span>
                {!!mutation.not_covered && <span className="tag warn">{mutation.not_covered} on untested lines</span>}
                {!!mutation.timed_out && <span className="tag warn">{mutation.timed_out} timed out</span>}
                {!!mutation.not_viable && <span className="tag">{mutation.not_viable} not viable</span>}
              </div>
              <p style={{ fontSize: 11.5, color: "var(--text-muted)", margin: "0 0 8px" }}>
                Formula: {mutation.formula}
              </p>
              {mutation.surviving.length > 0 && (
                <>
                  <div style={{ fontSize: 12.5, fontWeight: 600, marginBottom: 4 }}>
                    Defects the tests did not catch
                  </div>
                  <table style={{ width: "100%", fontSize: 12 }}>
                    <thead><tr><th>Where</th><th>Injected defect</th><th>Original line</th></tr></thead>
                    <tbody>
                      {mutation.surviving.map((m) => (
                        <tr key={m.mutant_id}>
                          <td><code style={{ fontSize: 11 }}>{m.file}:{m.line}</code></td>
                          <td>{m.description}</td>
                          <td><code style={{ fontSize: 11 }}>{m.original_source}</code></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              )}
            </>
          )}
        </Section>
      )}

      {/* Acceptance criteria traceability */}
      {report.criteria && report.criteria.total > 0 && (
        <Section title="Acceptance criteria" note={report.criteria.note}>
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", margin: "0 0 8px" }}>
            {report.criteria.verified} of {report.criteria.total} verified by a test that ran and passed.
          </p>
          <table style={{ width: "100%", fontSize: 12 }}>
            <thead><tr><th>#</th><th>Criterion</th><th>From</th><th>Status</th><th>Tests</th></tr></thead>
            <tbody>
              {report.criteria.criteria.map((c) => (
                <tr key={c.criterion_id}>
                  <td>{c.criterion_id}</td>
                  <td>{c.text}</td>
                  <td>{c.source.replace(/_/g, " ")}</td>
                  <td><StatusBadge state={c.status} /></td>
                  <td>{c.verified_by.length || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {/* Static test-quality findings */}
      {report.quality && report.quality.total > 0 && (
        <Section title="Test-quality findings" note={report.quality.note}>
          <table style={{ width: "100%", fontSize: 12 }}>
            <thead><tr><th>Severity</th><th>Finding</th><th>Where</th><th>Detail</th></tr></thead>
            <tbody>
              {report.quality.findings.map((f, i) => (
                <tr key={i}>
                  <td><StatusBadge state={f.severity} /></td>
                  <td>
                    {f.rule_name}
                    {f.advisory && <span className="tag" style={{ marginLeft: 4 }}>advisory</span>}
                  </td>
                  <td><code style={{ fontSize: 11 }}>{f.nodeid || f.test_file}</code></td>
                  <td style={{ color: "var(--text-muted)" }}>{f.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {/* Remaining metrics */}
      {secondary.length > 0 && (
        <Section title="All metrics" note="Click a tile to see the formula and the evidence source behind it.">
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            {secondary.map((m) => <MetricTile key={m.key} metric={m} />)}
          </div>
        </Section>
      )}

      {/* The policy that was applied */}
      {report.policy_explained && (
        <Section title="Policy applied">
          <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
            <div style={{ marginBottom: 4 }}>
              <strong>{report.policy_explained.name}</strong> tier — thresholds:{" "}
              changed-line coverage {report.policy_explained.min_changed_line_coverage || "n/a"},{" "}
              mutation score {report.policy_explained.min_mutation_score || "n/a"},{" "}
              criteria verified {report.policy_explained.min_requirement_coverage || "n/a"}.
            </div>
            {report.policy_explained.require_independent_evidence && (
              <div style={{ marginBottom: 4 }}>
                Independent evidence is required: passing LLM-generated tests alone cannot satisfy this gate.
              </div>
            )}
            <div>{report.policy_explained.how_tier_is_chosen}</div>
          </div>
        </Section>
      )}
    </div>
  );
}
