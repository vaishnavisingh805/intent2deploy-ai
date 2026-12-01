import { Component, type ErrorInfo, type ReactNode } from "react";

/**
 * Top-level render-error boundary. Without this, an unexpected throw
 * during render (a genuine bug, not an API error — those are already
 * caught per-page) unmounts the whole React tree and the user sees a
 * blank page with nothing but a console stack trace. This renders a
 * visible fallback instead and still logs the real error to the
 * console — it does not suppress or hide anything, it only prevents a
 * silent blank screen.
 */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Unhandled error in component tree:", error, info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="empty-state" style={{ margin: 24 }}>
        <h3>Something went wrong rendering this page</h3>
        <p style={{ color: "var(--text-muted)" }}>
          {this.state.error.message || "An unexpected error occurred."}
        </p>
        <p style={{ fontSize: 12, color: "var(--text-muted)" }}>
          See the browser console for the full stack trace.
        </p>
        <button className="btn" onClick={() => this.setState({ error: null })}>
          Try again
        </button>
      </div>
    );
  }
}
