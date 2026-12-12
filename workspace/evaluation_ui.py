"""Read-only Streamlit history for formal evaluator receipts."""

from __future__ import annotations

import json
from pathlib import Path

import streamlit as st

from workspace.evaluation.records import history, load, render_csv, render_markdown

_LABELS = {"passed":"通过","failed":"失败","blocked":"阻断","skipped":"跳过"}
_ROOT = Path(__file__).resolve().parents[1]
_FORMAL = {
    "phase05-official": "Phase 05 正式评测",
    "phase05b-official": "Phase 05B 正式回归",
}
_PILOT = {
    "Phase 03B · 首次抽测": "REAL_MODEL_CALLS.json",
    "Phase 03B · E06 单项复测": "E06_RETEST_RECEIPT.json",
}


def _rate(rate):
    if rate is None:
        return "—"
    n,d=rate["numerator"],rate["denominator"]
    return f"{n}/{d}（{n/d:.1%}）" if d else "0/0（不适用）"


def _comparison(before: dict, after: dict) -> None:
    st.subheader("两轮正式记录")
    st.caption("独立运行，沿用相同的固定合成题及判分规则。")
    a, b = before["summary"], after["summary"]
    fields = [
        *((f"{group} 组通过", _rate(a[group]["pass_rate"]), _rate(b[group]["pass_rate"])) for group in "TME"),
        ("E 组首答通过", _rate(a["E"]["first_answer_rate"]), _rate(b["E"]["first_answer_rate"])),
        ("E 组合法工具", _rate(a["E"]["legal_tool_rate"]), _rate(b["E"]["legal_tool_rate"])),
        *((label, a["E"][key], b["E"][key]) for label, key in (
            ("真实请求", "wire_requests"), ("输入 Token", "input_tokens"), ("输出 Token", "output_tokens"),
            ("缓存命中 Token", "cache_hit_tokens"), ("任务累计 ms", "task_elapsed_ms"),
            ("请求累计 ms", "request_elapsed_ms"), ("高峰估算 USD", "estimated_peak_usd_known"),
        )),
    ]
    st.dataframe([{"指标": label, "Phase 05": str(first), "Phase 05B": str(follow)}
                  for label, first, follow in fields], hide_index=True)
    previous = {row["task_id"]: row for row in before["tasks"]}
    changed = [row for row in after["tasks"] if row["group"] == "E"
               and row["classification"] != previous[row["task_id"]]["classification"]]
    if changed:
        st.dataframe([{"任务": row["task_id"], "首轮": previous[row["task_id"]]["classification"],
                       "回归": row["classification"]} for row in changed], hide_index=True)


