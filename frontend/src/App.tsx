import { useEffect, useState } from "react";
import { Link, NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { DashboardPage } from "./pages/DashboardPage";
import { NewWorkflowPage } from "./pages/NewWorkflowPage";
import { WorkflowHistoryPage } from "./pages/WorkflowHistoryPage";
import { WorkflowDetailPage } from "./pages/WorkflowDetailPage";
import { EvaluationPage } from "./pages/EvaluationPage";
import { GuardrailsPage } from "./pages/GuardrailsPage";
import { RepositoriesPage } from "./pages/RepositoriesPage";
import { RepositoryWorkspacePage } from "./pages/RepositoryWorkspacePage";
import { SettingsPage } from "./pages/SettingsPage";
import { MonitoringPage } from "./pages/MonitoringPage";
import { api } from "./services/api";
import type { AlertCounts } from "./types";

const navCls = ({ isActive }: { isActive: boolean }) => `top-tab${isActive ? " active" : ""}`;

function Icon({ name }: { name: string }) {
  const props = { width: 14, height: 14, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round" as const, strokeLinejoin: "round" as const, "aria-hidden": true };
  switch (name) {
    case "dashboard":
      return <svg {...props}><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /></svg>;
    case "new":
      return <svg {...props}><circle cx="12" cy="12" r="9" /><path d="M12 8v8M8 12h8" /></svg>;
    case "runs":
      return <svg {...props}><path d="M12 20V10M18 20V4M6 20v-4" /></svg>;
    case "repos":
      return <svg {...props}><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" /><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" /></svg>;
    case "eval":
      return <svg {...props}><path d="M3 3v18h18" /><path d="M7 14l4-4 4 4 5-6" /></svg>;
    case "monitoring":
      return <svg {...props}><path d="M22 12h-4l-3 9L9 3l-3 9H2" /></svg>;
    case "guardrails":
      return <svg {...props}><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" /></svg>;
    case "settings":
      return <svg {...props}><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></svg>;
    default:
      return null;
  }
}

function WorkflowNavLink() {
  const loc = useLocation();
  const isActive = loc.pathname.startsWith("/workflows");
  return (
    <NavLink to="/workflows" className={`top-tab${isActive ? " active" : ""}`}>
      <Icon name="runs" />
      <span>Workflow Runs</span>
    </NavLink>
  );
}

function ReposNavLink() {
  const loc = useLocation();
  const isActive = loc.pathname.startsWith("/repositories");
  return (
    <NavLink to="/repositories" className={`top-tab${isActive ? " active" : ""}`}>
      <Icon name="repos" />
      <span>Repositories</span>
    </NavLink>
  );
}

function AlertsNavLink({ open }: { open: AlertCounts | null }) {
  const count = open ? open.CRITICAL + open.WARNING : 0;
  return (
    <NavLink to="/monitoring" className={navCls}>
      <Icon name="monitoring" />
      <span>Monitoring &amp; Alerts</span>
      {count > 0 && (
        <span className={`nav-badge${open && open.CRITICAL > 0 ? " critical" : ""}`} title={`${count} open alert(s)`}>
          {count}
        </span>
      )}
    </NavLink>
  );
}

function App() {
  const [openAlerts, setOpenAlerts] = useState<AlertCounts | null>(null);
  const [health, setHealth] = useState<{ llm_provider: string; llm_mode: string; is_mock: boolean } | null>(null);
  const [repoCount, setRepoCount] = useState<number | null>(null);
  const [wfCount, setWfCount] = useState<number | null>(null);

  useEffect(() => {
    const loadAlerts = () => api.listAlerts(true).then((r) => setOpenAlerts(r.open)).catch(() => {});
    const loadMeta = () => {
      api.health().then(setHealth).catch(() => {});
      api.listManagedRepositories().then((r) => setRepoCount(r.length)).catch(() => {});
      api.listWorkflows().then((w) => setWfCount(w.length)).catch(() => {});
    };
    loadAlerts();
    loadMeta();
    const timer = setInterval(loadAlerts, 15000);
    return () => clearInterval(timer);
  }, []);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <div className="topbar-row">
            <Link to="/" className="brand-lockup">
              <span className="brand-icon" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 2L2 7l10 5 10-5-10-5z" />
                  <path d="M2 17l10 5 10-5" />
                  <path d="M2 12l10 5 10-5" />
                </svg>
              </span>
              <span className="brand-name">Intent2Deploy</span>
              <span className="brand-tag">AI DevOps</span>
            </Link>

            <div className="topbar-meta">
              {repoCount !== null && wfCount !== null && (
                <span className="topbar-stat-pill">
                  <span className="mono">{repoCount}</span> repos · <span className="mono">{wfCount}</span> workflows
                </span>
              )}
              {health && (
                <Link to="/settings" className={`topbar-mode-pill ${health.is_mock ? "mock" : "live"}`} title="Runtime LLM provider configuration">
                  <span className="mode-dot" />
                  <span className="mono">{health.llm_provider} · {health.llm_mode}</span>
                </Link>
              )}
              <Link to="/new-workflow" className="btn btn-primary btn-sm">
                + New Workflow
              </Link>
            </div>
          </div>

          <nav className="topbar-tabs" aria-label="Main navigation">
            <NavLink to="/" end className={navCls}>
              <Icon name="dashboard" />
              <span>Dashboard</span>
            </NavLink>
            <NavLink to="/new-workflow" className={navCls}>
              <Icon name="new" />
              <span>New Workflow</span>
            </NavLink>
            <WorkflowNavLink />
            <ReposNavLink />
            <NavLink to="/evaluation" className={navCls}>
              <Icon name="eval" />
              <span>Evaluation</span>
            </NavLink>
            <AlertsNavLink open={openAlerts} />
            <NavLink to="/guardrails" className={navCls}>
              <Icon name="guardrails" />
              <span>Guardrails &amp; Safety</span>
            </NavLink>
            <NavLink to="/settings" className={navCls}>
              <Icon name="settings" />
              <span>Settings</span>
            </NavLink>
          </nav>
        </div>
      </header>

      <main className="main-content">
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/new-workflow" element={<NewWorkflowPage />} />
          <Route path="/new" element={<Navigate to="/new-workflow" replace />} />
          <Route path="/workflows" element={<WorkflowHistoryPage />} />
          <Route path="/workflows/:id" element={<WorkflowDetailPage />} />
          <Route path="/repositories" element={<RepositoriesPage />} />
          <Route path="/repositories/:id" element={<RepositoryWorkspacePage />} />
          <Route path="/repository" element={<Navigate to="/repositories" replace />} />
          <Route path="/guardrails" element={<GuardrailsPage />} />
          <Route path="/evaluation" element={<EvaluationPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/monitoring" element={<MonitoringPage />} />
        </Routes>
      </main>
    </div>
  );
}

export default App;
