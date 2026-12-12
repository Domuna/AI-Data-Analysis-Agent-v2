"""Exact period comparison and local Markdown from durable workflow evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from html import escape
import re

import plotly.graph_objects as go

from workspace.tools.charts import build_figure, display_value
from workspace.tools.contracts import ChartSpec, ExplicitRatio, Number, as_fraction
from workspace.workflow import WorkflowError
from workspace.workflow_storage import RunRecord, Version, WorkflowInfo


def number(cell) -> Number:
    return ExplicitRatio(**cell) if isinstance(cell, dict) else cell


def show(cell) -> str:
    value = display_value(number(cell))
    return "null" if value is None else value


def outputs(run: RunRecord) -> dict[str, dict]:
    if run.entry.status not in ("completed", "empty"):
        return {}
    expose = set(run.payload.get("outputs", []))
    records = {}
    for item in run.payload.get("steps", []):
        evidence = item["evidence"]
        if evidence["dataset_id"] != run.entry.dataset_id or evidence["context_id"] != run.payload.get("execution_context"):
            raise WorkflowError("invalid_archive", "归档证据与运行的上下文不匹配。")
        if item["step_id"] in expose:
            records[item["step_id"]] = evidence
    return records


def chart_figure(evidence: dict, run: RunRecord) -> go.Figure:
    spec = dict(evidence["output"]["chart"])
    parents = [item["evidence"] for item in run.payload["steps"]
               if item["evidence"]["evidence_id"] == spec["source_evidence"]]
    if (spec["source_evidence"] != evidence["parent_evidence"] or len(parents) != 1
            or parents[0]["dataset_id"] != run.entry.dataset_id
            or parents[0]["context_id"] != evidence["context_id"]):
        raise WorkflowError("invalid_chart_archive", "归档图表缺少同一运行的源聚合。")
    spec["points"] = tuple((tuple(key), number(value)) for key, value in spec["points"])
    spec["total"] = number(spec["total"])
    return build_figure(ChartSpec(**spec))


@dataclass(frozen=True)
class Observation:
    value: Number
    selected: int | None
    valid: int | None
    missing: int | None
    state: str


def _observation(cell, selected, valid, missing) -> Observation:
    state = "no_observation" if selected == 0 else "null" if cell is None else "value"
    return Observation(number(cell) if state == "value" else None, selected, valid, missing, state)


def _observed(output: dict) -> Observation:
    counts = output["counts"]
    return _observation(output["value"], counts["selected_rows"], counts["valid_rows"], counts["missing_rows"])


def _text(value: Observation) -> str:
    states = {"no_observation": "无观测", "null": "null（无有效值）", "not_listed": "受展示限制"}
    return states.get(value.state, show(value.value))


@dataclass(frozen=True)
class Change:
    group: tuple[str | None, ...] | None
    baseline: Observation
    current: Observation
    difference: Fraction | None
    relative: Fraction | None
    status: str
    percent_reason: str | None


@dataclass(frozen=True)
class Comparison:
    step_id: str
    metric: str
    unit: str | None
    baseline_run: str
    current_run: str
    baseline_evidence: str
    current_evidence: str
    total: Change
    groups: tuple[Change, ...]
    limited: bool


def _change(key, old: Observation, new: Observation) -> Change:
    reason, status, difference, relative = None, "可比较", None, None
    if old.state == "not_listed" or new.state == "not_listed":
        status, reason = "不可比较", "分组结果受 Top K 限制"
    elif key is not None and (old.state == "no_observation" or new.state == "no_observation"):
        status = "新增" if old.state == "no_observation" else "消失"
        reason = "其中一期无该分组"
    elif old.state != "value" or new.state != "value":
        status, reason = "不可比较", "其中一期无观测或无有效值"
    else:
        baseline = as_fraction(old.value)
        difference = as_fraction(new.value) - baseline
        if baseline > 0:
            relative = difference / baseline
        else:
            reason = "基期为零" if not baseline else "基期为负"
    return Change(key, old, new, difference, relative, status, reason)


def _period(run: RunRecord) -> tuple[date, date]:
    inputs = run.payload.get("input", {})
    try:
        return date.fromisoformat(inputs["start"]), date.fromisoformat(inputs["end"])
    except (TypeError, ValueError, KeyError):
        raise WorkflowError("no_comparison_window", "期间比较需要两次已记录的运行期间。") from None


def _metric_key(evidence: dict):
    metric = evidence["output"]["metric"]
    return (
        evidence["name"], evidence["version"], metric["id"], metric["version"], metric["operation"],
        metric["numeric_type"], metric["contract"], metric["contract_version"], metric["unit"],
        evidence["output"]["shape"], len(evidence["output"]["group_fields"]),
    )


def _groups(output: dict) -> dict[tuple, Observation]:
    n = len(output["group_fields"])
    if not n:
        return {}
    return {tuple(row[:n]): _observation(*row[n:]) for row in output["table"]["rows"]}


def compare(baseline: RunRecord, current: RunRecord, step_id: str) -> Comparison:
    a, b = baseline.entry, current.entry
    if (a.run_id == b.run_id or a.status != "completed" or b.status != "completed"
            or (a.workflow_id, a.version) != (b.workflow_id, b.version)):
        raise WorkflowError("incompatible_runs", "请选择同一个流程版本的两次独立成功运行。")
    start_a, end_a = _period(baseline)
    start_b, end_b = _period(current)
    if end_a > start_b or end_a - start_a != end_b - start_b or end_a <= start_a:
        raise WorkflowError("incompatible_periods", "请选择日期早于本期且长度相同、互不重叠的基期。")
    old, new = outputs(baseline).get(step_id), outputs(current).get(step_id)
    if not (old and new) or any(item["output"]["shape"] not in ("scalar", "groups") or not item["output"]["metric"]
                                for item in (old, new)) or _metric_key(old) != _metric_key(new):
        raise WorkflowError("incompatible_metric", "只比较相同工具、指标版本、单位和分组结构的已归档聚合。")
    config_a, config_b = (run.payload["input"] for run in (baseline, current))
    if any(config_a[key] != config_b[key] for key in ("unit", "timezone", "grain")):
        raise WorkflowError("incompatible_metric", "两个运行的单位、时区或数据粒度不一致。")
    x, y = old["output"], new["output"]
    gx, gy = _groups(x), _groups(y)
    limited_x, limited_y = (x["all_groups"] or 0) > len(gx), (y["all_groups"] or 0) > len(gy)
    fallback = [Observation(None, None, None, None, "not_listed" if limited else "no_observation")
                for limited in (limited_x, limited_y)]
    keys = sorted(gx.keys() | gy.keys(), key=lambda key: tuple((value is None, value or "") for value in key))
    groups = tuple(_change(key, gx.get(key, fallback[0]), gy.get(key, fallback[1])) for key in keys)
    return Comparison(step_id, x["metric"]["id"], x["metric"]["unit"], a.run_id, b.run_id,
                      old["evidence_id"], new["evidence_id"], _change(None, _observed(x), _observed(y)),
                      groups, limited_x or limited_y)


def group_label(group: tuple | None) -> str:
    return "总计" if group is None else " / ".join("空分类" if value is None else value for value in group)


def _fraction_text(value: Fraction | None) -> str:
    if value is None:
        return "—"
    if value.denominator == 1:
        return str(value.numerator)
    return f"{ExplicitRatio.make(value.numerator, value.denominator).decimal}（{value.numerator}/{value.denominator}）"


def _percent(value: Fraction, digits: int = 2) -> str:
    from decimal import Decimal, ROUND_HALF_EVEN, localcontext

    with localcontext() as context:
        context.prec = 100
        percent = (Decimal(value.numerator) * 100 / value.denominator).quantize(
            Decimal(1).scaleb(-digits), rounding=ROUND_HALF_EVEN)
        return f"{percent:.{digits}f}%" if percent else f"{abs(percent):.{digits}f}%"


def comparison_rows(comparison: Comparison) -> list[dict]:
    return [
        {"分组": group_label(change.group), "基期": _text(change.baseline), "本期": _text(change.current),
         "差值": _fraction_text(change.difference),
         "变化率": _percent(change.relative) if change.relative is not None else "—",
         "基期有效 / 缺失": f"{_count(change.baseline.valid)} / {_count(change.baseline.missing)}",
         "本期有效 / 缺失": f"{_count(change.current.valid)} / {_count(change.current.missing)}",
         "说明": change.status + (f" · {change.percent_reason}" if change.percent_reason else "")}
        for change in (comparison.total, *comparison.groups)
    ]


def comparison_figure(comparison: Comparison) -> go.Figure:
    shown = (comparison.groups or (comparison.total,))[:20]
    labels = [escape(group_label(item.group)) for item in shown]
    figure = go.Figure()
    for title, side, evidence in (("基期", "baseline", comparison.baseline_evidence),
                                  ("本期", "current", comparison.current_evidence)):
        observations = [getattr(item, side) for item in shown]
        ys = [None if item.value is None or abs(as_fraction(item.value)) > 2**53 - 1 else
              float(as_fraction(item.value)) for item in observations]
        figure.add_bar(name=title, x=list(range(len(labels))), y=ys,
                       customdata=[[label, _text(item), evidence] for label, item in zip(labels, observations, strict=True)],
                       hovertemplate="%{customdata[0]}<br>%{customdata[1]}<br>%{customdata[2]}<extra></extra>")
    figure.update_xaxes(tickmode="array", tickvals=list(range(len(labels))), ticktext=labels)
    figure.update_layout(barmode="group", height=330, colorway=["#8199B9", "#2458B3"],
                         yaxis_title=comparison.unit or "数值",
                         meta={"baseline_evidence": comparison.baseline_evidence, "current_evidence": comparison.current_evidence})
    return figure


def _count(value) -> str:
    return "—" if value is None else str(value)


_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|file://|(?<!\w)/(?:home|Users|tmp|var|mnt|opt|root|etc)/)\S+", re.I)


def _safe(value) -> str:
    text = _PATH.sub("[本机路径已省略]", str(value)).replace("\n", " ").replace("\r", " ")
    text = escape(text)
    return re.sub(r"([\\|\x60*_\[\]#!])", r"\\\1", text)


def _table(labels, rows) -> list[str]:
    return ["| " + " | ".join(_safe(cell) for cell in labels) + " |",
            "| " + " | ".join("---" for _ in labels) + " |",
            *("| " + " | ".join(_safe(cell) for cell in row) + " |" for row in rows)]


def markdown_report(info: WorkflowInfo, version: Version, run: RunRecord, comparison: Comparison | None = None) -> str:
    if (info.workflow_id != run.entry.workflow_id or version.workflow_id != run.entry.workflow_id
            or version.version != run.entry.version or run.entry.status not in ("completed", "empty")):
        raise WorkflowError("invalid_report", "仅可从所属版本的完整或空期间运行导出报告。")
    if comparison and (comparison.current_run != run.entry.run_id
                       or outputs(run).get(comparison.step_id, {}).get("evidence_id") != comparison.current_evidence):
        raise WorkflowError("invalid_comparison", "所选比较与当前报告运行不匹配。")
    inputs = run.payload["input"]
    quality = run.payload["quality"]
    origin = {"analysis": "首次分析", "replay": "本地重放"}[run.entry.origin]
    state = "已完成" if run.entry.status == "completed" else "空期间"
    lines = [f"# {_safe(info.name)} · 分析报告", "", "## 业务概览", "",
             f"- 流程版本 v{version.version} · {origin} · {state} · 本次模型请求 {run.payload['model_requests']}"]
    if version.definition.contract:
        contract = version.definition.contract
        lines.append(f"- 合同 {contract.name} v{contract.version} · {contract.unit} · 一行一单 · 只统计已支付订单")
    if inputs.get("start"):
        zone = inputs.get("timezone") or "Asia/Shanghai"
        lines.append(f"- 统计窗口 [{inputs['start']}, {inputs['end']}) · {zone}")
    lines += ["", "## 核心指标与图表数据", ""]
    names = {"paid_amount_sum": "已支付金额合计", "paid_amount_mean": "已支付金额均值", "paid_order_count": "已支付订单数"}
    for step_id, evidence in outputs(run).items():
        output = evidence["output"]
        metric = output["metric"]
        chart = output["chart"]
        title = names.get(metric["id"], metric["id"]) if metric else evidence["name"]
        lines += [f"### {step_id} · {_safe(title)}" + (" · 图表" if chart else ""), ""]
        if chart:
            lines += _table(("图表分类或日期", "绘图值", "单位"),
                            [(group_label(tuple(key)), show(value), metric["unit"] or "—")
                             for key, value in chart["points"]])
            lines += ["", f"图表展示 {len(chart['points'])}/{chart['all_groups']} 个点。全量总计来自源聚合。", ""]
        elif metric:
            row = _observed(output)
            lines += [f"全量总计 {_safe(_text(row))} {_safe(metric['unit'] or '')} · 指标 v{metric['version']}"
                      f" · 有效 {_count(row.valid)} · 缺失 {_count(row.missing)}", ""]
            groups = _groups(output)
            if groups:
                lines += _table(("分组", "值", "有效", "缺失"),
                                [(group_label(key), _text(item), _count(item.valid), _count(item.missing))
                                 for key, item in groups.items()])
                if (output["all_groups"] or 0) > len(groups):
                    lines += ["", f"列出 {len(groups)} / {output['all_groups']} 组。全量总计不受展示上限影响。"]
                lines.append("")
        else:
            lines += [f"源范围内选中 {output['counts']['selected_rows']} 行。", ""]
    if comparison:
        rows = comparison_rows(comparison)
        lines += ["## 期间比较", "", f"比较单位 {_safe(comparison.unit or '无')}。", "",
                  *_table(rows[0], [row.values() for row in rows]), ""]
    lines += ["## 数据质量与局限", "",
              f"- {quality['rows']} 行 · {quality['columns']} 列 · 完全重复 {quality['duplicate_rows']} 行。",
              "- 缺失值未补零。无有效度量时显示 null，无观测与真实零值分别标记。",
              "- 报告由已归档证据生成。复算需要相同内容指纹和解析配置的源文件。",
              *[f"- {_safe(note)}" for note in run.payload.get("limitations", [])], ""]
    if quality["fields"]:
        lines += _table(("逻辑字段", "缺失", "类型问题"),
                        [(key, counts["missing"], counts["profile_type_issues"]) for key, counts in quality["fields"].items()])
        lines.append("")
    lines += ["## 技术附录", "", f"- 流程 {info.workflow_id} · 版本 {version.version}",
              f"- 运行 {run.entry.run_id} · {run.entry.finished_at}",
              f"- 数据集 {run.entry.dataset_id}", f"- 内容指纹 {inputs['content_sha256']}",
              f"- 规范化结果摘要 {run.payload['output_digest']}"]
    if comparison:
        lines += [f"- 基期运行 {comparison.baseline_run} · 证据 {comparison.baseline_evidence}",
                  f"- 本期运行 {comparison.current_run} · 证据 {comparison.current_evidence}"]
    lines.append("")
    lines += ["## 工具记录", "",
              *_table(("步骤", "工具", "状态", "证据", "父证据"),
                      [(item["step_id"], f"{ev['name']}@{ev['version']}", ev["status"],
                        ev["evidence_id"], ev["parent_evidence"] or "—")
                       for item in run.payload["steps"] for ev in (item["evidence"],)]), ""]
    return "\n".join(lines)
