"""Price finished benchmark runs from the per-call token counts stored in the benchmark database.

Runs recorded before cost was added have only total tokens in their .jsonl, but every model call's input and
output tokens are in `agent_events` (keyed by the run_id in each row). This prices them with the configured
prices (LLM_PRICE_INPUT_PER_MTOK / LLM_PRICE_OUTPUT_PER_MTOK) and writes `cost.json` beside each run.

    python -m app.benchmarks.cost_from_events RUN_DIR [RUN_DIR ...]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.benchmarks.runner import bench_database_url
from app.db.database import get_connection
from app.pricing import cost_usd, price_info


def price_run(directory: Path) -> dict:
    rows = []
    for path in sorted(directory.glob("*.jsonl")):
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    run_ids = [row["run_id"] for row in rows if row.get("run_id")]
    with get_connection(bench_database_url()) as connection:
        events = connection.execute(
            "SELECT run_id::text AS run_id, details FROM agent_events WHERE run_id::text = ANY(%s)", (run_ids,)
        ).fetchall()
    per_run: dict[str, list[int]] = {}
    for event in events:
        details = event["details"] or {}
        if isinstance(details.get("total_tokens"), (int, float)):
            totals = per_run.setdefault(event["run_id"], [0, 0])
            totals[0] += int(details.get("input_tokens") or 0)
            totals[1] += int(details.get("output_tokens") or 0)
    costs = [cost_usd(*per_run[run_id]) for run_id in run_ids if run_id in per_run]
    return {"directory": directory.name, "scenarios": len(rows), "priced_scenarios": len(costs),
            "input_tokens": sum(v[0] for v in per_run.values()), "output_tokens": sum(v[1] for v in per_run.values()),
            "cost_usd_total": round(sum(costs), 4) if costs else None,
            "cost_usd_per_scenario": round(sum(costs) / len(costs), 5) if costs else None, "price": price_info()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    for directory in parser.parse_args().directories:
        result = price_run(directory)
        (directory / "cost.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))


if __name__ == "__main__":
    main()
