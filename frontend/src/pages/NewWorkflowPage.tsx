import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../services/api";
import type { ManagedRepository, Repository, Workflow } from "../types";

type RepoSource = "local" | "github" | "connected";
type Phase = "form" | "running" | "error";
type ProgressStage = "repo" | "intent" | "indexing" | "planning" | "done";

const GITHUB_URL_RE = /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/?$/;

const PAYMENT_DEMO_INTENT =
  "Payment provider timeout is causing duplicate charges when the same order is retried. Add idempotency handling and tests.";

const EXAMPLES: { title: string; description: string; intent: string; demo?: boolean }[] = [
  {
    title: "Payment reliability",
    description: "Prevent duplicate charges when a payment provider times out.",
    intent: PAYMENT_DEMO_INTENT,
    demo: true,
  },
  {
    title: "Password reset",
    description: "Add password reset functionality with appropriate tests.",
    intent: "Add password reset functionality with appropriate tests.",
  },
  {
    title: "Intermittent 500s",
    description: "Find why this API is returning intermittent 500 errors and propose a fix.",
    intent: "Find why this API is returning intermittent 500 errors and propose a fix.",
  },
];

function repoLabel(source: RepoSource, value: string, connected: ManagedRepository[] = []): string {
  if (source === "connected") return connected.find((r) => r.id === value)?.name ?? value;
  if (source === "github") {
    const match = value.match(/github\.com\/([^/]+)\/([^/]+?)\/?$/);
    return match ? `${match[1]}/${match[2]}` : value;
  }
  const parts = value.replace(/\/+$/, "").split("/");
  return parts[parts.length - 1] || value;
}

const PROGRESS_ITEMS: { key: ProgressStage; label: string }[] = [
  { key: "repo", label: "Repository connected" },
  { key: "intent", label: "Intent understood" },
  { key: "indexing", label: "Indexing repository" },
  { key: "planning", label: "Retrieving relevant context" },
  { key: "planning", label: "Analyzing architecture" },
  { key: "planning", label: "Preparing implementation plan" },
];
// Shown instead when indexing finds no usable source code.
const GREENFIELD_PROGRESS_ITEMS: { key: ProgressStage; label: string }[] = [
  { key: "repo", label: "Repository connected" },
  { key: "intent", label: "Intent understood" },
  { key: "indexing", label: "No source code found — generating a new project" },
  { key: "planning", label: "Analyzing requirements" },
  { key: "planning", label: "Designing architecture" },
  { key: "planning", label: "Planning project files" },
];
const STAGE_ORDER: ProgressStage[] = ["repo", "intent", "indexing", "planning", "done"];

