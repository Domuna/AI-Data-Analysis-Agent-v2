"""Plotly rendering from an immutable aggregate result and a bounded chart spec."""

from fractions import Fraction
from html import escape
import json

import plotly.graph_objects as go

from workspace.tools.contracts import ChartSpec, ExplicitRatio, Number, Output, ToolRejected, ToolResult, as_fraction

MAX_POINTS = 50


def display_value(value: Number) -> str | None:
    if value is None:
        return None
    return value.decimal if isinstance(value, ExplicitRatio) else str(value)


def _chart_number(value: Number) -> float | None:
    if value is None:
        return None
    exact = as_fraction(value)
    if abs(exact) > 2**53 - 1 or abs(Fraction.from_float(float(exact)) - exact) > Fraction(1, 2_000_000):
        raise ToolRejected("chart_precision", "包含超出浏览器图表精度的值。请以精确结果表为准。")
    return float(exact)


def chart_output(source: ToolResult, kind: str, point_limit: int) -> Output:
    previous = source.output
    if kind == "line" and previous.shape != "daily":
        raise ToolRejected("chart_shape", "折线图需要按日时间序列证据。")
    dimension_count = len(previous.group_fields)
    points = tuple((row[:dimension_count], row[dimension_count]) for row in previous.table.rows[:point_limit])
    for _, value in points:
        _chart_number(value)
    notes = ["图表取自已计算的聚合表。空值保留，完整总计取自源证据。"]
    if len(points) < previous.all_groups:
        notes.append(f"展示 {len(points)} / {previous.all_groups} 个分组。分组排序和限制不改变全量总计。")
    chart = ChartSpec(kind, "date" if previous.shape == "daily" else "category", previous.metric.unit, points,
                      previous.all_groups, len(previous.table.rows), previous.value, source.evidence_id)
    return Output(previous.scope, previous.counts, metric=previous.metric, value=previous.value, shape="chart",
                  group_fields=previous.group_fields, all_groups=previous.all_groups, chart=chart, notes=tuple(notes))


def _label(key: tuple[str | None, ...]) -> str:
    if len(key) == 1 and key[0] is not None:
        return escape(key[0])
    return escape(json.dumps(key, ensure_ascii=False))


def build_figure(chart: ChartSpec) -> go.Figure:
    labels = [_label(key) for key, _ in chart.points]
    y = [_chart_number(value) for _, value in chart.points]
    custom = [[label, display_value(value)] for label, (_, value) in zip(labels, chart.points, strict=True)]
    x = [key[0] for key, _ in chart.points] if chart.x_kind == "date" else list(range(len(labels)))
    options = dict(x=x, y=y, customdata=custom, hovertemplate="%{customdata[0]}<br>%{customdata[1]}<extra></extra>")
    if chart.kind == "bar":
        trace = go.Bar(**options)
    else:
        trace = go.Scatter(**options, mode="lines+markers" if chart.kind == "line" else "markers", connectgaps=False)
    figure = go.Figure(trace)
    if chart.x_kind == "date":
        figure.update_xaxes(type="date")
    else:
        figure.update_xaxes(tickmode="array", tickvals=x, ticktext=labels)
    figure.update_layout(height=320, colorway=["#2458B3"], yaxis_title=chart.unit or "数值",
                         margin=dict(t=12, b=24, l=36, r=12),
                         meta={"source_evidence": chart.source_evidence})
    return figure
