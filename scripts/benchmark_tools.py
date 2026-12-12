"""Measure controlled tool latency with only generated or checked-in synthetic CSVs."""

import argparse
from io import StringIO
from pathlib import Path
import json
import platform
import statistics
import time

import pandas as pd
import psutil

from workspace.csv_data import ParseConfig, parse_csv
from workspace.tools.charts import build_figure
from workspace.tools.contracts import ToolRequest
from workspace.tools.engine import ToolSession


def _generate() -> bytes:
    stream = StringIO()
    stream.write("order_id,order_date,channel,region,status,amount,quantity\n")
    for i in range(100_000):
        status = "paid" if i % 5 != 0 else "cancelled"
        amount = str(i % 1000) if i % 11 else ""
        stream.write(f"{i:08d},2026-06-{i % 14 + 1:02d},c{i % 4},r{i % 8},{status},{amount},1\n")
    return stream.getvalue().encode("utf-8")


def _run(dataset, scope: str) -> tuple[dict, dict]:
    context = ToolSession(dataset, scope)
    elapsed = {}

    def time_tool(name: str, params: dict):
        start = time.perf_counter()
        request = ToolRequest(dataset.identity.dataset_id, scope, name, 1, params)
        result = context.execute(request)
        elapsed[name] = round((time.perf_counter() - start) * 1000, 3)
        if result.error is not None:
            raise RuntimeError(result.error.code)
        return result

    selected = time_tool("filter_rows", {
        "date_window": {"field": "order_date", "start": "2026-06-01", "end": "2026-06-08"},
        "conditions": [{"field": "status", "op": "eq", "value": "paid"}],
    })
    measure = {"field": "amount", "operation": "sum", "numeric_type": "integer", "source_ref": selected.evidence_id}
    aggregate = time_tool("aggregate", measure | {"group_by": ["channel"], "sort": "value_desc"})
    time_tool("daily_series", measure | {"date_field": "order_date"})
    chart = time_tool("plot_result", {"source_ref": aggregate.evidence_id, "kind": "bar"})
    start = time.perf_counter()
    build_figure(chart.output.chart).to_json()
    elapsed["plotly_build_and_json"] = round((time.perf_counter() - start) * 1000, 3)
    return elapsed, {"selected_rows": selected.output.counts.selected_rows, "groups": aggregate.output.all_groups,
                     "amount_cents": aggregate.output.value}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=5)
    options = parser.parse_args()
    if options.repeats < 1:
        parser.error("repeats must be positive")
    root = Path(__file__).resolve().parents[1]
    samples = {"w1": (root / "tests" / "fixtures" / "w1_orders.csv").read_bytes(), "generated_100k": _generate()}
    report = {"environment": {"os": platform.platform(), "python": platform.python_version(),
                               "pandas": pd.__version__, "logical_cpus": psutil.cpu_count(),
                               "ram_bytes": psutil.virtual_memory().total}, "repeats": options.repeats, "samples": {}}
    for label, payload in samples.items():
        dataset = parse_csv(payload, ParseConfig())
        _, expected = _run(dataset, "warmup")
        trials = []
        for iteration in range(options.repeats):
            timings, result = _run(dataset, f"trial-{iteration}")
            if result != expected:
                raise AssertionError("Benchmark inputs produced inconsistent results")
            trials.append(timings)
        report["samples"][label] = {
            "bytes": len(payload), "shape": list(dataset.frame.shape), "result": expected,
            "trials_ms": trials, "median_ms": {key: round(statistics.median(v[key] for v in trials), 3) for key in trials[0]},
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
