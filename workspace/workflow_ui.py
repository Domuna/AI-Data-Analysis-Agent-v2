"""Local Streamlit forms for confirmed workflow snapshots and bounded replay."""

from __future__ import annotations

import sqlite3
from uuid import uuid4

import streamlit as st

from workspace.storage import StorageError
from workspace.workflow import UNIT, WorkflowError, capture, revise
from workspace.workflow_report import (
    chart_figure, compare, comparison_figure, comparison_rows, markdown_report, outputs, show,
)
from workspace.workflow_runtime import RunInput, describe_issue, preflight, replay, save_capture
from workspace.workflow_storage import WorkflowStore
from workspace.weekly_contract import BUSINESS_TIMEZONE, FIELD_LABELS, ContractIssue

_ERRORS = (WorkflowError, StorageError, OSError, sqlite3.Error)
_STATUS = {"completed": "已完成", "empty": "空期间", "failed": "失败", "running": "运行中"}
_METRICS = {"paid_amount_sum": "已支付金额合计", "paid_amount_mean": "已支付金额均值",
            "paid_order_count": "已支付订单数"}
_TYPES = {"string_id": "字符串 ID", "integer": "整数", "decimal": "小数", "text": "文本",
          "date": "日期", "boolean": "布尔", "unknown": "未判定"}


def _error(error: Exception) -> None:
    st.error(str(error) if isinstance(error, (WorkflowError, StorageError)) else "无法访问本地流程数据，请检查存储状态。")


def _definition(definition) -> None:
    if definition.contract:
        st.caption("周报合同 v1 · 一行一单 · 已支付状态 · CNY 分 · Asia/Shanghai · 左闭右开")
    if definition.runtime_window:
        st.caption("每次运行单独确认开始和结束日期。")
    if definition.fields:
        st.dataframe([{"逻辑字段": FIELD_LABELS.get(field.key, field.key), "类型": _TYPES[field.logical_type],
                       "来源列提示": field.hint} for field in definition.fields], hide_index=True)
    st.dataframe([{"步骤": step.step_id, "工具": f"{step.tool}@{step.tool_version}",
                   "依赖": step.source or "—", "指标版本": step.metric_version,
                   "参数": str(step.params)} for step in definition.steps], hide_index=True)


def render_save(ctx, outcome, store: WorkflowStore) -> None:
    if outcome.status != "completed":
        return
    saved_key = f"wf-saved:{outcome.task_id}"
    if st.session_state.get(saved_key):
        st.success("已保存为分析流程。可在流程库中查看。")
        return
    with st.expander("保存为分析流程"):
        try:
            draft = capture(outcome, ctx.data, ctx.context_id, ctx.contract_report)
        except WorkflowError as error:
            st.info(str(error))
            return
        _definition(draft.definition)
        if draft.dates:
            st.text(f"来源期间 · {draft.dates[0]} 至 {draft.dates[1]}（不含）")
        with st.form(f"wf-save:{outcome.task_id}"):
            name = st.text_input("流程名称", max_chars=80)
            description = st.text_area("流程说明", max_chars=400)
            consent = st.checkbox("已核对计算口径，同意在本地保留聚合与证据")
            if st.form_submit_button("确认保存流程"):
                try:
                    workflow_id = save_capture(store, draft, ctx.data, name, description, confirmed=consent)
                except _ERRORS as error:
                    _error(error)
                else:
                    st.session_state[saved_key] = workflow_id
                    st.session_state["wf-selection"] = workflow_id
                    st.rerun()


