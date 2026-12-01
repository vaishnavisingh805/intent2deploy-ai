"""Central application configuration, loaded from environment variables.

Never hardcode secrets here. All values have safe local-development
defaults so the app runs out of the box in mock mode.
"""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), extra="ignore")

    app_env: str = "development"

    # LLM provider abstraction
    llm_provider: str = "anthropic"  # anthropic | openai | local
    llm_mode: str = "mock"  # mock | live
    model_name: str = "claude-sonnet-5"
    anthropic_api_key: str = ""
    openai_api_key: str = ""

    # GitHub
    github_token: str = ""
    github_owner: str = ""
    github_repo: str = ""

    # Vector store
    vector_store: str = "chroma"
    chroma_persist_dir: str = str(PROJECT_ROOT / "chroma_data")

    # Database
    database_url: str = f"sqlite:///{PROJECT_ROOT / 'intent2deploy.db'}"

    # Safety limits
    max_files_changed: int = 15
    max_patch_lines: int = 1000
    max_repair_attempts: int = 2
    command_timeout_seconds: int = 120

    # A generated project is larger than an ordinary change (app + tests +
    # CI + Docker files), so it has its own file limit.
    max_greenfield_files: int = 25

    # Containerization: build each project's Docker image during validation
    # when a Docker daemon is reachable (skipped, and reported, otherwise).
    docker_validation: bool = True
    docker_build_timeout_seconds: int = 900

    # Production verification (validation stages prod_*): boot the app the
    # way it ships and test the running service over HTTP — smoke, API
    # contract, hostile input, load and restart.
    production_validation: bool = True
    prod_boot_timeout_seconds: int = 60
    prod_load_requests: int = 300
    prod_load_concurrency: int = 20
    prod_p95_budget_ms: int = 1000

    # Zero-downtime deployments (staging preview): a new release starts next to
    # the live one and only takes traffic after passing live checks; a hot
    # standby copy takes over at once if the live one fails; a watchdog keeps
    # checking and heals. Failures raise alerts — they never take the site down.
    monitor_enabled: bool = True
    monitor_interval_seconds: float = 10.0
    monitor_failure_threshold: int = 2  # consecutive failed checks before healing
    standby_replica: bool = True
    rollback_window_seconds: int = 900  # the previous release stays warm this long
    # Optional: Slack/Teams/any incoming-webhook URL that alerts are POSTed to.
    alert_webhook_url: str = ""

    # ---- Test Trust framework (Part 3/4) ----------------------------------
    # Independent verification of AI-generated code and tests: per-test
    # results, changed-line coverage, property-based tests, mutation
    # testing and the evidence-based trust gate.
    test_trust_enabled: bool = True
    test_trust_timeout_seconds: int = 600

    # Mutation testing: deliberately break the changed lines and check
    # whether the tests notice. Always runs in a throwaway copy of the
    # workspace, never in the original repository.
    mutation_testing_enabled: bool = True
    mutation_max_mutants: int = 24
    mutation_budget_seconds: int = 420  # wall-clock ceiling for one session
    mutation_per_mutant_timeout_seconds: int = 90

    # Property-based testing (Hypothesis): invariants whose inputs are
    # generated independently of the implementation.
    property_testing_enabled: bool = True

    # ---- Chaos engineering (Part 5/6) -------------------------------------
    # Real fault injection against a locally running copy of the service.
    chaos_enabled: bool = True
    # Environments an experiment may ever target. Production is absent by
    # design and cannot be added through this list alone.
    chaos_allowed_environments: str = "local,sandbox,test,staging,production-simulation"
    chaos_max_duration_seconds: float = 60.0      # hard cap per experiment
    chaos_max_concurrency: int = 20               # cap on injected load
    chaos_max_requests: int = 400                 # cap on requests per phase
    chaos_phase_requests: int = 60                # requests per measurement window
    chaos_recovery_timeout_seconds: float = 45.0  # how long recovery may take
    # High-risk experiments (process kill, resource pressure) need an
    # explicit human approval before they run.
    chaos_require_approval_for_high_risk: bool = True

    # AI-DevOps guardrail limits — INFRASTRUCTURE category
    max_blast_radius_files: int = 8

    # AI-DevOps guardrail limits — COST category. Token/dollar figures are
    # ESTIMATES (see Workflow.llm_estimated_tokens); mock mode has no real
    # provider billing API to read exact usage from.
    max_llm_calls_per_workflow: int = 12
    max_llm_estimated_tokens_per_workflow: int = 60_000
    workflow_cost_budget_usd: float = 1.00
    cost_per_1k_tokens_usd: float = 0.01  # generic fallback rate; not provider-specific pricing

    # Workspaces
    workspaces_dir: str = str(PROJECT_ROOT / "workspaces")

    # Local cache for repositories cloned from a GitHub URL (New Workflow
    # "GitHub Repository" input). Read-only clones used for indexing/RAG/
    # codegen only — never a push target.
    cloned_repos_dir: str = str(PROJECT_ROOT / "cloned_repos")

    # Filesystem roots the Repository Manager may create/connect local
    # repositories under (comma-separated absolute paths). Empty = the
    # current user's home directory plus the bundled demo repository. Under
    # Docker the container only sees its own filesystem, so host folders
    # must be bind-mounted and listed here (e.g. ALLOWED_REPO_ROOTS=/repos).
    allowed_repo_roots: str = ""

    # Integration branch for the feature-branch workflow: feature PRs merge
    # into it first, it can be run/previewed, and it is promoted to main via
    # a release PR. Empty = feature PRs target main directly.
    staging_branch: str = "staging"

    # Optional external automation adapter (Sweep.dev)
    sweep_api_key: str = ""

    # Comma-separated CORS origins (e.g. https://intent2deploy-frontend.onrender.com)
    cors_origins: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        origins: list[str] = []
        for raw in self.cors_origins.split(","):
            origin = raw.strip().rstrip("/")
            if not origin:
                continue
            if not origin.startswith(("http://", "https://")):
                origin = f"https://{origin}"
            origins.append(origin)
        return origins

    @property
    def repo_roots(self) -> list[Path]:
        if self.allowed_repo_roots.strip():
            return [Path(p.strip()).expanduser() for p in self.allowed_repo_roots.split(",") if p.strip()]
        return [Path.home(), PROJECT_ROOT / "demo-repository"]

    @property
    def is_mock(self) -> bool:
        return self.llm_mode.lower() != "live"


settings = Settings()
