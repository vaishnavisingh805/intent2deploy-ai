#!/usr/bin/env python3
"""Retrieval ablation / evaluation study.

Ground truth: each of the 21 benchmark tasks' pre-existing `expected_files`
field (evaluation/tasks/task_NNN.json), authored when the benchmark task
set was built — not relabeled or adjusted for this study.

This is a descriptive evaluation of the system's existing, already-fixed
retrieval configurations, not a tuning search: no weight combination is
fitted to this data and then evaluated on the same data. The hybrid
weights (SEMANTIC_WEIGHT=0.5, BM25_WEIGHT=0.3, PATH_WEIGHT=0.12,
SYMBOL_WEIGHT=0.08 in app/services/rag/retriever.py) were set by
engineering judgement before this study existed; this script only measures
them and three ablations against the same fixed task set. If a future
change proposes NEW weights chosen by looking at these results, that
proposal would need a held-out task split to avoid leakage — this
script's own numbers do not have that problem because nothing here is
fitted.

Metrics: Precision@K, Recall@K, Mean Reciprocal Rank (MRR), and wall-clock
latency per query, each averaged over the 21 tasks. nDCG is not reported:
the ground truth here is an unordered relevant-file SET per task (no
graded relevance), which nDCG does not add information over Precision/
Recall/MRR for.

Does not touch or depend on the four preserved benchmark result files.
Writes its own, separate output to evaluation/results/retrieval_ablation_<timestamp>.json
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.services.rag.indexer import index_repository  # noqa: E402
from app.services.rag.retriever import (  # noqa: E402
    BM25_WEIGHT,
    PATH_WEIGHT,
    SEMANTIC_WEIGHT,
    SYMBOL_WEIGHT,
    retrieve,
)

REPO_ROOT = PROJECT_ROOT / "demo-repository"
COLLECTION = "retrieval_ablation_study"
TASKS_DIR = PROJECT_ROOT / "evaluation" / "tasks"

#: (name, weights) — weights is (semantic, bm25, path, symbol) or None for
#: the real, currently-deployed hybrid configuration.
CONFIGS: list[tuple[str, tuple[float, float, float, float] | None]] = [
    ("hybrid_current", None),  # the actual production weights, unmodified
    ("bm25_only", (0.0, 1.0, 0.0, 0.0)),
    ("hash_only", (1.0, 0.0, 0.0, 0.0)),  # the "semantic" (feature-hashing) signal alone
    ("path_symbol_only", (0.0, 0.0, 0.6, 0.4)),
    # Leave-one-out ablations, renormalised over the remaining 3 signals
    # so each ablation's weights still sum to the same total as the
    # hybrid's 3 remaining signals (keeps scores on a comparable scale).
    ("hybrid_no_semantic", (0.0, 0.6, 0.24, 0.16)),
    ("hybrid_no_bm25", (0.714, 0.0, 0.171, 0.114)),
    ("hybrid_no_path_symbol", (0.625, 0.375, 0.0, 0.0)),
]


def load_tasks() -> list[dict]:
    tasks = []
    for f in sorted(TASKS_DIR.glob("task_*.json")):
        d = json.loads(f.read_text())
        if {"id", "intent", "expected_files"} <= d.keys() and d["expected_files"]:
            tasks.append(d)
    return tasks


def metrics_at_k(ranked_files: list[str], relevant: set[str], k: int) -> dict:
    top_k = ranked_files[:k]
    hits = [f for f in top_k if f in relevant]
    precision = len(hits) / k if k else 0.0
    recall = len(set(hits)) / len(relevant) if relevant else None
    rr = 0.0
    for rank, f in enumerate(ranked_files, start=1):
        if f in relevant:
            rr = 1.0 / rank
            break
    return {"precision": round(precision, 4), "recall": round(recall, 4) if recall is not None else None, "reciprocal_rank": round(rr, 4)}


def main() -> None:
    print(f"Indexing {REPO_ROOT} into collection '{COLLECTION}' ...")
    stats = index_repository(REPO_ROOT, COLLECTION)
    print(f"Indexed {stats.file_count} files, {stats.chunk_count} chunks.")

    tasks = load_tasks()
    print(f"Loaded {len(tasks)} tasks with non-empty expected_files (of 21 total).")

    K_VALUES = (5, 10)
    config_results: dict[str, dict] = {}

    for config_name, weights in CONFIGS:
        per_task = []
        for task in tasks:
            relevant = set(task["expected_files"])
            start = time.monotonic()
            results = retrieve(COLLECTION, task["intent"], top_k=max(K_VALUES), weights=weights)
            latency_ms = (time.monotonic() - start) * 1000
            ranked_files = list(dict.fromkeys(r.file for r in results))  # dedupe, preserve rank order
            row = {"task_id": task["id"], "latency_ms": round(latency_ms, 2), "n_relevant": len(relevant)}
            for k in K_VALUES:
                row[f"@{k}"] = metrics_at_k(ranked_files, relevant, k)
            per_task.append(row)

        def _mean(key_path):
            vals = [row[key_path[0]][key_path[1]] for row in per_task if row[key_path[0]][key_path[1]] is not None]
            return round(sum(vals) / len(vals), 4) if vals else None

        config_results[config_name] = {
            "weights_semantic_bm25_path_symbol": list(weights) if weights else [SEMANTIC_WEIGHT, BM25_WEIGHT, PATH_WEIGHT, SYMBOL_WEIGHT],
            "mean_latency_ms": round(sum(r["latency_ms"] for r in per_task) / len(per_task), 2),
            **{
                f"mean_precision@{k}": _mean((f"@{k}", "precision")) for k in K_VALUES
            },
            **{
                f"mean_recall@{k}": _mean((f"@{k}", "recall")) for k in K_VALUES
            },
            "mrr": round(sum(r[f"@{K_VALUES[-1]}"]["reciprocal_rank"] for r in per_task) / len(per_task), 4),
            "per_task": per_task,
        }
        print(f"{config_name}: P@5={config_results[config_name]['mean_precision@5']} "
              f"R@5={config_results[config_name]['mean_recall@5']} "
              f"P@10={config_results[config_name]['mean_precision@10']} "
              f"R@10={config_results[config_name]['mean_recall@10']} "
              f"MRR={config_results[config_name]['mrr']} "
              f"latency={config_results[config_name]['mean_latency_ms']}ms")

    out = {
        "timestamp": datetime.utcnow().isoformat(),
        "methodology_note": (
            "Descriptive evaluation of fixed, already-deployed retrieval configurations "
            "against each task's pre-existing expected_files ground truth. No weights are "
            "fitted to this data; a future weight CHANGE proposed from these results would "
            "need a held-out task split, which this evaluation itself does not need."
        ),
        "repository": str(REPO_ROOT),
        "n_tasks_evaluated": len(tasks),
        "n_tasks_total_in_benchmark": 21,
        "k_values": list(K_VALUES),
        "configs": config_results,
    }
    results_dir = PROJECT_ROOT / "evaluation" / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    out_file = results_dir / f"retrieval_ablation_{datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')}.json"
    out_file.write_text(json.dumps(out, indent=2))
    print(f"\nFull results written to {out_file}")


if __name__ == "__main__":
    main()