def _management(info, version, versions, store: WorkflowStore) -> None:
    with st.expander("编辑、复制或删除"):
        scope = f"wf-manage:{info.workflow_id}:{version.version}"
        with st.form(f"{scope}:metadata"):
            name = st.text_input("修改显示名称", value=info.name, max_chars=80)
            description = st.text_area("修改说明", value=info.description, max_chars=400)
            if st.form_submit_button("更新名称及说明"):
                store.update_metadata(info.workflow_id, name, description)
                st.rerun()
        if version.version == versions[0]:
            editable = [step for step in version.definition.steps if step.tool in ("weekly_metric", "plot_result")]
            if editable:
                with st.form(f"{scope}:new-version"):
                    st.caption("新版本保留旧版本及历史运行。图表依赖与各步骤参数会重新校验。")
                    changes = {}
                    for step in editable:
                        if step.tool == "weekly_metric":
                            metric = st.selectbox(f"{step.step_id} 指标", list(_METRICS),
                                                  index=list(_METRICS).index(step.params["metric"]),
                                                  format_func=_METRICS.__getitem__)
                            current = step.params.get("group_by", [])
                            groups = st.multiselect(f"{step.step_id} 分组", ["channel", "region"], default=current,
                                                    disabled=bool(step.params.get("by_day")))
                            changes[step.step_id] = {"metric": metric}
                            if current != groups:
                                changes[step.step_id]["group_by"] = groups
                        else:
                            kinds = ("bar", "line", "dot")
                            kind = st.selectbox(f"{step.step_id} 图表", kinds, index=kinds.index(step.params["kind"]))
                            limit = st.number_input(f"{step.step_id} 图表展示点数", 1, 50, step.params.get("point_limit", 20))
                            changes[step.step_id] = {"kind": kind}
                            if limit != step.params.get("point_limit", 20):
                                changes[step.step_id]["point_limit"] = int(limit)
                    if st.form_submit_button("保存为新版本"):
                        store.add_version(version, revise(version.definition, changes))
                        st.rerun()
        with st.form(f"{scope}:copy"):
            name = st.text_input("副本名称", value=f"{info.name[:74]} · 副本", max_chars=80)
            if st.form_submit_button("复制所选版本"):
                new = store.copy(info.workflow_id, version.version, name)
                st.session_state["wf-next-selection"] = new
                st.rerun()
        with st.form(f"{scope}:delete"):
            consent = st.checkbox("确认删除流程、全部版本及相关运行证据")
            if st.form_submit_button("删除流程"):
                if not consent:
                    st.warning("请先确认删除范围。")
                else:
                    store.delete(info.workflow_id)
                    st.session_state["wf-next-selection"] = None
                    st.rerun()


def _preflight_form(ctx, version, store: WorkflowStore) -> None:
    definition = version.definition
    if ctx is None:
        st.info("载入 CSV 后可进行预检与重放，已有运行仍可查看和导出。")
        return
    scope = f"replay:{ctx.context_id}:{version.workflow_id}:{version.version}"
    # Keep only the current form's checked submission, not prior dataset copies.
    staged_key = "wf-preflight"
    if st.session_state.get(staged_key, (None,))[0] != scope:
        st.session_state.pop(staged_key, None)
    columns = list(ctx.data.frame.columns)
    st.text(f"待重放数据 · {ctx.filename} · {ctx.data.identity.dataset_id[:12]}")
    with st.form(scope):
        mapping = {}
        slots = st.columns(2)
        for i, field in enumerate(definition.fields):
            mapping[field.key] = slots[i % 2].selectbox(
                f"映射 · {FIELD_LABELS.get(field.key, field.key)}", columns,
                index=columns.index(field.hint) if field.hint in columns else None,
                key=f"{scope}:{field.key}",
            )
        start = end = unit = timezone = grain = None
        if definition.runtime_window:
            start = slots[0].date_input("重放期间开始", value=None)
            end = slots[1].date_input("重放期间结束（不含）", value=None)
        if definition.contract:
            unit = st.selectbox("源金额单位", [UNIT, "CNY 元", "未知或其他"], index=None)
            grain = st.selectbox("源记录粒度", ["一行一单", "一行多单或其他"], index=None)
            grain = "one_order_per_row" if grain == "一行一单" else grain
            timezone = st.selectbox("源日期时区", [BUSINESS_TIMEZONE, "UTC", "未知或其他"], index=None)
        confirmed = st.checkbox("确认所选字段含义和业务口径符合流程")
        submitted = st.form_submit_button("执行预检")
    if submitted:
        inputs = RunInput(mapping, confirmed, start, end, unit, grain, timezone)
        result = preflight(definition, ctx.data, inputs)
        st.session_state[staged_key] = (scope, inputs, result, uuid4().hex)
    if staged_key not in st.session_state:
        return
    _, inputs, checked, request = st.session_state[staged_key]
    if checked.issues:
        st.error("预检未通过，不执行重放。")
        _issues(checked.quality)
        return
    st.success("预检通过，可在本地重放。")
    with st.expander("核对已通过预检的设置"):
        st.json({"字段映射": inputs.mapping, "开始": str(inputs.start or ""), "结束（不含）": str(inputs.end or ""),
                 "金额单位": inputs.unit, "日期时区": inputs.timezone}, expanded=True)
    if st.button("按已预检设置执行本地重放", key=f"{scope}:run"):
        result = replay(store, version, ctx.data, inputs, request)
        st.session_state["wf-next-run"] = result.entry.run_id
        st.rerun()


