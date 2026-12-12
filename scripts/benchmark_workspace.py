"""Repeatable fresh-process benchmarks using generated CSVs and no model client."""

import argparse
import io
import json
import platform
import statistics
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import pandas as pd
import psutil

from workspace import csv_data

CASES = ("ordinary", "wide", "long_text", "high_cardinality")


def fixture(case: str) -> bytes:
    output = io.BytesIO()
    if case == "ordinary":
        output.write(b"order_id,order_date,channel,category,amount,quantity\n")
        for i in range(100_000):
            amount = str(i % 1301) if i % 13 else ""
            output.write(f"{i:08d},2026-06-{i % 7 + 1:02d},web,group{i % 11},{amount},{i % 8}\n".encode())
    elif case == "wide":
        output.write((",".join(f"metric_{i:02}" for i in range(50)) + "\n").encode())
        lines = [(",".join(str((i + j) % 149) for j in range(50)) + "\n").encode() for i in range(149)]
        for i in range(100_000):
            output.write(lines[i % len(lines)])
    elif case == "long_text":
        output.write(b"record_id,description,amount\n")
        for i in range(30_000):
            output.write(f"{i:08d},record{i:08d}{'x' * 805},{i % 100}\n".encode())
    else:
        output.write(b"record_id,category,source,amount\n")
        for i in range(100_000):
            output.write(f"{i:08d},category-{i:08d},source-{i % 809:03d},{i % 399}\n".encode())
    return output.getvalue()


def measure(case: str) -> dict:
    payload = fixture(case)
    process = psutil.Process()
    baseline = process.memory_info().rss
    peak = baseline
    stop = threading.Event()

    def sample_rss() -> None:
        nonlocal peak
        while not stop.is_set():
            peak = max(peak, process.memory_info().rss)
            stop.wait(0.002)

    csv_seconds = 0.0
    reader = csv_data._read_frame

    def timed_reader(*args, **kwargs):
        nonlocal csv_seconds
        started = time.perf_counter()
        frame = reader(*args, **kwargs)
        csv_seconds = time.perf_counter() - started
        return frame

    sampler = threading.Thread(target=sample_rss)
    sampler.start()
    try:
        started = time.perf_counter()
        with patch.object(csv_data, "_read_frame", timed_reader):
            dataset = csv_data.parse_csv(payload, csv_data.ParseConfig())
        total_seconds = time.perf_counter() - started
        memory = process.memory_info()
    finally:
        stop.set()
        sampler.join()

    peak = max(peak, memory.rss)
    return {
        "case": case, "bytes": len(payload), "rows": len(dataset.frame), "columns": len(dataset.fields),
        "csv_ms": round(csv_seconds * 1000, 2), "total_ms": round(total_seconds * 1000, 2),
        "baseline_rss_bytes": baseline, "sampled_peak_rss_bytes": peak, "sampled_rss_delta_bytes": peak - baseline,
        "process_lifetime_peak_working_set_bytes": getattr(memory, "peak_wset", None),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--worker", choices=CASES)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(measure(args.worker)))
        return
    if args.repeats < 1:
        parser.error("repeats must be at least 1")
    summary = {
        "environment": {"os": platform.platform(), "python": platform.python_version(), "pandas": pd.__version__,
                        "logical_cpus": psutil.cpu_count(), "ram_bytes": psutil.virtual_memory().total},
        "repeats_per_case": args.repeats, "cases": {},
    }
    for case in CASES:
        trials = []
        for _ in range(args.repeats):
            output = subprocess.check_output([sys.executable, "-B", "-m", "scripts.benchmark_workspace", "--worker", case])
            trials.append(json.loads(output))
        summary["cases"][case] = {
            "trials": trials,
            "median_csv_ms": statistics.median(trial["csv_ms"] for trial in trials),
            "median_total_ms": statistics.median(trial["total_ms"] for trial in trials),
            "max_sampled_peak_rss_bytes": max(trial["sampled_peak_rss_bytes"] for trial in trials),
        }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
