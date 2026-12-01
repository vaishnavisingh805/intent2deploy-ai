# Architecture

## Overview

Intent2Deploy AI coordinates repository intelligence (RAG), LLM planning,
code generation, AI-assisted testing, sandboxed validation, bounded
failure repair, independent verification (Test Trust, Chaos Engineering),
guardrails and delivery gating, and Git/GitHub automation behind explicit
human approval checkpoints.

```mermaid
flowchart TD
    A[Developer Intent] --> B[Repository Indexing]
    B --> C[Hybrid Retrieval\nsemantic + BM25 + path + symbol]
    C --> D[LLM Planning\nPydantic-validated JSON]
    D --> E{Human Approval:\nPlan}
    E -- rejected --> D
    E -- approved --> F[Code-Change Generation\nunified diff]
    F --> G{Human Approval:\nDiff}
    G -- rejected --> F
    G -- approved --> H[Apply patch in\nisolated workspace]
    H --> I[Test Generation]
    I --> J[Sandboxed Validation\nsyntax/lint/type-check/tests/coverage/security/build]
    J -- fail --> K[Failure Diagnosis]
    K --> L[Bounded Repair Loop\nmax 2 attempts]
    L --> J
    J -- pass --> R[Test Trust Evidence Gate\ncoverage/mutation/regression/property tests]
    R --> S{Risk Tier:\nelevated or critical?}
    S -- yes --> T[Chaos Engineering\nbaseline/fault/recovery]
    S -- no --> U[Guardrails + Readiness Assessment]
    T --> U
    U --> V[CI/CD Delivery Gate\n5 states]
    V --> M{Human Approval:\nCommit}
    M -- approved --> N[Git Branch + Commit]
    N --> O{Human Approval:\nPush / PR}
    O -- approved --> P[GitHub Actions CI]
    P --> Q[Final Report + Evidence Trace]
```

## Components

| Layer | Technology | Location |
|---|---|---|
| API | FastAPI, Pydantic | `backend/app/api/` |
| Persistence | SQLModel over SQLite | `backend/app/models/` |
| Repository indexing | LangChain text splitters + custom AST/regex chunking | `backend/app/services/rag/` |
| Vector store | ChromaDB (deterministic offline hashing embedding by default) | `backend/app/services/rag/vectorstore.py` |
| Retrieval | Hybrid: semantic + BM25 + path + symbol, merged/reranked | `backend/app/services/rag/retriever.py` |
| Prompt library | Versioned Markdown+YAML prompt templates | `backend/prompts/` |
| LLM providers | Anthropic / OpenAI / Local (mock) behind one interface | `backend/app/services/providers/` |
| Planning | Structured JSON plan, evidence-validated | `backend/app/services/planner/` |
| Code generation | Structured diff proposals, safety-limited | `backend/app/services/codegen/` |
| Test generation | Framework-matching generated tests | `backend/app/services/testing/` |
| Validation | Sandboxed, allowlisted command execution; CI-style stages (dependency install, syntax, lint, type-check, tests+coverage, security, Docker build, artifact re-verification) | `backend/app/services/validation/` |
| Test Trust | Independent evidence gate: changed-line coverage, AST mutation testing, baseline-relative regression classification, Hypothesis property tests, deterministic test-quality rules | `backend/app/services/verification/` |
| Chaos Engineering | Real fault injection (process-kill, burst-load, dependency faults) with baseline/fault/recovery measurement and a safety envelope that excludes production | `backend/app/services/chaos/` |
| Guardrails | 8-category control plane (Security, Infrastructure, CI/CD, Deployment, Cost, AI/LLM, Input, Output) | `backend/app/services/guardrails/` |
| Readiness / delivery gate | Composite production-readiness checklist; 5-state delivery gate (READY/READY_WITH_WARNINGS/BLOCKED/INCONCLUSIVE/NOT_RUN) wrapping readiness + environment + artifact checks | `backend/app/services/readiness/`, `backend/app/services/delivery_gate.py`, `backend/app/services/environment_config.py` |
| Git / GitHub | GitPython + PyGithub, gated by approval | `backend/app/services/git/`, `backend/app/services/github/` |
| Orchestration | Workflow state machine + audit trail | `backend/app/services/orchestrator.py`, `state_machine.py` |
| Evaluation | Benchmark tasks + runner | `evaluation/`, `scripts/run_evaluation.py` |
| Frontend | React + Vite + TypeScript | `frontend/src/` |

## Workflow State Machine

State transitions are enforced centrally in
`backend/app/services/state_machine.py` against the explicit allowlist in
`backend/app/models/enums.py::ALLOWED_TRANSITIONS`. Any transition not in
that table is rejected with an error rather than silently applied — this
is what prevents, for example, a commit from happening before a diff has
been approved.

## Safety-critical boundaries

1. **No LLM output is trusted directly.** Every structured call goes
   through `app/core/llm_reliability.py`, which parses JSON, validates it
   against a Pydantic schema, and retries (bounded) on failure.
2. **No file path outside a repository's own directory is ever touched**
   — enforced in `app/core/security.py::validate_repository_path`.
3. **No command outside a fixed allowlist is ever executed** — enforced
   in `app/core/security.py::validate_command` and
   `app/services/validation/sandbox.py`.
4. **No workspace mutation happens before the Diff Approval checkpoint**,
   and no git push/PR happens before the External Action checkpoint —
   enforced in `app/services/orchestrator.py`.
5. **No chaos experiment ever targets production**, regardless of risk
   tier or approval — enforced unconditionally in
   `app/services/chaos/safety.py`, independent of any human decision.
6. **An unmeasured Test Trust metric is never treated as a pass or a
   failure** — it is reported `available=False` with a reason, so a gate
   decision can never be based on a silently assumed value — enforced in
   `app/services/verification/gate.py`.