export function NewWorkflowPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [connected, setConnected] = useState<ManagedRepository[]>([]);

  const [intent, setIntent] = useState("");
  const [repoSource, setRepoSource] = useState<RepoSource | null>(null);
  const [repoValue, setRepoValue] = useState("");

  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerMode, setPickerMode] = useState<RepoSource>("local");
  const [pickerInput, setPickerInput] = useState("");
  const [pickerError, setPickerError] = useState("");

  const [phase, setPhase] = useState<Phase>("form");
  const [stage, setStage] = useState<ProgressStage>("repo");
  const [erroredStage, setErroredStage] = useState<ProgressStage | null>(null);
  const [runError, setRunError] = useState("");
  const [greenfield, setGreenfield] = useState(false);

  // Repositories from the Repository Manager; ?repository=<id> preselects one.
  useEffect(() => {
    const preselect = searchParams.get("repository");
    api
      .listManagedRepositories()
      .then((repos) => {
        setConnected(repos);
        if (preselect && repos.some((r) => r.id === preselect)) {
          setRepoSource("connected");
          setRepoValue(preselect);
        }
      })
      .catch(() => undefined);
  }, [searchParams]);

  function openPicker() {
    setPickerMode(repoSource || "local");
    setPickerInput(repoValue);
    setPickerError("");
    setPickerOpen(true);
  }

  function confirmPicker() {
    const value = pickerInput.trim();
    if (!value) {
      setPickerError(
        pickerMode === "local"
          ? "Enter a local repository path."
          : pickerMode === "connected"
            ? "Choose a repository."
            : "Enter a GitHub repository URL."
      );
      return;
    }
    if (pickerMode === "github" && !GITHUB_URL_RE.test(value)) {
      setPickerError("Expected the form https://github.com/<owner>/<repository>.");
      return;
    }
    setRepoSource(pickerMode);
    setRepoValue(value);
    setPickerOpen(false);
  }

  async function startWorkflow(overrideIntent?: string, overrideSource?: RepoSource, overrideValue?: string) {
    const finalIntent = (overrideIntent ?? intent).trim();
    const finalSource = overrideSource ?? repoSource;
    const finalValue = overrideValue ?? repoValue;
    if (!finalIntent || !finalSource || !finalValue) return;

    setPhase("running");
    setGreenfield(false);
    setRunError("");
    setErroredStage(null);

    try {
      setStage("repo");
      let repo: Pick<Repository, "id" | "project_id">;
      try {
        if (finalSource === "connected") {
          const managed = await api.getManagedRepository(finalValue);
          if (!managed.accessible) throw new Error(`Repository path is not accessible: ${managed.local_path}`);
          if (["cloning", "indexing", "syncing"].includes(managed.status)) throw new Error(`${managed.name} is busy (${managed.status}). Try again shortly.`);
          repo = managed;
        } else {
          const project = await api.createProject(`Intent2Deploy — ${new Date().toLocaleString()}`);
          repo = finalSource === "github" ? await api.cloneRepository(project.id, finalValue) : await api.indexRepository(project.id, finalValue);
        }
      } catch (e) {
        setErroredStage("repo");
        throw e;
      }

      setStage("intent");
      let workflow: Workflow;
      try {
        workflow = await api.createWorkflow({ project_id: repo.project_id, repository_id: repo.id, intent: finalIntent });
      } catch (e) {
        setErroredStage("intent");
        throw e;
      }

      setStage("indexing");
      try {
        const indexed = await api.runIndexing(workflow.id);
        setGreenfield(indexed.project_mode === "greenfield");
      } catch (e) {
        setErroredStage("indexing");
        throw e;
      }

      setStage("planning");
      try {
        await api.runPlanning(workflow.id);
      } catch (e) {
        setErroredStage("planning");
        throw e;
      }

      setStage("done");
      navigate(`/workflows/${workflow.id}`);
    } catch (e) {
      setPhase("error");
      setRunError(humanizeError(e));
    }
  }

  function humanizeError(e: unknown): string {
    const msg = String(e instanceof Error ? e.message : e);
    if (/repository path does not exist/i.test(msg)) {
      return "Repository could not be found. Check that the local path exists and is accessible.";
    }
    if (/not a valid github repository url/i.test(msg)) {
      return "That doesn't look like a GitHub repository URL. Expected https://github.com/<owner>/<repository>.";
    }
    if (/could not clone/i.test(msg)) {
      return "Repository could not be cloned. Check the URL, that the repository is public, and your network connection.";
    }
    if (/blocked|unsafe/i.test(msg)) {
      return msg; // guardrail messages are already human-readable and specific
    }
    if (/failed to fetch|networkerror/i.test(msg)) {
      return "Could not reach the Intent2Deploy backend. Is it running on port 8000?";
    }
    return msg || "Something went wrong while starting the workflow.";
  }

  function reset() {
    setPhase("form");
    setGreenfield(false);
    setRunError("");
    setErroredStage(null);
  }

  const canStart = intent.trim().length > 0 && !!repoSource && !!repoValue;

  if (phase !== "form") {
    return (
      <div>
        <h1 className="page-title">New Workflow</h1>
        <p className="page-subtitle">{phase === "error" ? "Workflow could not be started" : "Starting workflow…"}</p>

        <div className="card" style={{ maxWidth: 520 }}>
          <div className="card-title">Progress</div>
          <div className="step-list">
            {(greenfield ? GREENFIELD_PROGRESS_ITEMS : PROGRESS_ITEMS).map((item, i) => {
              const itemIndex = STAGE_ORDER.indexOf(item.key);
              const currentIndex = STAGE_ORDER.indexOf(stage);
              const isError = erroredStage === item.key;
              const isDone = !isError && itemIndex < currentIndex;
              const isActive = !isError && phase === "running" && itemIndex === currentIndex;
              const cls = isError ? "error" : isDone ? "done" : isActive ? "active" : "";
              return (
                <div key={i} className={`step-item ${cls}`}>
                  <span className="dot" />
                  <span>{item.label}</span>
                </div>
              );
            })}
          </div>
          {phase === "error" && (
            <>
              <div className="callout callout-danger" style={{ marginTop: 14 }} role="alert">
                {runError}
              </div>
              <div className="btn-row">
                <button className="btn btn-primary" onClick={reset}>
                  Try Again
                </button>
              </div>
            </>
          )}
        </div>
      </div>
    );
  }

  return (
    <div>
      <div className="rm-banner">
        <div className="rm-banner-main">
          <span className="rm-banner-kicker">Intent-Driven Delivery</span>
          <h1 className="rm-banner-title">New Workflow</h1>
          <p className="rm-banner-sub">
            Describe the engineering task you want to build, fix, or refactor, select a repository, and launch the supervised pipeline.
          </p>
        </div>
      </div>

      <div className="grid grid-2" style={{ alignItems: "start" }}>
        <div className="card">
          <label htmlFor="intent-textarea" style={{ marginTop: 0 }}>What do you want to build or fix?</label>
        <textarea
          id="intent-textarea"
          value={intent}
          onChange={(e) => setIntent(e.target.value)}
          placeholder="Describe what you want to build, fix, refactor, or improve..."
          rows={5}
        />

        <hr className="divider" style={{ margin: "18px 0 14px" }} />
        <div className="card-title">Repository</div>

        {repoSource && !pickerOpen ? (
          <div className="repo-summary">
            <div className="col">
              <div className="k">Repository</div>
              <div className="v">{repoLabel(repoSource, repoValue, connected)}</div>
            </div>
            <div className="col">
              <div className="k">Source</div>
              <div className="v">{repoSource === "github" ? "GitHub" : repoSource === "connected" ? "Connected" : "Local"}</div>
            </div>
            <div className="col">
              <div className="k">Status</div>
              <div className="v">{repoSource === "connected" ? "Re-indexed on start" : "Ready to index"}</div>
            </div>
            <button type="button" className="btn" onClick={openPicker}>
              Change
            </button>
          </div>
        ) : !pickerOpen ? (
          <div className="repo-field-row">
            <p style={{ fontSize: 12.5, color: "var(--text-faint)", margin: 0 }}>No repository configured yet.</p>
            <button type="button" className="btn" onClick={openPicker}>
              Configure Repository
            </button>
          </div>
        ) : null}

        {pickerOpen && (
          <div style={{ marginTop: repoSource ? 0 : 8 }}>
            <div className="repo-field-row">
              <div className="field field-source">
                <label htmlFor="repo-source-select">Repository source</label>
                <select id="repo-source-select" value={pickerMode} onChange={(e) => { setPickerMode(e.target.value as RepoSource); setPickerInput(""); setPickerError(""); }}>
                  {connected.length > 0 && <option value="connected">Connected repository</option>}
                  <option value="local">Local Repository</option>
                  <option value="github">GitHub</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="repo-value-input">
                  {pickerMode === "local" ? "Local path" : pickerMode === "connected" ? "Repository" : "GitHub repository URL"}
                </label>
                {pickerMode === "connected" ? (
                  <select id="repo-value-input" value={pickerInput} onChange={(e) => setPickerInput(e.target.value)}>
                    <option value="">Select…</option>
                    {connected.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.name}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    id="repo-value-input"
                    value={pickerInput}
                    onChange={(e) => setPickerInput(e.target.value)}
                    placeholder={pickerMode === "local" ? "/path/to/repository" : "https://github.com/owner/repository"}
                    autoFocus
                  />
                )}
              </div>
            </div>
            <div className="btn-row">
              <button type="button" className="btn btn-primary" onClick={confirmPicker}>
                Set Repository
              </button>
              <button type="button" className="btn" onClick={() => setPickerOpen(false)}>
                Cancel
              </button>
            </div>
          </div>
        )}
        {pickerError && (
          <div className="entry-picker-error" role="alert" style={{ fontSize: 12, color: "var(--danger)", marginTop: 6 }}>
            {pickerError}
          </div>
        )}

        {!pickerOpen && (
          <div className="btn-row">
            <button type="button" className="btn btn-primary" disabled={!canStart} onClick={() => startWorkflow()}>
              Start Workflow
            </button>
          </div>
        )}
        </div>

        <div className="card">
          <div className="card-title">Quick-Start Examples</div>
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", marginTop: -4, marginBottom: 12 }}>
            Pick a sample engineering intent or run the bundled ShopFlow payment reliability demo directly.
          </p>
          <div className="example-list">
            {EXAMPLES.map((ex, i) => (
              <button
                key={i}
                type="button"
                className="example-row"
                onClick={() =>
                  ex.demo ? startWorkflow(ex.intent, "local", "../demo-repository") : setIntent(ex.intent)
                }
              >
                <span>
                  <span className="ex-title">{ex.title}</span>
                  <div className="ex-desc">{ex.description}</div>
                </span>
                <span className="ex-tag">{ex.demo ? "Run ShopFlow demo" : "Fill prompt"}</span>
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