def _issues(quality: dict) -> None:
    if quality.get("issues"):
        rows = []
        for item in quality["issues"]:
            issue = ContractIssue(**item)
            rows.append({"字段": FIELD_LABELS.get(issue.field, issue.field) or "设置",
                         "原因": describe_issue(issue), "数量": issue.count,
                         "位置": "、".join(map(str, issue.examples))})
        st.dataframe(rows, hide_index=True)


def _run_history(info, version, store: WorkflowStore) -> None:
    entries = {item.run_id: item for item in store.runs(info.workflow_id) if item.version == version.version}
    if not entries:
        st.info("此版本暂无运行。")
        return
    last = st.session_state.pop("wf-next-run", None)
    ids = list(entries)
    picker = f"wf-run:{info.workflow_id}:{version.version}"
    if last in entries:
        st.session_state[picker] = last

    def label(run_id):
        item = entries[run_id]
        source = "首次分析" if item.origin == "analysis" else "本地重放"
        return f"{source} · {_STATUS[item.status]} · {item.run_id[:10]} · 数据 {item.dataset_id[:10]}"

    selected = st.selectbox("查看运行", ids, format_func=label, key=picker)
    run = store.run(selected)
    payload = run.payload
    status, requests = st.columns(2)
    status.metric("运行状态", _STATUS[run.entry.status], border=True)
    requests.metric("本次模型调用", payload["model_requests"], border=True)
    period = payload["input"]
    if period.get("start"):
        st.text(f"统计期间 · {period['start']} 至 {period['end']}（不含）")
    if "error" in payload:
        st.error(f"{payload.get('failed_step', '')} {payload['error']['message']}")
    if "quality" in payload:
        _issues(payload["quality"])
    with st.expander("工具执行与证据"):
        st.text(f"运行 {selected} · 数据集 {run.entry.dataset_id}")
        for item in payload["steps"]:
            evidence = item["evidence"]
            st.text(f"{item['step_id']} · {evidence['name']}@{evidence['version']} · {evidence['status']}")
            st.code(evidence["evidence_id"], language=None)
            if evidence["parent_evidence"]:
                st.caption(f"父证据 {evidence['parent_evidence']}")
    records = outputs(run)
    steps = []
    for step, evidence in records.items():
        output = evidence["output"]
        if output["chart"]:
            st.plotly_chart(chart_figure(evidence, run), key=f"wf-chart:{selected}:{step}", config={"displayModeBar": False})
        elif output["metric"]:
            counts, metric = output["counts"], output["metric"]
            metric_name = _METRICS.get(metric["id"], metric["id"])
            st.metric(f"{metric_name} · {step}", f"{show(output['value'])} {metric['unit'] or ''}")
            st.caption(f"选中 {counts['selected_rows']} · 有效 {counts['valid_rows']} · 缺失 {counts['missing_rows']}")
            table = output["table"]
            st.dataframe([dict(zip(table["columns"], [show(c) if isinstance(c, dict) else c for c in row], strict=True))
                          for row in table["rows"]], hide_index=True)
            if output["shape"] in ("groups", "scalar"):
                steps.append(step)
        elif output["table"]:
            table = output["table"]
            st.dataframe([dict(zip(table["columns"], row, strict=True)) for row in table["rows"]], hide_index=True)
    comparison = None
    earlier = [i for i in ids if i != selected and entries[i].status == "completed"]
    if earlier and steps and run.entry.status == "completed":
        st.subheader("期间比较")
        prior = st.selectbox("选择基期运行", earlier, format_func=label, index=None, key=f"wf-base:{selected}")
        step = st.selectbox("比较指标步骤", steps, key=f"wf-compare-step:{selected}")
        if prior:
            try:
                comparison = compare(store.run(prior), run, step)
            except WorkflowError as error:
                st.warning(str(error))
            else:
                rows = comparison_rows(comparison)
                total = rows[0]
                unit = comparison.unit or ""
                for slot, label, value in zip(st.columns(4), ("基期", "本期", "差值", "变化率"),
                                              (f"{total['基期']} {unit}", f"{total['本期']} {unit}",
                                               f"{total['差值']} {unit}", total["变化率"]), strict=True):
                    slot.metric(label, value.strip(), border=True)
                st.dataframe(rows, hide_index=True)
                with st.expander("期间比较的证据来源"):
                    st.text(f"基期 {comparison.baseline_evidence}")
                    st.text(f"本期 {comparison.current_evidence}")
                if len(comparison.groups) > 20 or comparison.limited:
                    st.caption("图表最多显示 20 个已归档分组，请以表格和全量总计为准。")
                st.plotly_chart(comparison_figure(comparison), key=f"wf-comparison:{selected}:{prior}:{step}",
                                config={"displayModeBar": False})
    if run.entry.status in ("completed", "empty"):
        st.download_button("导出 Markdown 报告", markdown_report(info, version, run, comparison),
                           file_name=f"analysis-{run.entry.run_id[:12]}.md", mime="text/markdown",
                           key=f"wf-export:{selected}")