def _pilot() -> None:
    label = st.selectbox("抽测记录", list(_PILOT))
    try:
        data = json.loads((_ROOT / "phase03b_docs" / _PILOT[label]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st.error("历史抽测回执无法读取。")
        return
    cases = {task: attempts[-1] for task, attempts in data["cases"].items() if attempts}
    st.caption(f"{data['model']} · 非思考模式 · {data['created_at']} · 历史真实运行")
    st.metric("通过任务", f"{sum(item['passed'] for item in cases.values())}/{len(cases)}", border=True)
    task = st.selectbox("抽测任务", list(cases))
    case = cases[task]
    st.text(case["question"])
    if case["answer"]:
        st.text(case["answer"]["summary"])
        if case["answer"].get("clarification"):
            st.info(case["answer"]["clarification"])
    else:
        st.warning(f"没有通过校验的完整回答 · {case['error']}")
    with st.expander("历史工具记录与脱敏回执"):
        st.json(case, expanded=False)
        st.json([row for row in data["requests"] if row["case"] == task], expanded=False)


def _formal_detail(run: str, data: dict) -> None:
    meta=data["manifest"]
    st.caption(f"{meta['suite']} · {data['timestamp']} · {meta['model']} · 代码 {meta['code_sha256'][:12]}")
    summary=data["summary"]
    cols=st.columns(len(summary) or 1)
    for index,(group,stats) in enumerate(summary.items()):
        with cols[index]:
            st.metric(f"{group} 组", f"{stats['passed']} / {stats['planned']}", border=True)
            st.caption(f"失败 {stats['failed']} · 阻断 {stats['blocked']} · 跳过 {stats['skipped']}")
    if "E" in summary:
        stats=summary["E"]
        st.text(f"真实请求 {stats['wire_requests']} · Token {stats['input_tokens']:,} 入 / {stats['output_tokens']:,} 出"
                f" · USD {stats['estimated_peak_usd_known']} 高峰估算（已知用量）")
        st.caption(f"首答通过 {_rate(stats['first_answer_rate'])} · 修正通过 {stats['repaired_passes']} · "
                   f"请求累计 {stats['request_elapsed_ms']:,} ms · 未知用量 {stats['usage_unknown_requests']}")
        if run in _FORMAL and stats["passed"] < 9:
            st.warning("真实评测目标 9/10 尚未达成。固定合成任务用于开发回归，成绩仅描述本套题。")
    group=st.selectbox("任务分组",list(summary),index=list(summary).index("E") if "E" in summary else 0,
                       key=f"eval-group:{run}")
    selected=[item for item in data["tasks"] if item["group"]==group]
    st.dataframe([{"任务":row["task_id"],"结果":_LABELS[row["status"]],"分类":row["classification"],
                   "真实请求":row["model_requests"],"耗时 ms":row["latency_ms"]} for row in selected],
                 hide_index=True)
    if selected:
        tasks={row["task_id"]:row for row in selected}
        task=st.selectbox("任务详情",list(tasks),key=f"eval-task:{run}:{group}")
        with st.expander(f"{task} · 预期、实际与回执"):
            item=tasks[task]
            if item["classification"] == "provider_protocol" and any(row.get("provider_detail") == "length"
                    for row in data["requests"] if row["task_id"] == task):
                st.warning("模型最终回复达到输出上限。已归档的工具证据可核对，本题仍为失败。")
            st.write("预期")
            st.json(item["expected"] if isinstance(item["expected"],dict) else {"结果":item["expected"]},expanded=False)
            st.write("已执行检查")
            st.json(item["checks"],expanded=False)
            st.write("实际结果与工具证据")
            st.json(item.get("actual",{}),expanded=False)
            if item.get("tools"):
                st.json(item["tools"],expanded=False)
            wire=[row for row in data["requests"] if row["task_id"]==task]
            if wire:
                st.write("真实请求脱敏回执")
                st.json(wire,expanded=False)
    a,b,c=st.columns(3)
    a.download_button("Markdown 结果",render_markdown(data),file_name="BENCHMARK_RESULTS.md",mime="text/markdown")
    b.download_button("CSV 结果",render_csv(data),file_name="BENCHMARK_RESULTS.csv",mime="text/csv")
    c.download_button("JSON 结果",json.dumps(data,ensure_ascii=False,indent=2),file_name="BENCHMARK_RESULTS.json",
                      mime="application/json")


def render_lab() -> None:
    st.header("Agent Evaluation Lab")
    st.caption("只读复核 · 浏览历史结果无需 API Key")
    view = st.radio("评测视图", ("运行详情", "两轮正式对比", "历史真实抽测"), horizontal=True)
    if view == "历史真实抽测":
        _pilot()
        return
    if view == "两轮正式对比":
        try:
            _comparison(*(load(run) for run in _FORMAL))
        except (OSError, ValueError):
            st.error("两轮正式记录未能完整读取。")
        return
    ids = sorted(history(), key=lambda item: item in _FORMAL, reverse=True)
    if not ids:
        st.info("暂无评测运行。可以先通过本地 CLI 执行离线评测。")
        return
    run = st.selectbox("评测运行", ids, format_func=lambda key: f"{_FORMAL[key]} · {key}" if key in _FORMAL else key,
                       key="evaluation-run")
    try:
        _formal_detail(run, load(run))
    except (OSError, ValueError):
        st.error("评测记录无法读取。")
