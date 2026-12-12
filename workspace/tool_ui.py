"""Streamlit forms for exercising the controlled tools locally."""

import json

import streamlit as st

from workspace.session import DatasetContext
from workspace.tools.charts import build_figure, display_value
from workspace.tools.contracts import ExplicitRatio, ToolRequest, ToolResult

_METRICS = {"paid_amount_sum": "已支付金额合计", "paid_order_count": "已支付订单数",
            "paid_amount_mean": "已支付金额均值"}
_OPERATIONS = {"count": "计数", "count_distinct": "去重计数", "sum": "求和", "mean": "均值",
               "max": "最大值", "min": "最小值"}
_SORT = {"key_asc": "分组键升序", "value_desc": "值降序", "value_asc": "值升序"}
_CONDITIONS = {"eq": "等于", "ne": "不等于", "is_null": "缺失", "not_null": "非缺失",
               "gt": "大于", "gte": "大于等于", "lt": "小于", "lte": "小于等于"}


def _call(ctx: DatasetContext, name: str, params: dict) -> ToolResult:
    request = ToolRequest(ctx.data.identity.dataset_id, ctx.context_id, name, 1, params)
    return ctx.tools.execute(request, ctx.contract_report)


def _selection_ref(ctx: DatasetContext) -> str | None:
    choices = {r.evidence_id: r.output.counts.selected_rows for r in ctx.tools.records()
               if r.output is not None and r.output.shape == "selection"}
    if not choices:
        return None
    return st.selectbox("使用已有筛选结果", list(choices), index=None, placeholder="全部当前数据",
                        format_func=lambda ref: f"{choices[ref]:,} 行 · {ref[3:15]}")


def _weekly_form(ctx: DatasetContext) -> tuple[str, dict]:
    report = ctx.contract_report
    if report is None or report.issues:
        st.info("请先在「周报合同」确认源字段、CNY 分单位和期间。")
    else:
        st.caption(f"采用合同 v{report.version} · {report.start} 至 {report.end}（不含） · 已支付订单")
    metric = st.selectbox("周报指标", list(_METRICS), format_func=_METRICS.__getitem__)
    shape = st.selectbox("输出方式", ("总计", "按渠道", "按地区", "按渠道和地区", "按日"))
    groups = {"按渠道": ["channel"], "按地区": ["region"], "按渠道和地区": ["channel", "region"]}
    parameters = {"metric": metric}
    if shape in groups:
        parameters["group_by"] = groups[shape]
        parameters["sort"] = st.selectbox("分组排序", list(_SORT), index=1, format_func=_SORT.__getitem__)
        limit = st.number_input("Top K（0 表示全部）", min_value=0, max_value=50, value=0, step=1)
        if limit:
            parameters["top_k"] = limit
    elif shape == "按日":
        parameters["by_day"] = True
    return "weekly_metric", parameters


def _aggregate_form(ctx: DatasetContext, by_day: bool) -> tuple[str, dict]:
    columns = list(ctx.data.frame.columns)
    operation = st.selectbox("聚合操作", list(_OPERATIONS), format_func=_OPERATIONS.__getitem__)
    field = st.selectbox("度量字段", columns, index=None,
                         placeholder="计数留空时统计选中行数")
    parameters = {"operation": operation}
    if field is not None:
        parameters["field"] = field
    if operation in ("sum", "mean", "min", "max"):
        parameters["numeric_type"] = st.selectbox("数值类型", ("integer", "decimal"),
                                                    format_func=lambda item: "整数" if item == "integer" else "十进制小数")
    if by_day:
        day = st.selectbox("日期字段", columns, index=None)
        if day is not None:
            parameters["date_field"] = day
    else:
        groups = st.multiselect("分组字段", columns, max_selections=2)
        if groups:
            parameters["group_by"] = groups
            parameters["sort"] = st.selectbox("分组排序", list(_SORT), format_func=_SORT.__getitem__)
            limit = st.number_input("Top K（0 表示全部）", min_value=0, max_value=50, value=0, step=1)
            if limit:
                parameters["top_k"] = limit
    source = _selection_ref(ctx)
    if source:
        parameters["source_ref"] = source
    return "daily_series" if by_day else "aggregate", parameters


def _filter_form(ctx: DatasetContext) -> tuple[str, dict]:
    columns = list(ctx.data.frame.columns)
    parameters = {}
    field = st.selectbox("条件字段", columns, index=None)
    if field is not None:
        op = st.selectbox("筛选条件", list(_CONDITIONS), format_func=_CONDITIONS.__getitem__)
        condition = {"field": field, "op": op}
        if op not in ("is_null", "not_null"):
            condition["value"] = st.text_input("筛选值")
        if op in ("gt", "gte", "lt", "lte"):
            condition["numeric_type"] = st.selectbox("阈值类型", ("integer", "decimal"))
        parameters["conditions"] = [condition]
    date_field = st.selectbox("窗口日期字段", columns, index=None)
    if date_field is not None:
        left, right = st.columns(2)
        start = left.date_input("筛选开始", value=None)
        end = right.date_input("筛选结束（不含）", value=None)
        parameters["date_window"] = {"field": date_field, "start": start.isoformat() if start else "",
                                     "end": end.isoformat() if end else ""}
    fields = st.multiselect("筛选预览字段", columns, max_selections=8)
    if fields:
        parameters["preview_fields"] = fields
    source = _selection_ref(ctx)
    if source:
        parameters["source_ref"] = source
    return "filter_rows", parameters


