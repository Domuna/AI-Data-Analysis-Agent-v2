"""Versioned data-only workflow definitions extracted from verified Agent evidence."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import date
from typing import TYPE_CHECKING

from jsonschema import Draft202012Validator

from workspace.csv_data import Dataset, MAX_COLUMNS, MAX_FIELD_CHARS, parse_iso_date
from workspace.tools.contracts import ToolResult, canonical_json
from workspace.tools.registry import REGISTRY, VALIDATORS, WEEKLY_METRIC_VERSION
from workspace.weekly_contract import BUSINESS_TIMEZONE, CONTRACT_VERSION, ContractReport

if TYPE_CHECKING:
    from workspace.agent.runner import Outcome

SCHEMA_VERSION = 1
MAX_STEPS = 8
MAX_DEFINITION_BYTES = 256_000
WEEKLY = "weekly_orders"
UNIT = "CNY 分"
WEEKLY_FIELDS = {
    "order_id": "string_id", "order_date": "date", "status": "text",
    "amount": "integer", "channel": "text", "region": "text",
}
_TYPES = ("string_id", "date", "integer", "decimal", "boolean", "text", "unknown")
_ID = {"type": "string", "pattern": r"^[a-z][a-z_0-9]{0,31}$"}
_FIELD_NAME = {"type": "string", "minLength": 1, "maxLength": MAX_FIELD_CHARS}
_VERSION = {"type": "integer", "minimum": 1, "maximum": 999}
_WINDOW = {"type": "array", "prefixItems": [
    {"const": "start"}, {"const": "end"}], "minItems": 2, "maxItems": 2}


def _object(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


_DEFINITION = Draft202012Validator(_object(
    schema_version={"const": SCHEMA_VERSION},
    fields={"type": "array", "maxItems": MAX_COLUMNS,
            "items": _object(key=_ID, logical_type={"enum": list(_TYPES)}, hint=_FIELD_NAME)},
    contract={"anyOf": [{"type": "null"}, _object(name={"const": WEEKLY}, version=_VERSION,
                 unit={"const": UNIT}, timezone={"const": BUSINESS_TIMEZONE}, grain={"const": "one_order_per_row"})]},
    runtime_window={"anyOf": [{"type": "null"}, _WINDOW]},
    steps={"type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": _object(
        step_id=_ID, tool=_ID, tool_version=_VERSION, params={"type": "object", "maxProperties": 12},
        source={"anyOf": [{"type": "null"}, _ID]}, metric_version={"anyOf": [{"type": "null"}, _VERSION]})},
    outputs={"type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": _ID, "uniqueItems": True},
))


class WorkflowError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Field:
    key: str
    logical_type: str
    hint: str


@dataclass(frozen=True)
class BusinessContract:
    name: str = WEEKLY
    version: int = CONTRACT_VERSION
    unit: str = UNIT
    timezone: str = BUSINESS_TIMEZONE
    grain: str = "one_order_per_row"


@dataclass(frozen=True)
class Step:
    step_id: str
    tool: str
    tool_version: int
    params: dict
    source: str | None = None
    metric_version: int | None = None


@dataclass(frozen=True)
class Definition:
    fields: tuple[Field, ...]
    contract: BusinessContract | None
    runtime_window: tuple[str, str] | None
    steps: tuple[Step, ...]
    outputs: tuple[str, ...]
    schema_version: int = SCHEMA_VERSION

    def serialize(self) -> str:
        return canonical_json(asdict(self))

    @classmethod
    def read(cls, body: str) -> Definition:
        try:
            if len(body) > MAX_DEFINITION_BYTES:
                raise ValueError()
            doc = json.loads(body)
            if not _DEFINITION.is_valid(doc):
                raise ValueError()
            result = cls(tuple(Field(**item) for item in doc["fields"]),
                         BusinessContract(**doc["contract"]) if doc["contract"] else None,
                         tuple(doc["runtime_window"]) if doc["runtime_window"] else None,
                         tuple(Step(**item) for item in doc["steps"]), tuple(doc["outputs"]))
        except (TypeError, ValueError, RecursionError):
            raise WorkflowError("invalid_definition", "流程 JSON 格式或版本不受支持。") from None
        result.validate()
        return result

    def validate(self) -> None:
        fields = {item.key: item.hint for item in self.fields}
        if len(fields) != len(self.fields) or len(set(fields.values())) != len(fields):
            raise WorkflowError("duplicate_field", "每个逻辑字段与建议源列必须唯一。")
        weekly = any(step.tool == "weekly_metric" for step in self.steps)
        if weekly != bool(self.contract) or (weekly and self.contract != BusinessContract()):
            raise WorkflowError("contract_version", "流程业务合同缺失或版本不兼容。")
        if weekly and not all(any(item.key == key and item.logical_type == kind for item in self.fields)
                              for key, kind in WEEKLY_FIELDS.items()):
            raise WorkflowError("missing_contract_fields", "周报流程缺少合同所需的逻辑字段或类型。")
        has_window = weekly or any("date_window" in step.params for step in self.steps)
        if has_window != bool(self.runtime_window):
            raise WorkflowError("runtime_parameters", "流程的期间参数未正确声明。")
        shapes = {}
        for step in self.steps:
            key = step.tool, step.tool_version
            spec = REGISTRY.get(key)
            if spec is None:
                raise WorkflowError("tool_version", f"步骤 {step.step_id} 的工具版本不兼容。")
            if step.step_id in shapes or (step.source is not None and shapes.get(step.source) not in spec.source_shapes):
                raise WorkflowError("invalid_dependency", f"步骤 {step.step_id} 包含重复 ID、前向引用或不兼容依赖。")
            if step.tool == "plot_result" and step.source is None:
                raise WorkflowError("invalid_dependency", "图表需要更早的聚合步骤。")
            if step.tool == "plot_result" and step.params.get("kind") == "line" and shapes[step.source] != "daily":
                raise WorkflowError("invalid_dependency", "折线图需要按日结果。")
            expected = WEEKLY_METRIC_VERSION if step.tool == "weekly_metric" else (
                1 if step.tool in ("aggregate", "daily_series") else None)
            if step.metric_version != expected:
                raise WorkflowError("metric_version", f"步骤 {step.step_id} 的指标版本不兼容。")
            if "source_ref" in step.params or any(k.startswith("preview") for k in step.params):
                raise WorkflowError("invalid_parameters", "流程参数不能包含临时证据或行级预览。")
            dates = (date(2000, 1, 1), date(2000, 1, 2)) if has_window else None
            params = bind_arguments(step, fields, dates, "ev_" + "0" * 64 if step.source else None)
            if not VALIDATORS[key].is_valid(params):
                raise WorkflowError("invalid_parameters", f"步骤 {step.step_id} 参数不符合该工具的合同。")
            shapes[step.step_id] = _shape(step, spec.result_shapes[0])
        if not set(self.outputs).issubset(shapes):
            raise WorkflowError("invalid_output", "流程输出未指向有效步骤。")
        ancestors = set(self.outputs)
        for step in reversed(self.steps):
            if step.step_id in ancestors and step.source:
                ancestors.add(step.source)
        if ancestors != set(shapes):
            raise WorkflowError("invalid_output", "流程包含未参与输出的步骤。")


def checked_definition(definition: Definition) -> Definition:
    try:
        return Definition.read(definition.serialize())
    except (TypeError, ValueError) as error:
        if isinstance(error, WorkflowError):
            raise
        raise WorkflowError("invalid_definition", "流程无法序列化为受支持的 JSON。") from None


def _shape(step: Step, registered: str) -> str:
    if step.tool in ("aggregate", "weekly_metric"):
        if step.params.get("by_day"):
            return "daily"
        if step.params.get("group_by"):
            return "groups"
    return registered


def _map_fields(tool: str, params: dict, lookup) -> dict:
    """Only known field positions are translated. Filter literals remain data."""
    result = dict(params)
    for key in ("field", "date_field", "unique_field"):
        if key in result:
            result[key] = lookup(result[key])
    for key in ("fields", "group_by"):
        if key in result and (key != "group_by" or tool != "weekly_metric"):
            if not isinstance(result[key], (list, tuple)):
                raise WorkflowError("invalid_parameters", "字段列表需要使用 JSON 数组。")
            result[key] = [lookup(name) for name in result[key]]
    if "conditions" in result:
        if not isinstance(result["conditions"], list) or any(
                not isinstance(item, dict) or "field" not in item for item in result["conditions"]):
            raise WorkflowError("invalid_parameters", "筛选条件格式无效。")
        result["conditions"] = [item | {"field": lookup(item["field"])} for item in result["conditions"]]
    if "date_window" in result:
        window = result["date_window"]
        if not isinstance(window, dict) or "field" not in window:
            raise WorkflowError("invalid_parameters", "日期参数格式无效。")
        result["date_window"] = window | {"field": lookup(window["field"])}
    return result


def bind_arguments(step: Step, mapping: dict[str, str], dates: tuple[date, date] | None, source_ref: str | None) -> dict:
    def lookup(key):
        if not isinstance(key, str) or key not in mapping:
            raise WorkflowError("unknown_logical_field", f"步骤 {step.step_id} 缺少已声明的逻辑字段。")
        return mapping[key]

    args = _map_fields(step.tool, step.params, lookup)
    if "date_window" in args:
        window = args["date_window"]
        if dates is None or set(window) != {"field", "parameter"} or window["parameter"] != "window":
            raise WorkflowError("runtime_parameters", "日期筛选必须通过已声明的运行期间绑定。")
        args["date_window"] = {"field": window["field"], "start": dates[0].isoformat(), "end": dates[1].isoformat()}
    if source_ref is not None:
        args["source_ref"] = source_ref
    return args


@dataclass(frozen=True)
class Capture:
    definition: Definition
    source: Outcome
    records: tuple[ToolResult, ...]
    mapping: dict[str, str]
    dates: tuple[date, date] | None


def capture(outcome: Outcome, dataset: Dataset, context_id: str, contract: ContractReport | None) -> Capture:
    answer = outcome.answer
    if (outcome.status != "completed" or outcome.error or answer is None or answer.status != "completed"
            or outcome.dataset_id != dataset.identity.dataset_id or outcome.context_id != context_id):
        raise WorkflowError("unverified_analysis", "仅能保存当前数据集上已完成且已验证的分析。")
    live = {}
    for trace in outcome.trace:
        record = trace.result
        if (not trace.error and record is not None and record.status in ("ok", "empty") and record.output is not None
                and record.parameters_json is not None and (record.dataset_id, record.context_id) ==
                (outcome.dataset_id, outcome.context_id)):
            live.setdefault(record.evidence_id, record)
    roots = tuple(dict.fromkeys(record.evidence_id for record in (*answer.evidence, *answer.charts)))
    if not roots or any(live.get(record.evidence_id) != record for record in (*answer.evidence, *answer.charts)):
        raise WorkflowError("unverified_evidence", "计算证据已失效或超出当前分析。")
    if any(fact.evidence_id not in roots for fact in answer.facts):
        raise WorkflowError("unverified_evidence", "最终事实与该分析的证据不一致。")
    kept = set(roots)
    for ref, record in reversed(live.items()):
        if ref in kept and record.parent_evidence:
            kept.add(record.parent_evidence)
    ordered = tuple(record for ref, record in live.items() if ref in kept)
    if len(ordered) != len(kept) or len(ordered) > MAX_STEPS:
        raise WorkflowError("invalid_dependency", "无法可靠提取所有计算依赖。")
    weekly = any(record.name == "weekly_metric" for record in ordered)
    report = contract if weekly else None
    fields: dict[str, Field] = {}
    dates = set()
    if weekly:
        if (report is None or report.issues or report.fields is None or report.version != CONTRACT_VERSION
                or report.dataset_id != outcome.dataset_id or report.start is None or report.end is None):
            raise WorkflowError("contract_unconfirmed", "保存前请确认与证据一致的现行周报合同。")
        dates.add((report.start, report.end))
        fields.update({name: Field(key, WEEKLY_FIELDS[key], name) for key, name in asdict(report.fields).items()})

    profiles = {profile.name: profile.logical_type for profile in dataset.fields}

    def logical(name):
        if name not in profiles:
            raise WorkflowError("unknown_logical_field", "所需字段在当前数据集不存在。")
        if name not in fields:
            fields[name] = Field(f"field_{len(fields) + 1}", profiles[name], name)
        return fields[name].key

    steps, ids = [], {}
    for index, record in enumerate(ordered, 1):
        raw = json.loads(record.parameters_json)
        parent = raw.pop("source_ref", None)
        if parent != record.parent_evidence or (parent and parent not in ids):
            raise WorkflowError("invalid_dependency", "证据依赖未按前序步骤解析。")
        if report and record.name == "weekly_metric":
            scope = record.output.scope.date_windows
            metric = record.output.metric
            if (len(scope) != 1 or (scope[0].start, scope[0].end) != (report.start.isoformat(), report.end.isoformat())
                    or metric is None or dict(metric.field_bindings) != asdict(report.fields)
                    or metric.contract_version != report.version or metric.contract != WEEKLY):
                raise WorkflowError("contract_changed", "当前合同与首次分析证据不同。请重做分析后保存。")
        raw = {key: value for key, value in raw.items() if not key.startswith("preview")}
        if record.name in ("inspect_schema", "data_quality"):
            raw.setdefault("fields", list(profiles))
        if record.name != "weekly_metric" and any(profiles.get(name) == "string_id" for name in raw.get("group_by", ())):
            raise WorkflowError("private_group", "标识符分组不适合存入可复用报告。")
        params = _map_fields(record.name, raw, logical)
        if "date_window" in params:
            window = params["date_window"]
            dates.add((parse_iso_date(window["start"]), parse_iso_date(window["end"])))
            params["date_window"] = {"field": window["field"], "parameter": "window"}
        step_id = f"step_{index}"
        ids[record.evidence_id] = step_id
        metric = record.output.metric
        steps.append(Step(step_id, record.name, record.version, params, ids.get(parent),
                          metric.version if metric and record.name != "plot_result" else None))
    if len(dates) > 1:
        raise WorkflowError("ambiguous_period", "此分析使用多个独立期间，当前版本无法可靠参数化。")
    definition = checked_definition(Definition(tuple(fields.values()), BusinessContract() if weekly else None,
                                    ("start", "end") if dates else None, tuple(steps), tuple(ids[key] for key in roots)))
    return Capture(definition, outcome, ordered, {f.key: f.hint for f in fields.values()}, next(iter(dates), None))


def revise(definition: Definition, changes: dict[str, dict]) -> Definition:
    """Apply only the editable settings exposed by the library."""
    allowed = {"weekly_metric": {"metric", "group_by", "sort", "top_k"}, "plot_result": {"kind", "point_limit"}}
    if set(changes) - {step.step_id for step in definition.steps}:
        raise WorkflowError("invalid_edit", "没有这个流程步骤。")
    steps = []
    for step in definition.steps:
        edit = changes.get(step.step_id, {})
        if set(edit) - allowed.get(step.tool, set()):
            raise WorkflowError("invalid_edit", "当前界面不支持修改这个参数。")
        params = step.params | edit
        if step.tool == "weekly_metric" and not params.get("group_by"):
            params = {k: v for k, v in params.items() if k not in ("sort", "top_k")}
        steps.append(replace(step, params=params))
    return checked_definition(replace(definition, steps=tuple(steps)))