def render_library(ctx, store: WorkflowStore) -> None:
    st.header("流程库")
    try:
        items = {item.workflow_id: item for item in store.workflows()}
        if not items:
            st.info("完成一次分析后，在「分析助手」中核对结果并保存流程。")
            return
        if "wf-next-selection" in st.session_state:
            st.session_state["wf-selection"] = st.session_state.pop("wf-next-selection")
        if st.session_state.get("wf-selection") not in items:
            st.session_state["wf-selection"] = next(iter(items))
        selected = st.selectbox("选择流程", list(items), format_func=lambda key: items[key].name, key="wf-selection")
        info = items[selected]
        versions = store.versions(selected)
        selected_version = st.selectbox("流程版本", versions, format_func=lambda number: f"v{number}",
                                        key=f"wf-version:{selected}")
        version = store.version(selected, selected_version)
        st.subheader(info.name)
        if info.description:
            st.text(info.description)
        with st.expander("计算口径与步骤"):
            _definition(version.definition)
        preflight_tab, history_tab, manage_tab = st.tabs(("预检与重放", "运行记录与报告", "流程管理"))
        with preflight_tab:
            st.subheader("预检与重放")
            _preflight_form(ctx, version, store)
        with history_tab:
            st.subheader("运行记录与报告")
            _run_history(info, version, store)
        with manage_tab:
            _management(info, version, versions, store)
    except _ERRORS as error:
        _error(error)
