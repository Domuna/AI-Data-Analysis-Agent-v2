"""Bound replay against the existing dispatcher and record scoped evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from time import monotonic

from workspace.csv_data import Dataset
from workspace.tools.contracts import ToolRequest, ToolResult, digest
from workspace.tools.engine import ToolSession
from workspace.weekly_contract import BUSINESS_TIMEZONE, ContractIssue, ContractReport, validate_weekly_csv
from workspace.workflow import (
    UNIT, WEEKLY_FIELDS, Capture, Definition, WorkflowError, bind_arguments, checked_definition,
)
from workspace.workflow_storage import RunRecord, Version, WorkflowStore

MAX_SECONDS = 120
_ISSUES = {
    "missing_mapping": "未映射必需逻辑字段",
    "missing_column": "映射的源列不存在",
    "duplicate_mapping": "不同逻辑字段映射到同一列",
    "invalid_mapping": "字段映射包含未知逻辑字段",
    "type_mismatch": "逻辑类型不兼容",
    "invalid_window": "请选择有效期间，开始早于结束",
    "unexpected_window": "此流程没有可调整期间",
    "mapping_unconfirmed": "请确认映射与源字段业务含义",
    "incompatible_unit": "金额单位不兼容，周报仅接受 CNY 分",
    "incompatible_grain": "订单粒度不兼容，需一行一单",
    "incompatible_timezone": "日期定义不兼容，需 Asia/Shanghai 日历日期",
    "invalid_id": "订单 ID 缺失或含首尾空白",
    "duplicate_order_id": "订单 ID 不唯一",
    "unknown_status": "订单状态超出已确认枚举",
    "invalid_amount": "金额值应为整数分或缺失",
    "invalid_dimension": "维度缺失或含首尾空白",
    "invalid_date": "日期值应为有效的 YYYY-MM-DD",
    "source_unconfirmed": "业务口径未确认",
}


def describe_issue(issue: ContractIssue) -> str:
    return _ISSUES.get(issue.code, issue.code)


@dataclass(frozen=True)
class RunInput:
    mapping: dict[str, str | None]
    confirmed: bool
    start: date | None = None
    end: date | None = None
    unit: str | None = None
    grain: str | None = None
    timezone: str | None = None

    @property
    def dates(self) -> tuple[date, date] | None:
        if type(self.start) is date and type(self.end) is date:
            return self.start, self.end
        return None


@dataclass(frozen=True)
class Preflight:
    issues: tuple[ContractIssue, ...]
    contract: ContractReport | None
    quality: dict


def preflight(definition: Definition, dataset: Dataset, inputs: RunInput) -> Preflight:
    definition = checked_definition(definition)
    issues = []
    if not inputs.confirmed:
        issues.append(ContractIssue("mapping_unconfirmed"))
    if definition.runtime_window:
        if inputs.dates is None or inputs.end <= inputs.start:
            issues.append(ContractIssue("invalid_window"))
    elif inputs.start is not None or inputs.end is not None:
        issues.append(ContractIssue("unexpected_window"))
    expected = {field.key for field in definition.fields}
    profiles = {profile.name: profile for profile in dataset.fields}
    names = []
    checks = {}
    if set(inputs.mapping) - expected:
        issues.append(ContractIssue("invalid_mapping"))
    for field in definition.fields:
        name = inputs.mapping.get(field.key)
        if not name:
            issues.append(ContractIssue("missing_mapping", field.key))
            continue
        profile = profiles.get(name)
        if profile is None:
            issues.append(ContractIssue("missing_column", field.key))
            continue
        names.append(name)
        checks[field.key] = {"missing": profile.missing, "profile_type_issues": profile.invalid}
        if not (definition.contract and field.key in WEEKLY_FIELDS) and (
                profile.logical_type != field.logical_type or profile.invalid
        ):
            issues.append(ContractIssue("type_mismatch", field.key, profile.invalid or 1))
    if len(names) != len(set(names)):
        issues.append(ContractIssue("duplicate_mapping"))
    contract = None
    if definition.contract:
        if inputs.unit != UNIT:
            issues.append(ContractIssue("incompatible_unit", "amount"))
        if inputs.grain != "one_order_per_row":
            issues.append(ContractIssue("incompatible_grain"))
        if inputs.timezone != BUSINESS_TIMEZONE:
            issues.append(ContractIssue("incompatible_timezone", "order_date"))
        if not issues:
            mapping = {key: inputs.mapping[key] for key in WEEKLY_FIELDS}
            contract = validate_weekly_csv(dataset, mapping, inputs.start, inputs.end, True)
            issues.extend(contract.issues)
    quality = {"rows": len(dataset.frame), "columns": len(dataset.fields), "duplicate_rows": dataset.duplicate_rows,
               "fields": checks, "issues": [asdict(issue) for issue in issues]}
    return Preflight(tuple(issues), contract, quality)


def _input_snapshot(dataset: Dataset, inputs: RunInput) -> dict:
    return {"content_sha256": dataset.identity.content_sha256, "parser": asdict(dataset.identity.config),
            "mapping": inputs.mapping, "confirmed": inputs.confirmed, "unit": inputs.unit,
            "grain": inputs.grain, "timezone": inputs.timezone,
            "start": inputs.start.isoformat() if type(inputs.start) is date else None,
            "end": inputs.end.isoformat() if type(inputs.end) is date else None}


def archive_step(step_id: str, record: ToolResult) -> dict:
    evidence = record.evidence()
    if evidence["output"] is not None:
        evidence["output"].pop("preview", None)
    if evidence["parameters"]:
        evidence["parameters"] = {key: value for key, value in evidence["parameters"].items()
                                  if not key.startswith("preview")}
    return {"step_id": step_id, "evidence": evidence}


def _summary(definition: Definition, steps: list[dict]) -> dict:
    selected = [item["evidence"] for item in steps if item["step_id"] in definition.outputs]
    finished = bool(selected) and len(selected) == len(definition.outputs)
    return {"outputs": list(definition.outputs), "output_digest": digest([
        (item["step_id"], item["evidence"]["result_digest"]) for item in steps
    ]), "empty": finished and all(item["status"] == "empty" for item in selected)}


def save_capture(store: WorkflowStore, candidate: Capture, dataset: Dataset, name: str, description: str,
                 *, confirmed: bool) -> str:
    if not confirmed or candidate.source.dataset_id != dataset.identity.dataset_id:
        raise WorkflowError("save_unconfirmed", "请确认保存当前分析的流程及聚合证据。")
    definition = candidate.definition
    start, end = candidate.dates or (None, None)
    business = definition.contract
    inputs = RunInput(candidate.mapping, True, start, end, business.unit if business else None,
                      business.grain if business else None, business.timezone if business else None)
    check = preflight(definition, dataset, inputs)
    if check.issues:
        raise WorkflowError("source_preflight_failed", "原分析的数据字段或业务合同无法通过流程预检。")
    steps = [archive_step(step.step_id, record) for step, record in zip(definition.steps, candidate.records, strict=True)]
    payload = {"schema_version": 1, "input": _input_snapshot(dataset, inputs), "quality": check.quality, "steps": steps,
               "source_task_id": candidate.source.task_id, "execution_context": candidate.source.context_id,
               "limitations": list(candidate.source.answer.limitations), "model_requests": candidate.source.stats.requests,
               "provider": candidate.source.provider, **_summary(definition, steps)}
    return store.create(name, description, definition, origin=(dataset.identity.dataset_id, payload))


def replay(store: WorkflowStore, version: Version, dataset: Dataset, inputs: RunInput, request_id: str) -> RunRecord:
    definition = checked_definition(version.definition)
    dataset_id = dataset.identity.dataset_id
    snapshot = {"schema_version": 1, "input": _input_snapshot(dataset, inputs), "model_requests": 0, "steps": []}
    fingerprint = digest([version.workflow_id, version.version, dataset_id, snapshot["input"]])
    run_id, created = store.reserve(version, dataset_id, request_id, fingerprint, snapshot)
    if not created:
        return store.run(run_id)

    context_id = f"workflow:{run_id}"
    snapshot["execution_context"] = context_id
    start = monotonic()
    status = "failed"
    try:
        check = preflight(definition, dataset, inputs)
        snapshot["quality"] = check.quality
        if check.issues:
            raise WorkflowError("preflight_failed", "预检未通过，未执行任何工具。")
        dispatcher = ToolSession(dataset, context_id, {(item.tool, item.tool_version) for item in definition.steps})
        saved: dict[str, ToolResult] = {}
        for item in definition.steps:
            if monotonic() - start >= MAX_SECONDS:
                raise WorkflowError("run_timeout", "重放超出时间预算，未执行剩余步骤。")
            parent = saved.get(item.source)
            args = bind_arguments(item, inputs.mapping, inputs.dates, parent.evidence_id if parent else None)
            result = dispatcher.execute(ToolRequest(dataset_id, context_id, item.tool, item.tool_version, args),
                                        check.contract)
            snapshot["steps"].append(archive_step(item.step_id, result))
            if result.status == "error":
                snapshot["failed_step"] = item.step_id
                raise WorkflowError(result.error.code, str(result.error.message))
            if monotonic() - start >= MAX_SECONDS:
                raise WorkflowError("run_timeout", "重放超出时间预算，未发布完整结果。")
            saved[item.step_id] = result
        snapshot.update(_summary(definition, snapshot["steps"]))
        status = "empty" if snapshot["empty"] else "completed"
    except WorkflowError as error:
        snapshot["error"] = {"code": error.code, "message": str(error)}
    except Exception:
        snapshot["error"] = {"code": "internal_replay_error", "message": "本地重放中断，未发布完整结果。"}
    snapshot["elapsed_ms"] = round((monotonic() - start) * 1000)
    return store.finish(run_id, status, snapshot)
