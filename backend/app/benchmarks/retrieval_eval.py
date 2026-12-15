"""Retrieval quality on a small labelled query set: hashed vs neural embeddings, with and without a reranker.

    python -m app.benchmarks.retrieval_eval --out /tmp/retrieval.json

Metrics over the in-scope queries: hit@1, hit@3, MRR. Over the out-of-scope queries: how often retrieval
correctly returns nothing. The labels are developer-written (see the file's note), so this shows relative
differences on a tiny corpus (7 documents), not general retrieval quality.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.benchmarks.runner import BACKEND_ROOT, bench_database_url, prepare_database
from app.core.config import settings
from app.rag.ingest import ingest_directory
from app.rag.repository import KnowledgeRepository

QUERIES = BACKEND_ROOT / "benchmarks" / "retrieval" / "queries.json"
CONFIGS = [
    ("hashed", "hashed", "", "hybrid"),
    ("hashed-semantic-only", "hashed", "", "semantic"),
    ("dense", "fastembed", "", "hybrid"),
    ("dense-semantic-only", "fastembed", "", "semantic"),
    ("dense+rerank", "fastembed", "Xenova/ms-marco-MiniLM-L-6-v2", "hybrid"),
]


def _set(name: str, value: str) -> None:
    object.__setattr__(settings, name, value)  # Settings is frozen; this is a controlled eval-only override


def evaluate() -> dict:
    queries = json.loads(QUERIES.read_text(encoding="utf-8"))["queries"]
    url = bench_database_url()
    prepare_database(url)
    knowledge = Path(settings.knowledge_dir) if settings.knowledge_dir else BACKEND_ROOT.parent / "knowledge"
    results = {}
    for label, provider, reranker, mode in CONFIGS:
        _set("embedding_provider", provider)
        _set("reranker_model", reranker)
        ingest_directory(knowledge, url)
        repository = KnowledgeRepository(url)
        hit1 = hit3 = 0
        reciprocal = 0.0
        empty_ok = 0
        scoped = [q for q in queries if q["expected"]]
        unscoped = [q for q in queries if not q["expected"]]
        details = []
        for item in queries:
            rows = repository.search(item["q"], top_k=3, mode=mode)
            sources = [row["source"] for row in rows]
            details.append({"q": item["q"], "returned": sources})
            if item["expected"]:
                ranks = [index for index, source in enumerate(sources, 1) if source in item["expected"]]
                if ranks:
                    hit3 += 1
                    hit1 += ranks[0] == 1
                    reciprocal += 1 / ranks[0]
            else:
                empty_ok += not sources
        results[label] = {
            "hit@1": round(hit1 / len(scoped), 3), "hit@3": round(hit3 / len(scoped), 3),
            "mrr": round(reciprocal / len(scoped), 3),
            "off_topic_returns_nothing": round(empty_ok / len(unscoped), 3),
            "in_scope_queries": len(scoped), "off_topic_queries": len(unscoped), "details": details,
        }
        print(label, {k: v for k, v in results[label].items() if k != "details"}, flush=True)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.write_text(json.dumps(evaluate(), indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