def _inspection_form(ctx: DatasetContext) -> tuple[str, dict]:
    columns = list(ctx.data.frame.columns)
    mode = st.selectbox("检查类型", ("字段与预览", "质量统计"))
    fields = st.multiselect("指定字段（留空展示全部）", columns)
    parameters = {"fields": fields} if fields else {}
    if mode == "质量统计":
        unique_field = st.selectbox("查重字段", columns, index=None)
        if unique_field is not None:
            parameters["unique_field"] = unique_field
        return "data_quality", parameters
    parameters["preview_rows"] = 5
    return "inspect_schema", parameters


def _rows(table, group_fields=()):
    columns = list(table.columns)
    for i, name in enumerate(group_fields):
        columns[i] = f"分组 {i + 1} · {name}"
    return [dict(zip(columns, (
        f"{v.decimal}（{v.numerator}/{v.denominator}）" if isinstance(v, ExplicitRatio) else str(v) if isinstance(v, int) else v
        for v in row
    ), strict=True)) for row in table.rows]


def _show_evidence(result: ToolResult, label: str) -> None:
    with st.expander(label):
        st.code(result.evidence_id, language=None)
        st.code(json.dumps(result.evidence(), ensure_ascii=False, indent=2, allow_nan=False), language="json")


def _show_result(result: ToolResult) -> None:
    if result.error is not None:
        st.error(result.error.message)
        if result.error.field:
            st.text(f"字段 {result.error.field}")
        if result.error.record_positions:
            st.text("数据记录位置 " + "、".join(map(str, result.error.record_positions)))
        _show_evidence(result, "失败证据")
        return
    out = result.output
    st.subheader("分析结果")
    if out.metric is not None:
        number = display_value(out.value)
        unit = out.metric.unit or ""
        st.metric(f"全量结果 · {_METRICS.get(out.metric.id, _OPERATIONS[out.metric.operation])}",
                  f"{number} {unit}".strip() if number is not None else "无有效值")
    for window in out.scope.date_windows:
        st.caption(f"期间 {window.start} 至 {window.end}（不含） · {window.timezone}")
    counts = out.counts
    values = [f"输入 {counts.input_rows:,}", f"选中 {counts.selected_rows:,}", f"排除 {counts.excluded_rows:,}"]
    if counts.valid_rows is not None:
        values.extend((f"有效 {counts.valid_rows:,}", f"缺失 {counts.missing_rows:,}"))
    st.caption(" · ".join(values))
    if result.status == "empty":
        st.info("当前范围没有匹配记录。")
    if out.table is not None and out.table.rows:
        st.dataframe(_rows(out.table, out.group_fields), hide_index=True, width="stretch")
    if out.all_groups is not None and len(out.table.rows) < out.all_groups:
        st.caption(f"结果表展示 {len(out.table.rows)} / {out.all_groups} 个分组。全量结果不受 Top K 影响。")
    if out.preview is not None and out.preview.rows:
        st.dataframe(_rows(out.preview), hide_index=True, width="stretch")
    for note in out.notes:
        st.caption(note)
    _show_evidence(result, "工具证据与计算范围")


def render_analysis(ctx: DatasetContext) -> None:
    mode = st.radio("分析方式", ("周报指标", "通用聚合", "按日统计", "条件筛选", "字段与质量"),
                    horizontal=True, key=f"analysis-mode:{ctx.context_id}")
    # Options outside the submit button update immediately so dependent inputs remain usable.
    with st.container(key=f"analysis:{ctx.context_id}:{mode}"):
        if mode == "周报指标":
            name, params = _weekly_form(ctx)
        elif mode in ("通用聚合", "按日统计"):
            name, params = _aggregate_form(ctx, mode == "按日统计")
        elif mode == "条件筛选":
            name, params = _filter_form(ctx)
        else:
            name, params = _inspection_form(ctx)
        if st.button("执行本地工具", type="primary"):
            result = _call(ctx, name, params)
            ctx.latest_tool_evidence = result.evidence_id
            ctx.latest_chart_evidence = None

    result = ctx.tools.get(ctx.latest_tool_evidence) if ctx.latest_tool_evidence else None
    if result is None:
        return
    _show_result(result)
    if result.output is None or result.output.shape not in ("groups", "daily"):
        return
    with st.form(f"plot:{result.evidence_id}"):
        options = {"bar": "柱状图", "line": "折线图", "dot": "点图"}
        kinds = list(options) if result.output.shape == "daily" else ["bar", "dot"]
        kind = st.selectbox("图表类型", kinds, format_func=options.__getitem__)
        limit = st.number_input("展示点数上限", min_value=1, max_value=50, value=20, step=1)
        if st.form_submit_button("生成结果图表"):
            chart = _call(ctx, "plot_result", {"source_ref": result.evidence_id, "kind": kind, "point_limit": limit})
            ctx.latest_chart_evidence = chart.evidence_id
    chart = ctx.tools.get(ctx.latest_chart_evidence) if ctx.latest_chart_evidence else None
    if chart is not None and chart.output is not None:
        st.plotly_chart(build_figure(chart.output.chart), width="stretch", config={"displayModeBar": False})
        for note in chart.output.notes:
            st.caption(note)
        _show_evidence(chart, "图表与源证据")
    elif chart is not None:
        _show_result(chart)
