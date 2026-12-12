"""CLI for the Phase 05 frozen benchmark. The paid route requires explicit authorization."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from workspace.evaluation.catalog import CASES
from workspace.evaluation.live import atomic, run as live, utc
from workspace.evaluation.offline import evaluate
from workspace.evaluation.records import COMPOSITE,HISTORY,history,load,manifest,render_markdown,report_of,save

_OFFICIAL="phase05-official"
_REGRESSION="phase05b-official"
_SCORING_FILES=("workspace/evaluation/catalog.py","workspace/evaluation/judging.py",
                "workspace/evaluation/offline.py")


def _same_standard(original, current):
    return (all(original[key]==current[key] for key in ("catalog_sha256","fixtures","parse_config",
                                  "output_contract_sha256","weekly_contract_version","workflow_format","model","mode",
                                  "budget_per_task","budget_total"))
            and all(original["sources"][path]==current["sources"][path] for path in _SCORING_FILES))


def _offline(cases):
    results=[]
    for case in cases:
        start=perf_counter()
        try:
            row=evaluate(case)
            passed=bool(row["checks"]) and all(row["checks"].values())
            row["status"]="passed" if passed else "failed"
            row["classification"]="deterministic" if passed and case.group=="T" else "simulated" if passed else "assertion"
        except Exception as exc:
            row={"status":"failed","classification":"system","model_requests":0,"checks":{},
                 "actual":{"exception":type(exc).__name__,"detail":str(exc)[:250]}}
        row.update(task_id=case.task_id,group=case.group,expected=case.expected,latency_ms=round((perf_counter()-start)*1000))
        results.append(row)
        print(f"{case.task_id} {row['status']} ({row['classification']})",flush=True)
    return results


def _select(group,task):
    if task:
        return [CASES[task]] if group is None or group==CASES[task].group else []
    return [case for case in CASES.values() if case.group in (group or "TM")]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    launch=sub.add_parser("run")
    launch.add_argument("--group",choices="TME")
    launch.add_argument("--task",choices=CASES)
    launch.add_argument("--authorize-real",action="store_true")
    launch.add_argument("--reliability-regression",action="store_true",
                        help="Use the separate Phase 05B full-suite authorization and ledger.")
    launch.add_argument("--offline-baseline")
    launch.add_argument("--output",type=Path)
    ls=sub.add_parser("history")
    show=sub.add_parser("show")
    show.add_argument("run_id")
    export=sub.add_parser("export")
    export.add_argument("run_id")
    export.add_argument("output",type=Path)
    args=parser.parse_args()
    if args.command=="history":
        print("\n".join(history()))
        return
    if args.command=="show":
        print(render_markdown(load(args.run_id)))
        return
    if args.command=="export":
        save(load(args.run_id),args.output)
        return
    cases=_select(args.group,args.task)
    if not cases:
        parser.error("Group and task do not match.")
    real=cases[0].group=="E"
    if real!=args.authorize_real or real and not args.offline_baseline:
        parser.error("E requires --authorize-real and a completed --offline-baseline. Offline does not use this flag.")
    if args.reliability_regression and (not real or args.task):
        parser.error("The authorized Phase 05B regression must include all ten E tasks.")
    meta=manifest()
    if real:
        baseline=load(args.offline_baseline)
        prerequisites={case.task_id for case in CASES.values() if case.group!="E"}
        observed={row["task_id"] for row in baseline["tasks"] if row["status"]=="passed" and row["group"]!="E"}
        if baseline["manifest"]["fingerprint"]!=meta["fingerprint"] or observed!=prerequisites:
            parser.error("All 30 offline tasks must pass against this exact fingerprint before the paid run.")
        # One exclusive ledger per intervention. The original run and exports are kept in place.
        run_id=_OFFICIAL
        if args.reliability_regression:
            original=load(_OFFICIAL)["manifest"]
            if not _same_standard(original,meta):
                parser.error("Phase 05B must use the original benchmark, scoring rules and authorization limits.")
            if args.output and args.output.resolve().is_relative_to(
                    (Path(__file__).resolve().parents[1]/"phase05_docs").resolve()):
                parser.error("Phase 05B exports require a separate directory.")
            run_id=_REGRESSION
        folder=HISTORY/run_id
        if (folder/"REAL_MODEL_RECEIPTS.json").exists() or run_id in history():
            parser.error("The one authorized run already has a ledger. Read or export it instead.")
        raw=asyncio.run(live(cases,meta,folder,lambda:manifest()["fingerprint"]==meta["fingerprint"]))
        report=report_of(run_id,raw["started_at"],meta,[*baseline["tasks"],*raw["tasks"]],raw["rows"])
        atomic(folder/COMPOSITE,report)
        if args.output:
            args.output.mkdir(parents=True,exist_ok=True)
            atomic(args.output/"REAL_MODEL_RECEIPTS.json",raw)
            for path in folder.glob("E*_WORKFLOW_REPORT.md"):
                (args.output/path.name).write_bytes(path.read_bytes())
    else:
        run_id=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")+"-offline-"+uuid4().hex[:6]
        report=report_of(run_id,utc(),meta,_offline(cases),[])
        atomic(HISTORY/run_id/COMPOSITE,report)
    if args.output:
        save(report,args.output)
    print(run_id,flush=True)
    if any(item["status"]!="passed" for item in report["tasks"] if item["task_id"] in {c.task_id for c in cases}):
        raise SystemExit(1)


if __name__=="__main__":
    main()
