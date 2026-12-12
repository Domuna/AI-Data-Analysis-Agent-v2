"""One entry point for tool validation, dispatch and scoped evidence references."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from collections.abc import Collection
from dataclasses import asdict

from workspace.csv_data import MAX_BYTES, MAX_COLUMNS, MAX_FIELD_CHARS, MAX_ROWS, Dataset
from workspace.tools.contracts import Output, ToolRejected, ToolRequest, ToolResult, canonical_json, digest
from workspace.tools.registry import REGISTRY, VALIDATORS, Invocation
from workspace.weekly_contract import ContractReport

MAX_EVIDENCE = 24
_NAME = re.compile(r"[a-z][a-z_0-9]{0,63}")


def _bounded_parameters(value: object) -> str:
    nodes, characters = 0, 0

    def visit(item: object, depth: int) -> None:
        nonlocal nodes, characters
        nodes += 1
        if depth > 8 or nodes > 400:
            raise ToolRejected("parameter_limit", "工具参数超过复杂度限制。")
        if type(item) is str:
            characters += len(item)
            if len(item) > MAX_FIELD_CHARS or characters > 32_768:
                raise ToolRejected("parameter_limit", "工具参数超过文本长度限制。")
        elif type(item) is dict:
            if len(item) > 50:
                raise ToolRejected("parameter_limit", "工具参数超过对象字段限制。")
            for key, child in item.items():
                if type(key) is not str:
                    raise ToolRejected("invalid_parameters", "工具参数必须使用 JSON 对象与受支持的值。")
                visit(key, depth + 1)
                visit(child, depth + 1)
        elif type(item) is list:
            if len(item) > 50:
                raise ToolRejected("parameter_limit", "工具参数超过数组长度限制。")
            for child in item:
                visit(child, depth + 1)
        elif not (item is None or type(item) is bool or type(item) is int and item.bit_length() <= 53):
            raise ToolRejected("invalid_parameters", "工具参数必须使用受支持的 JSON 值。数值筛选阈值使用字符串。")

    if type(value) is not dict:
        raise ToolRejected("invalid_parameters", "工具参数必须是 JSON 对象。")
    visit(value, 0)
    return canonical_json(value)


def _output_data(output: Output | None) -> dict | None:
    if output is None:
        return None
    body = asdict(output)
    body.pop("selection")
    if body["chart"] is not None:
        body["chart"].pop("source_evidence")
    return body


def native_tool_definitions(allowed: Collection[tuple[str, int]] | None = None) -> list[dict]:
    """Return original Tool Calling descriptors as detached JSON values."""
    return [
        {"type": "function", "function": {"name": f"{tool.name}_v{tool.version}",
         "description": tool.description, "parameters": json.loads(canonical_json(tool.parameters))}}
        for key, tool in REGISTRY.items() if allowed is None or key in allowed
    ]


class ToolSession:
    def __init__(self, dataset: Dataset, context_id: str,
                 allowed: Collection[tuple[str, int]] | None = None) -> None:
        self._dataset = dataset
        self._context_id = context_id
        self._allowed = frozenset(REGISTRY if allowed is None else allowed)
        self._records: OrderedDict[str, ToolResult] = OrderedDict()

    def get(self, evidence_id: str) -> ToolResult | None:
        record = self._records.get(evidence_id)
        if (record is not None and record.context_id == self._context_id
                and record.dataset_id == self._dataset.identity.dataset_id):
            return record
        return None

    def records(self) -> tuple[ToolResult, ...]:
        return tuple(reversed(self._records.values()))

    def execute(self, request: ToolRequest, contract: ContractReport | None = None) -> ToolResult:
        dataset_id = self._dataset.identity.dataset_id
        name = request.name if type(request.name) is str and _NAME.fullmatch(request.name) else "unknown"
        version = request.version if type(request.version) is int and 1 <= request.version <= 999 else None
        params_json = None
        source = output = failure = None
        status = "error"
        try:
            key = (name, version)
            tool = REGISTRY.get(key)
            if tool is None:
                raise ToolRejected("unknown_tool", "工具名称或版本未登记。")
            if key not in self._allowed:
                raise ToolRejected("tool_denied", "当前执行上下文未授权该工具。")
            if request.dataset_id != dataset_id or request.context_id != self._context_id:
                raise ToolRejected("scope_mismatch", "请求的数据集或上下文已变更，请重新选择。")
            rows, cols = self._dataset.frame.shape
            if rows > MAX_ROWS or cols > MAX_COLUMNS or self._dataset.identity.size_bytes > MAX_BYTES:
                raise ToolRejected("dataset_limit", "数据集超过工作区容量限制。")

            encoded = _bounded_parameters(request.parameters)
            params = json.loads(encoded)
            if not VALIDATORS[key].is_valid(params):
                raise ToolRejected("invalid_parameters", "参数不符合该版本工具的 JSON Schema。")
            if "source_ref" in params:
                candidate = self.get(params["source_ref"])
                if candidate is None:
                    raise ToolRejected("unknown_reference", "当前上下文无法访问所给证据引用。")
                if candidate.output is None or candidate.output.shape not in tool.source_shapes:
                    raise ToolRejected("wrong_reference_type", "证据的结果类型不符合工具要求。")
                source = candidate

            invocation = Invocation(self._dataset, params, source, contract)
            tool.check(invocation)
            params_json = encoded
            candidate_output = tool.run(invocation)
            if candidate_output.shape not in tool.result_shapes:
                raise ToolRejected("invalid_result_type", "工具返回了未登记的结果类型。")
            output = candidate_output
            status = "empty" if output.counts.selected_rows == 0 else "ok"
        except ToolRejected as rejection:
            failure = rejection
        except Exception:
            failure = ToolRejected("execution_failed", "本地执行失败。未记录部分结果或源值。")

        if failure is not None and source is not None:
            failure.counts = failure.counts or source.output.counts
            failure.scope = failure.scope or source.output.scope
            failure.metric = failure.metric or source.output.metric
        normalized = json.loads(params_json) if params_json is not None else None
        if normalized is not None and source is not None:
            normalized["source_ref"] = source.result_digest
        result_digest = digest({
            "schema_version": 1, "dataset_id": dataset_id, "name": name, "version": version,
            "status": status, "params": normalized, "source_result": source.result_digest if source else None,
            "output": _output_data(output), "error": asdict(failure.error) if failure else None,
            "failure_counts": asdict(failure.counts) if failure and failure.counts else None,
            "failure_scope": asdict(failure.scope) if failure and failure.scope else None,
            "failure_metric": asdict(failure.metric) if failure and failure.metric else None,
        })
        parent = source.evidence_id if source else None
        evidence_id = "ev_" + digest([1, self._context_id, result_digest, parent])
        result = ToolResult(evidence_id, result_digest, dataset_id, self._context_id, name, version, status,
                            params_json, parent, output, failure.error if failure else None,
                            failure.counts if failure else None, failure.scope if failure else None,
                            failure.metric if failure else None)
        self._records[result.evidence_id] = result
        self._records.move_to_end(result.evidence_id)
        if len(self._records) > MAX_EVIDENCE:
            self._records.popitem(last=False)
        return result
