"""Independent model projection and exact claim checking against task evidence."""

from __future__ import annotations

from dataclasses import dataclass
import json

from jsonschema import Draft202012Validator

from workspace.agent.policy import DataPolicy
from workspace.tools.charts import display_value
from workspace.tools.contracts import ExplicitRatio, Number, ToolResult

MAX_PROJECTED_GROUPS = 8
CLARIFICATIONS = {
    "metric": "请说明要计算的指标，以及分子、分母或纳入范围。",
    "window": "请选择所需期间，并明确开始日期和不包含的结束日期。",
    "contract": "请先在「周报合同」确认字段、期间及金额单位，再执行这个分析。",
    "visitors": "当前缺少访客数据。请确认转化率分子、分母和访客数据来源。",
    "refunds": "缺少可核对的净收入合同及退款证据。请确认退款纳入规则和退款明细来源。",
    "dimension": "请指定用于分组或统计的字段。",
    "task": "请明确希望完成的筛选、统计、分组或图表任务。",
}
LIMITATIONS = {
    "missing_data": "部分所需数据不可用。",
    "subset_display": "展示范围可能受分组或图表点数上限影响。",
    "no_causal_evidence": "当前结果为描述统计，因果解释需要单独验证。",
    "incomplete_task": "已有证据只覆盖了请求的一部分。",
}
_REF = {"type": "string", "pattern": "^ev_[0-9a-f]{64}$", "minLength": 67, "maxLength": 67}
_DAY = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "minLength": 10, "maxLength": 10}
_REFS = {"type": "array", "items": _REF, "uniqueItems": True, "maxItems": 8}
_CLAIM = {"type": "object", "additionalProperties": False,
          "required": ["ref", "path", "value", "unit", "windows"],
          "properties": {"ref": _REF, "path": {"type": "string", "pattern": r"^(value|selected_rows|valid_rows|missing_rows|duplicate_rows|(?:group|quality)\.[0-7])$"},
                         "value": {"type": ["string", "null"], "maxLength": 60}, "unit": {"type": ["string", "null"], "maxLength": 20},
                         "windows": {"type": "array", "maxItems": 8,
                                     "items": {"type": "array", "items": _DAY, "minItems": 2, "maxItems": 2}}}}
_ANSWER = Draft202012Validator({
    "type": "object", "additionalProperties": False,
    "required": ["status", "summary", "claims", "evidence_refs", "chart_refs", "limitations", "clarification_request"],
    "properties": {"status": {"enum": ["completed", "needs_clarification", "partial"]},
                   "summary": {"enum": ["verified_results", "needs_input", "partial_results"]},
                   "claims": {"type": "array", "items": _CLAIM, "uniqueItems": True, "maxItems": 12},
                   "evidence_refs": _REFS, "chart_refs": _REFS,
                   "limitations": {"type": "array", "uniqueItems": True, "maxItems": 4, "items": {"enum": list(LIMITATIONS)}},
                   "clarification_request": {"enum": [None, *CLARIFICATIONS]}},
})


class AnswerError(ValueError):
    pass


