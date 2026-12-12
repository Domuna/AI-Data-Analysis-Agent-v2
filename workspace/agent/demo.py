"""A deterministic, offline demo that sends native tool calls through the same loop."""

import json

from workspace.agent.provider import Reply, ToolCall


def _clarify(reason: str) -> Reply:
    return Reply(json.dumps({"status": "needs_clarification", "summary": "needs_input", "claims": [],
                             "evidence_refs": [], "chart_refs": [], "limitations": [], "clarification_request": reason}))


class DemoProvider:
    label = "Mock · 本地示例"

    async def complete(self, messages, tools, *, timeout, max_tokens) -> Reply:
        context = json.loads(messages[1]["content"])
        question = context["question"]
        if context["prior_local_questions"] and any(k in question for k in ("继续", "按渠道", "按地区", "改为")):
            question = context["prior_local_questions"][-1] + " " + question
        if "转化" in question or "访客" in question:
            return _clarify("visitors")
        if "净收入" in question or "退款口径" in question:
            return _clarify("metric")

        tool_messages = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        valid = [m for m in tool_messages if m["status"] != "error"]
        chart_requested = any(word in question for word in ("图", "可视化", "趋势"))
        if not tool_messages:
            if any(word in question for word in ("已支付", "周报", "销售额")):
                if not context["weekly_confirmed"]:
                    return _clarify("contract")
                metric = "paid_order_count" if "订单数" in question else "paid_amount_mean" if "均" in question else "paid_amount_sum"
                params = {"metric": metric}
                if "趋势" in question or "按日" in question or "折线" in question:
                    params["by_day"] = True
                elif "地区" in question or "渠道" in question or chart_requested:
                    params |= {"group_by": ["region" if "地区" in question else "channel"], "sort": "value_desc"}
                return Reply(calls=(ToolCall("mock_1", "weekly_metric_v1", json.dumps(params)),))
            if any(word in question for word in ("质量", "重复", "缺失")):
                return Reply(calls=(ToolCall("mock_1", "data_quality_v1", "{}"),))
            if any(word in question for word in ("字段", "结构")):
                return Reply(calls=(ToolCall("mock_1", "inspect_schema_v1", "{}"),))
            if any(word in question for word in ("行数", "多少行", "多少记录", "多少条", "记录数")):
                return Reply(calls=(ToolCall("mock_1", "aggregate_v1", '{"operation":"count"}'),))
            return _clarify("metric" if "金额" in question else "task")

        source = next((r for r in valid if r["shape"] != "chart"), None)
        if source is None:
            return _clarify("contract" if any("contract" in m.get("code", "") for m in tool_messages) else "task")
        chart = next((r for r in valid if r["shape"] == "chart"), None)
        if chart_requested and len(tool_messages) == 1 and source["shape"] in ("groups", "daily"):
            params = {"source_ref": source["ref"], "kind": "line" if source["shape"] == "daily" else "bar"}
            return Reply(calls=(ToolCall("mock_2", "plot_result_v1", json.dumps(params)),))

        facts = source["facts"]
        primary = next((f for f in facts if f["path"] == "value"), None)
        chosen = [primary] if primary is not None else [f for f in facts if f["path"] in ("selected_rows", "duplicate_rows")]
        if primary is not None:
            chosen.extend(f for f in facts if f["path"] in ("valid_rows", "missing_rows") or f["path"].startswith("group."))
        partial = chart_requested and chart is None
        return Reply(json.dumps({"status": "partial" if partial else "completed",
                                 "summary": "partial_results" if partial else "verified_results",
                                 "claims": chosen[:12], "evidence_refs": [source["ref"]],
                                 "chart_refs": [chart["ref"]] if chart else [],
                                 "limitations": ["incomplete_task"] if partial else [], "clarification_request": None}))

    async def close(self) -> None:
        return None
