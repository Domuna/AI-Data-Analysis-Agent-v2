"""Frozen run identity, structured results, and shared read-only exports."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from decimal import Decimal
import csv
import hashlib
from io import StringIO
import json
from pathlib import Path
import platform

from workspace.agent.answer import CLARIFICATIONS, _ANSWER
from workspace.agent.policy import restricted_definitions
from workspace.agent.runner import SYSTEM
from workspace.csv_data import ParseConfig
from workspace.evaluation.catalog import CASES, ROOT, SUITE, fixture_sha
from workspace.tools.contracts import canonical_json
from workspace.tools.engine import native_tool_definitions
from workspace.weekly_contract import CONTRACT_VERSION

HISTORY = ROOT/".workspace"/"evaluation"
COMPOSITE = "benchmark.json"
FORMAL_ARCHIVES = {
    "phase05-official": ROOT / "phase05_docs" / "BENCHMARK_RESULTS.json",
    "phase05b-official": ROOT / "phase05b_docs" / "BENCHMARK_RESULTS.json",
}


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()


def manifest():
    from workspace.evaluation.live import BUDGET, MODEL, USD_CAP, MAX_INPUT, MAX_OUTPUT, MAX_REQUESTS, PRICE, PRIOR

    runtime = [ROOT/"app.py", ROOT/"requirements.txt", ROOT/"phase00_audit"/"EVALUATION_PLAN.md", PRIOR]
    for name in ("workspace","scripts","tests"):
        runtime.extend(path for path in (ROOT/name).rglob("*.py"))
    code={path.relative_to(ROOT).as_posix():hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(runtime)}
    fixtures={f:fixture_sha(f) for f in sorted({f for case in CASES.values() for f in case.fixtures})}
    catalog=[asdict(case)|{"group":case.group,"fixture_sha256":{f:fixtures[f] for f in case.fixtures}}
             for case in CASES.values()]
    cfg={"suite":SUITE,"runtime_revision":"phase06-release-candidate-v1",
         "code_sha256":_hash(code),"sources":code,"prompt_sha256":_hash(SYSTEM),
         "native_tool_sha256":_hash(restricted_definitions(native_tool_definitions())),
         "output_contract_sha256":_hash([_ANSWER.schema,CLARIFICATIONS]),"weekly_contract_version":CONTRACT_VERSION,
         "workflow_format":1,"catalog_sha256":_hash(catalog),"fixtures":fixtures,"catalog":catalog,
         "parse_config":asdict(ParseConfig()),"model":MODEL,"mode":"non-thinking","budget_per_task":asdict(BUDGET),
         "budget_total":{"requests":MAX_REQUESTS,"input_reserve":MAX_INPUT,"output_reserve":MAX_OUTPUT,
                         "usd":str(USD_CAP),"peak_rates_million":list(map(str,PRICE))},"python":platform.python_version()}
    return json.loads(canonical_json(cfg))|{"fingerprint":_hash(cfg)}


def aggregate(tasks,receipts):
    result={}
    for group in "TME":
        cases=[r for r in tasks if r["group"]==group]
        if not cases:
            continue
        tally=Counter(r["status"] for r in cases)
        by_error=Counter(r["classification"] for r in cases if r["status"]!="passed")
        tool_rows=[]
        for case in cases:
            actual=case.get("actual") or {}
            tool_rows.extend(case.get("tools",actual.get("tools",[])))
        legal=sum(item["status"] in ("ok","empty") for item in tool_rows)
        requested=sum(len(row.get("requested_tools",[])) for row in receipts) if group=="E" else len(tool_rows)
        consumed=[r for r in receipts if r.get("wire")] if group=="E" else []
        usage=[r for r in consumed if "input_tokens" in r]
        cache=[r for r in usage if r.get("cache_hit") is not None]
        first=sum(r["classification"]=="first_answer" for r in cases) if group=="E" else None
        stats={"planned":{"T":16,"M":14,"E":10}[group],"reported":len(cases),
               "passed":tally["passed"],"failed":tally["failed"],"skipped":tally["skipped"],"blocked":tally["blocked"],
               "pass_rate":{"numerator":tally["passed"],"denominator":len(cases)},
               "first_answer_rate":{"numerator":first,"denominator":len(cases)} if first is not None else None,
               "repaired_passes":sum(r["classification"]=="repaired" for r in cases) if group=="E" else None,
               "tools_attempted":requested,"tools_dispatched":sum(row.get("executed",False) for row in tool_rows),
               "legal_tool_rate":{"numerator":legal,"denominator":requested},
               "task_elapsed_ms":sum(r.get("latency_ms",0) for r in cases),
               "wire_requests":len(consumed),"mock_requests":sum(r.get("mock_requests",0) for r in cases),
               "request_elapsed_ms":sum(r["latency_ms"] for r in consumed),
               "input_tokens":sum(r["input_tokens"] for r in usage),
               "output_tokens":sum(r["output_tokens"] for r in usage),
               "usage_unknown_requests":len(consumed)-len(usage),
               "cache_hit_tokens":sum(r["cache_hit"] for r in cache),
               "cache_miss_tokens":sum(r["cache_miss"] for r in cache),
               "cache_unknown_requests":len(consumed)-len(cache),
               "estimated_peak_usd_known":str(sum((Decimal(r["estimated_peak_usd"]) for r in usage),Decimal(0))),
               "errors":dict(by_error)}
        result[group]=stats
    return result


def _md(text):
    return str(text).replace("\\","\\\\").replace("|",r"\|").replace("\n"," ").replace("<","&lt;")


def render_markdown(report):
    meta=report["manifest"]
    lines=["# Phase 05 正式评测结果","",f"评测运行 {report['run_id']} · {report['timestamp']}", "",
           f"锁定指纹 {meta['fingerprint']} · 套件 {meta['suite']}","",
           "| 分组 | 通过 / 已记录（计划） | 失败 | 阻断 | 跳过 | 首答通过 | 修正后通过 | 合法工具 / 请求 |",
           "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for group,s in report["summary"].items():
        first=s["first_answer_rate"]
        first_text=f"{first['numerator']}/{first['denominator']}" if first else "—"
        tools=s["legal_tool_rate"]
        lines.append(f"| {group} | {s['passed']}/{s['reported']}（{s['planned']}） | {s['failed']} | {s['blocked']} | "
                     f"{s['skipped']} | {first_text} | {s['repaired_passes'] if first else '—'} | "
                     f"{tools['numerator']}/{tools['denominator']} |")
    lines+=["","| 分组 | 任务累计 ms | 真实 / Mock 请求 | 请求累计 ms | 输入 / 输出 Token（已知） | 缓存命中 / 未命中（已知） | 未知用量 / 未知缓存请求 | USD 高峰估算（已知） |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for group,s in report["summary"].items():
        lines.append(f"| {group} | {s['task_elapsed_ms']} | {s['wire_requests']}/{s['mock_requests']} | {s['request_elapsed_ms']} | "
                     f"{s['input_tokens']}/{s['output_tokens']} | {s['cache_hit_tokens']}/{s['cache_miss_tokens']} | "
                     f"{s['usage_unknown_requests']}/{s['cache_unknown_requests']} | {s['estimated_peak_usd_known']} |")
    lines += ["","未查询账户账单。小样本不报告可泛化的尾部延迟。",
              "","| 任务 | 结果 | 分类 | 预期 | 真实请求 | 耗时 ms |","| --- | --- | --- | --- | ---: | ---: |"]
    for item in report["tasks"]:
        spec=CASES[item["task_id"]]
        lines.append(f"| {item['task_id']} | {item['status']} | {_md(item['classification'])} | {_md(spec.expected)} | "
                     f"{item['model_requests']} | {item['latency_ms']} |")
    lines += ["","分组失败分布"]
    for group,s in report["summary"].items():
        counts=s["errors"]
        lines.append(f"- {group} · "+(", ".join(f"{key} {count}" for key,count in counts.items()) or "无"))
    return "\n".join(lines)+"\n"


def render_csv(report):
    s=StringIO(newline="")
    cols=["task_id","group","status","classification","model_requests","mock_requests","latency_ms",
          "input_tokens","output_tokens","cache_hit","cache_miss","known_estimated_peak_usd","unknown_usage_requests",
          "unknown_cache_requests","expected","checks"]
    writer=csv.DictWriter(s,cols,lineterminator="\n")
    writer.writeheader()
    for task in report["tasks"]:
        wire=[r for r in report.get("requests",[]) if r["task_id"]==task["task_id"] and r.get("wire")]
        row={k:task.get(k,0) for k in cols if k in task}
        row.update(input_tokens=sum(r.get("input_tokens",0) for r in wire),
                   output_tokens=sum(r.get("output_tokens",0) for r in wire),
                   cache_hit=sum(r.get("cache_hit") or 0 for r in wire),cache_miss=sum(r.get("cache_miss") or 0 for r in wire),
                   known_estimated_peak_usd=str(sum((Decimal(r.get("estimated_peak_usd","0")) for r in wire),Decimal(0))),
                   unknown_usage_requests=sum("input_tokens" not in r for r in wire),
                   unknown_cache_requests=sum(r.get("cache_hit") is None for r in wire),
                   expected=CASES[task["task_id"]].expected,checks=json.dumps(task["checks"],ensure_ascii=False))
        writer.writerow(row)
    return s.getvalue()


def report_of(run_id,timestamp,meta,tasks,requests):
    return {"schema_version":1,"run_id":run_id,"timestamp":timestamp,"manifest":meta,"tasks":tasks,
            "requests":requests,"summary":aggregate(tasks,requests)}


def save(report,folder:Path,stem="BENCHMARK_RESULTS"):
    from workspace.evaluation.live import atomic
    folder.mkdir(parents=True,exist_ok=True)
    atomic(folder/f"{stem}.json",report)
    (folder/f"{stem}.md").write_text(render_markdown(report),encoding="utf-8",newline="\n")
    (folder/f"{stem}.csv").write_text(render_csv(report),encoding="utf-8",newline="\n")


def history():
    local = {p.parent.name for p in HISTORY.glob("*/"+COMPOSITE) if p.is_file()}
    archived = {run_id for run_id, path in FORMAL_ARCHIVES.items() if path.is_file()}
    return sorted(local | archived, reverse=True)


def load(run_id):
    if run_id not in history():
        raise ValueError("评测记录不存在")
    path=HISTORY/run_id/COMPOSITE
    if not path.is_file():
        path = FORMAL_ARCHIVES[run_id]
    if path.stat().st_size>16*1024*1024:
        raise ValueError("评测记录超过读取限制")
    value=json.loads(path.read_text(encoding="utf-8"))
    if value.get("schema_version")!=1 or value.get("run_id")!=run_id or "summary" not in value:
        raise ValueError("评测记录格式错误")
    return value