def parse_json(text: str, max_characters: int = 32_768) -> dict:
    if type(text) is not str or len(text) > max_characters:
        raise AnswerError("json_size")

    def unique_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise AnswerError("duplicate_json_key")
        return result

    def reject_constant(_constant):
        raise AnswerError("nonfinite_json")

    try:
        value = json.loads(text, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except (ValueError, TypeError, RecursionError):
        raise AnswerError("invalid_json") from None
    if type(value) is not dict:
        raise AnswerError("invalid_json_object")
    return value


@dataclass(frozen=True)
class Fact:
    label: str
    value: Number
    unit: str | None
    windows: tuple[tuple[str, str], ...]
    evidence_id: str

    @property
    def display(self) -> str:
        if self.value is None:
            return "无有效值"
        if isinstance(self.value, ExplicitRatio):
            return f"{self.value.decimal}（{self.value.numerator}/{self.value.denominator}）"
        return str(self.value)

    def wire(self, path: str, ref: str) -> dict:
        return {"ref": ref, "path": path, "value": display_value(self.value), "unit": self.unit,
                "windows": [list(window) for window in self.windows]}


def facts_for(record: ToolResult) -> dict[str, Fact]:
    out = record.output
    if out is None or out.shape == "chart":
        return {}
    windows = tuple((w.start, w.end) for w in out.scope.date_windows)

    def fact(label, value, unit):
        return Fact(label, value, unit, windows, record.evidence_id)

    facts = {"selected_rows": fact("选中记录", out.counts.selected_rows, "行")}
    if out.counts.valid_rows is not None:
        facts["valid_rows"] = fact("度量有效记录", out.counts.valid_rows, "行")
        facts["missing_rows"] = fact("度量缺失记录", out.counts.missing_rows, "行")
    if record.name == "data_quality":
        labels = {"missing": "缺失", "type_issues": "类型问题", "duplicate_values": "重复值",
                  "extra_duplicate_rows": "额外重复行", "records_with_duplicate_value": "含重复值的记录"}
        for i, (field, check, value) in enumerate(out.table.rows[:MAX_PROJECTED_GROUPS]):
            if field is not None:
                facts[f"quality.{i}"] = fact(f"{field} · {labels[check]}", value, "项" if check == "duplicate_values" else "行")
        duplicate = next(value for _, check, value in out.table.rows if check == "duplicate_rows")
        facts["duplicate_rows"] = fact("完全重复记录", duplicate, "行")
    if out.metric is not None:
        labels = {"paid_order_count": "已支付订单数", "paid_amount_sum": "已支付金额合计",
                  "paid_amount_mean": "已支付金额均值", "count": "计数", "count_distinct": "去重计数",
                  "sum": "求和", "mean": "均值", "min": "最小值", "max": "最大值"}
        label = labels[out.metric.id]
        if out.metric.field is not None and out.metric.contract is None:
            label = f"{label} · {out.metric.field}"
        facts["value"] = fact(label, out.value, out.metric.unit)
        width = len(out.group_fields)
        for i, row in enumerate(out.table.rows[:MAX_PROJECTED_GROUPS] if width else ()):
            group = " / ".join("缺失组" if value is None else str(value) for value in row[:width])
            facts[f"group.{i}"] = fact(f"{label} · {group}", row[width], out.metric.unit)
    return facts


def project(record: ToolResult, alias: str, reverse: dict[str, str], policy: DataPolicy) -> dict:
    if record.error is not None:
        return {"status": "error", "code": record.error.code}
    out = record.output
    projected = {"status": record.status, "ref": alias, "shape": out.shape,
                 "metric": out.metric.id if out.metric else None,
                 "facts": [fact.wire(path, alias) for path, fact in facts_for(record).items()]}
    if out.shape in ("groups", "daily"):
        width = len(out.group_fields)
        projected["groups"] = [policy.display_group(tuple(row[:width]), i)
                               for i, row in enumerate(out.table.rows[:MAX_PROJECTED_GROUPS])]
    if out.chart is not None:
        projected["source_ref"] = reverse.get(record.parent_evidence)
    return projected


@dataclass(frozen=True)
class VerifiedAnswer:
    status: str
    summary: str
    facts: tuple[Fact, ...] = ()
    evidence: tuple[ToolResult, ...] = ()
    charts: tuple[ToolResult, ...] = ()
    limitations: tuple[str, ...] = ()
    clarification: str | None = None


def verify_answer(text: str, records: dict[str, ToolResult], dataset_id: str, context_id: str) -> VerifiedAnswer:
    value = parse_json(text, 16_384)
    if not _ANSWER.is_valid(value):
        raise AnswerError("answer_schema")
    status = value["status"]
    summary_keys = {"completed": "verified_results", "partial": "partial_results", "needs_clarification": "needs_input"}
    if value["summary"] != summary_keys[status]:
        raise AnswerError("summary_status_mismatch")

    def resolve(ref):
        record = records.get(ref)
        if (record is None or record.output is None or record.dataset_id != dataset_id
                or record.context_id != context_id):
            raise AnswerError("unknown_evidence")
        return record

    refs = value["evidence_refs"]
    evidence = tuple(resolve(ref) for ref in refs)
    if any(record.output.chart is not None for record in evidence):
        raise AnswerError("wrong_evidence_type")
    charts = tuple(resolve(ref) for ref in value["chart_refs"])
    sources = {record.evidence_id for record in evidence}
    for chart in charts:
        if chart.output.chart is None or chart.output.chart.source_evidence != chart.parent_evidence or chart.parent_evidence not in sources:
            raise AnswerError("chart_source_mismatch")
    facts = []
    declared = set()
    for claim in value["claims"]:
        ref = claim["ref"]
        if ref not in refs:
            raise AnswerError("claim_not_declared")
        record = resolve(ref)
        path = claim["path"]
        fact = facts_for(record).get(path)
        if fact is None or claim != fact.wire(path, ref):
            raise AnswerError("claim_mismatch")
        facts.append(fact)
        declared.add(ref)
    declared.update(ref for ref, record in zip(refs, evidence, strict=True)
                    if record.evidence_id in {chart.parent_evidence for chart in charts})
    clarification = value["clarification_request"]
    restrictions = tuple(LIMITATIONS[item] for item in value["limitations"])
    if status == "needs_clarification":
        if not clarification or evidence or charts or facts:
            raise AnswerError("clarification_shape")
        return VerifiedAnswer(status, "需要确认分析口径", limitations=restrictions, clarification=CLARIFICATIONS[clarification])
    if clarification is not None or not (facts or charts) or declared != set(refs):
        raise AnswerError("answer_without_fact")
    summary = "已核对的分析结果" if status == "completed" else "已核对的部分结果"
    return VerifiedAnswer(status, summary, tuple(facts), evidence, charts, restrictions)
