"""The allowlisted tool definitions and semantic checks on trusted context."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from types import MappingProxyType

from jsonschema import Draft202012Validator

from workspace.csv_data import Dataset, MAX_FIELD_CHARS
from workspace.tools.calculation import (
    _validate_window, aggregate_rows, full_selection, numeric_value, preview_table, select_rows, selection_scope,
)
from workspace.tools.charts import MAX_POINTS, chart_output
from workspace.tools.contracts import Counts, DateWindow, Metric, Output, Scope, Table, ToolRejected, ToolResult
from workspace.weekly_contract import BUSINESS_TIMEZONE, CONTRACT_VERSION, ContractReport

_FIELD = {"type": "string", "minLength": 1, "maxLength": MAX_FIELD_CHARS}
_TEXT = {"type": "string", "maxLength": MAX_FIELD_CHARS}
_REF = {"type": "string", "pattern": "^ev_[0-9a-f]{64}$", "maxLength": 67}
_DATE = {"type": "string", "minLength": 10, "maxLength": 10, "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
_NUMERIC = {"enum": ["integer", "decimal"]}
_SORT = {"enum": ["key_asc", "value_desc", "value_asc"]}
_TOP = {"type": "integer", "minimum": 1, "maximum": 50}
_OP = {"enum": ["count", "count_distinct", "sum", "mean", "min", "max"]}
WEEKLY_METRIC_VERSION = 1


def _object(properties: dict, *required: str) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _array(items: dict, maximum: int) -> dict:
    return {"type": "array", "items": items, "maxItems": maximum, "uniqueItems": True}


_WINDOW = _object({"field": _FIELD, "start": _DATE, "end": _DATE}, "field", "start", "end")
_FILTER = {"oneOf": [
    _object({"field": _FIELD, "op": {"enum": ["is_null", "not_null"]}}, "field", "op"),
    _object({"field": _FIELD, "op": {"enum": ["eq", "ne"]}, "value": _TEXT}, "field", "op", "value"),
    _object({"field": _FIELD, "op": {"const": "in"}, "values": _array(_TEXT, 20) | {"minItems": 1}},
            "field", "op", "values"),
    _object({"field": _FIELD, "op": {"enum": ["gt", "gte", "lt", "lte"]},
             "value": {"type": "string", "maxLength": 45}, "numeric_type": _NUMERIC},
            "field", "op", "value", "numeric_type"),
]}
_WEEKLY = {
    "paid_order_count": ("count", None, None, "单"),
    "paid_amount_sum": ("sum", "amount", "integer", "CNY 分"),
    "paid_amount_mean": ("mean", "amount", "integer", "CNY 分"),
}


@dataclass(frozen=True)
class Invocation:
    dataset: Dataset
    params: dict
    source: ToolResult | None
    contract: ContractReport | None

    def selection(self) -> tuple[bytes, Scope]:
        if self.source is not None:
            return self.source.output.selection, self.source.output.scope
        mask = full_selection(self.dataset)
        return mask, selection_scope(mask)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    version: int
    description: str
    parameters: dict
    source_shapes: tuple[str, ...]
    result_shapes: tuple[str, ...]
    check: Callable[[Invocation], None]
    run: Callable[[Invocation], Output]


def _fields(dataset: Dataset, fields) -> None:
    for name in fields:
        if name not in dataset.frame.columns:
            raise ToolRejected("unknown_field", "请求包含当前数据集不存在的字段。")


def _check_inspect(i: Invocation) -> None:
    _fields(i.dataset, i.params.get("fields", []))


def _inspect(i: Invocation) -> Output:
    mask, scope = i.selection()
    names = i.params.get("fields", list(i.dataset.frame.columns))
    profiles = {profile.name: profile for profile in i.dataset.fields}
    table = Table(("field", "logical_type", "role"), tuple(
        (name, profiles[name].logical_type, profiles[name].role) for name in names
    ))
    preview = preview_table(i.dataset, mask, names, i.params.get("preview_rows", 0))
    return Output(scope, Counts(len(mask), len(mask)), table, preview=preview,
                  notes=("预览为源顺序，单元格展示最多 160 字符。类型为工作区推断。",))


def _check_quality(i: Invocation) -> None:
    _check_inspect(i)
    if "unique_field" in i.params:
        _fields(i.dataset, [i.params["unique_field"]])


def _quality(i: Invocation) -> Output:
    mask, scope = i.selection()
    names = set(i.params.get("fields", i.dataset.frame.columns))
    rows = [(p.name, "missing", p.missing) for p in i.dataset.fields if p.name in names]
    rows.extend((p.name, "type_issues", p.invalid) for p in i.dataset.fields if p.name in names)
    rows.append((None, "duplicate_rows", i.dataset.duplicate_rows))
    if "unique_field" in i.params:
        field = i.params["unique_field"]
        seen, repeated = set(), set()
        extra = 0
        for value in i.dataset.frame[field]:
            if value is None:
                continue
            if value in seen:
                repeated.add(value)
                extra += 1
            else:
                seen.add(value)
        rows.extend(((field, "duplicate_values", len(repeated)),
                     (field, "extra_duplicate_rows", extra),
                     (field, "records_with_duplicate_value", extra + len(repeated))))
    return Output(scope, Counts(len(mask), len(mask)), Table(("field", "check", "count"), tuple(rows)))


def _check_filter(i: Invocation) -> None:
    p = i.params
    fields = p.get("preview_fields", [])
    _fields(i.dataset, [*fields, *(c["field"] for c in p.get("conditions", []))])
    if "preview_rows" in p and not fields:
        raise ToolRejected("preview_fields_required", "筛选预览需明确指定展示字段。")
    if "date_window" in p:
        window = DateWindow(**p["date_window"])
        _fields(i.dataset, [window.field])
        _validate_window(window)
    for condition in p.get("conditions", []):
        if "numeric_type" in condition:
            try:
                numeric_value(condition["value"], condition["numeric_type"])
            except ValueError:
                raise ToolRejected("invalid_filter_value", "筛选阈值与声明的数值类型不匹配。") from None


def _filter(i: Invocation) -> Output:
    p = i.params
    initial, earlier = i.selection()
    window = DateWindow(**p["date_window"]) if "date_window" in p else None
    windows = earlier.date_windows + ((window,) if window else ())
    try:
        selected, missing_dates, period = select_rows(i.dataset, initial, p.get("conditions", []), window)
    except ToolRejected as rejection:
        rejection.scope = selection_scope(initial, windows, earlier.period_rows)
        raise
    scope = selection_scope(selected, windows, period if window else earlier.period_rows)
    counts = Counts(initial.count(1), selected.count(1), missing_date_rows=missing_dates)
    preview = None
    if p.get("preview_fields"):
        preview = preview_table(i.dataset, selected, p["preview_fields"], p.get("preview_rows", 5))
    return Output(scope, counts, Table(("selected_rows",), ((counts.selected_rows,),)), preview=preview,
                  shape="selection", selection=selected,
                  notes=("预览为源顺序，单元格展示最多 160 字符。选择引用保留全部匹配记录。",))


def _check_aggregation(i: Invocation) -> None:
    p = i.params
    operation = p["operation"]
    field = p.get("field")
    numeric_type = p.get("numeric_type")
    _fields(i.dataset, [name for name in (field, p.get("date_field"), *p.get("group_by", [])) if name is not None])
    if operation in ("sum", "mean", "min", "max") and (field is None or numeric_type is None):
        raise ToolRejected("numeric_contract_required", "该聚合需要显式选择度量字段及数值类型。")
    if operation == "count_distinct" and field is None:
        raise ToolRejected("field_required", "去重计数需要指定字段。")
    if operation in ("count", "count_distinct") and numeric_type is not None:
        raise ToolRejected("unexpected_numeric_type", "计数使用原值与空值规则，无需选数值类型。")
    if not p.get("group_by") and ("top_k" in p or "sort" in p):
        raise ToolRejected("grouping_required", "排序和 Top K 需要明确分组维度。")


def _aggregate(i: Invocation) -> Output:
    p = i.params
    mask, scope = i.selection()
    metric = Metric(p["operation"], 1, p["operation"], p.get("field"), p.get("numeric_type"))
    return aggregate_rows(i.dataset, mask, scope, mask.count(1), metric, dimensions=tuple(p.get("group_by", [])),
                          daily=p.get("date_field"), sort=p.get("sort", "key_asc"), top_k=p.get("top_k"))


def _check_weekly(i: Invocation) -> None:
    p, report = i.params, i.contract
    if report is None or report.issues or report.fields is None or report.version != CONTRACT_VERSION or (
        report.dataset_id != i.dataset.identity.dataset_id or report.start is None or report.end is None
    ):
        raise ToolRejected("contract_unconfirmed", "先为当前数据集确认字段、单位与日期，并通过周报合同校验。")
    _fields(i.dataset, asdict(report.fields).values())
    if p.get("by_day") and (p.get("group_by") or "sort" in p or "top_k" in p):
        raise ToolRejected("incompatible_dimensions", "按日序列固定按日期升序。请选择按日或按维度分组。")
    if not p.get("group_by") and ("top_k" in p or "sort" in p):
        raise ToolRejected("grouping_required", "排序和 Top K 需要明确分组维度。")
    _validate_window(DateWindow(report.fields.order_date, report.start.isoformat(), report.end.isoformat()))


def _weekly(i: Invocation) -> Output:
    p, report = i.params, i.contract
    binding = asdict(report.fields)
    window = DateWindow(binding["order_date"], report.start.isoformat(), report.end.isoformat(), timezone=BUSINESS_TIMEZONE)
    initial = full_selection(i.dataset)
    filtered, missing_dates, period = select_rows(i.dataset, initial,
                                                  [{"field": binding["status"], "op": "eq", "value": "paid"}], window)
    op, field, kind, unit = _WEEKLY[p["metric"]]
    metric = Metric(p["metric"], WEEKLY_METRIC_VERSION, op, binding[field] if field else None, kind, "weekly_orders",
                    report.version, unit, tuple(binding.items()))
    return aggregate_rows(i.dataset, filtered, selection_scope(filtered, (window,), period), len(initial), metric,
                          dimensions=tuple(binding[x] for x in p.get("group_by", [])),
                          daily=binding["order_date"] if p.get("by_day") else None,
                          sort=p.get("sort", "key_asc"), top_k=p.get("top_k"), missing_dates=missing_dates)


def _check_plot(i: Invocation) -> None:
    if i.params["kind"] == "line" and i.source.output.shape != "daily":
        raise ToolRejected("chart_shape", "折线图需要按日时间序列证据。")


def _plot(i: Invocation) -> Output:
    return chart_output(i.source, i.params["kind"], int(i.params.get("point_limit", 20)))


_AGG_PROPS = {"operation": _OP, "field": _FIELD, "numeric_type": _NUMERIC, "source_ref": _REF}
_TOOLS = (
    ToolSpec("inspect_schema", 1, "检查已有字段的类型。若可用字段清单已表明关键字段缺失，应先澄清。",
             _object({"fields": _array(_FIELD, 50), "preview_rows": {"type": "integer", "minimum": 0, "maximum": 5}}),
             (), ("metadata",), _check_inspect, _inspect),
    ToolSpec("data_quality", 1, "检查已有字段的缺失、类型和重复。此工具无法提供不存在的字段或指标分母。",
             _object({"fields": _array(_FIELD, 50), "unique_field": _FIELD}), (), ("metadata",), _check_quality, _quality),
    ToolSpec("filter_rows", 1, "用有限条件和左闭右开日期窗口筛选数据。",
             _object({"conditions": _array(_FILTER, 6), "date_window": _WINDOW, "source_ref": _REF,
                      "preview_fields": _array(_FIELD, 8), "preview_rows": {"type": "integer", "minimum": 1, "maximum": 20}}),
             ("selection",), ("selection",), _check_filter, _filter),
    ToolSpec("aggregate", 1, "整表或最多两维分组聚合，支持排序和 Top K。结果不能替代缺失的指标分母。",
             _object(_AGG_PROPS | {"group_by": _array(_FIELD, 2), "sort": _SORT, "top_k": _TOP}, "operation"),
             ("selection",), ("scalar", "groups"), _check_aggregation, _aggregate),
    ToolSpec("daily_series", 1, "通用逐日聚合，需 operation 和 date_field，数值聚合另需 field 和 numeric_type。"
             "不会自动应用周报合同的已支付和期间筛选。已确认周报的日趋势用 weekly_metric 的 by_day。",
             _object(_AGG_PROPS | {"date_field": _FIELD}, "operation", "date_field"),
             ("selection",), ("daily",), _check_aggregation, _aggregate),
    ToolSpec("weekly_metric", 1, "按已确认周报合同的日期窗口、时区和已支付状态计算订单数、金额和或均值。"
             '金额日趋势示例 {"metric":"paid_amount_sum","by_day":true}，不搭配 group_by、sort、top_k。'
             "保留真实零与空值，省略无观测日期。均值的 value、valid_rows（分母）及 missing_rows 可分别引用。"
             "此工具不提供访客或转化率。",
             _object({"metric": {"enum": list(_WEEKLY)}, "group_by": _array({"enum": ["channel", "region"]}, 2),
                      "by_day": {"type": "boolean"}, "sort": _SORT, "top_k": _TOP}, "metric"),
             (), ("scalar", "groups", "daily"), _check_weekly, _weekly),
    ToolSpec("plot_result", 1, "使用已分组或按日结果的 source_ref 生成图。日趋势用 kind=line，空值保留断点。"
             "图证据和源聚合证据是两个引用。",
             _object({"source_ref": _REF, "kind": {"enum": ["bar", "line", "dot"]},
                      "point_limit": {"type": "integer", "minimum": 1, "maximum": MAX_POINTS}}, "source_ref", "kind"),
             ("groups", "daily"), ("chart",), _check_plot, _plot),
)
REGISTRY = MappingProxyType({(tool.name, tool.version): tool for tool in _TOOLS})
VALIDATORS = MappingProxyType({key: Draft202012Validator(tool.parameters) for key, tool in REGISTRY.items()})
