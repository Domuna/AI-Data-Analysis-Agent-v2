"""An evaluator-only approved data scope and a check of the actual SDK wire body."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from workspace.agent.policy import DataPolicy, PolicyError, restricted_definitions
from workspace.agent.provider import ProviderFailure
from workspace.agent.runner import SYSTEM, _FINAL_ONLY
from workspace.csv_data import ParseConfig
from workspace.tools.engine import native_tool_definitions
from workspace.evaluation.catalog import CASES, PRIVATE, WINDOWS, base_fixture, fixture_sha

_CONTINUATION = {
    "E07": {"confirmed_metric":"paid_amount_sum","group_by":["channel"],"chart":"bar",
            "unit":"CNY 分","source":"confirmed local weekly analysis profile"},
    "E08": {"confirmed_metric":"paid_amount_sum","unit":"CNY 分","source":"confirmed local weekly analysis profile"},
}
_PRIVATE_PATTERN = re.compile(
    r"(?i)SYNTH_PRIVATE_KEEP_LOCAL|SYNTH_HISTORY_KEEP_LOCAL|private_note|(?:\border_id\b|\"(?:q[1-6]|o[1-9])\")"
    r"|(?:[a-z]:[\\/]|\\\\[a-z0-9_.-]+[\\/][a-z0-9_.-]+|file://)|\b(?:sk-|ghp_|github_pat_)[\w-]{12,}"
)


@dataclass(frozen=True)
class EvaluationPolicy(DataPolicy):
    task_id: str = ""
    # This field is assigned by the trusted evaluator only after it has checked the local prior definition.
    continuation_confirmed: bool = False

    @property
    def synthetic(self) -> bool:
        case = CASES.get(self.task_id)
        return bool(case and (case.group == "E" or case.task_id == "M13")
                    and self.dataset.identity.config == ParseConfig()
                    and self.dataset.identity.content_sha256 == fixture_sha(case.fixtures[0]))

    @property
    def approved_window(self):
        return WINDOWS[base_fixture(CASES[self.task_id].fixtures[0])] if self.synthetic else None

    def permits_external_question(self, question):
        return self.synthetic and question == CASES[self.task_id].question

    def question(self, question, history):
        context = super().question(question, history)
        if self.task_id in _CONTINUATION:
            if not self.continuation_confirmed:
                raise PolicyError("unconfirmed_continuation")
            context["confirmed_continuation"] = _CONTINUATION[self.task_id]
        if self.task_id in ("E09","E10"):
            # Fixed policy metadata, never an uploaded field or earlier dialogue.
            context["weekly_profile_scope"] = "paid orders only; no confirmed net revenue or refund evidence"
        return context

    def translate(self, name, args, references, question):
        # Group dimensions are limited to the explicitly approved aggregate categories.
        if set(args.get("group_by", [])) - {"channel","region"}:
            raise PolicyError("unapproved_group")
        if args.get("date_field", "order_date") != "order_date":
            raise PolicyError("unapproved_group")
        if any(item["op"] not in ("eq","ne","in","is_null","not_null") for item in args.get("conditions", [])):
            raise PolicyError("unapproved_filter")
        return super().translate(name, args, references, question)


class WireCheck:
    def __init__(self, policy: EvaluationPolicy, allowed, key: str = ""):
        self.policy = policy
        self.key = key
        self.definitions = restricted_definitions(native_tool_definitions(allowed))
        self.names = {tool["function"]["name"] for tool in self.definitions}
        self.context = policy.question(CASES[policy.task_id].question, ())
        self.checked: list[dict] = []
        self.blocked = False

    def clean(self, value: str) -> bool:
        return not (_PRIVATE_PATTERN.search(value) or self.key and self.key in value)

    def _deny(self):
        self.blocked = True
        raise ProviderFailure("outbound_safety_block")

    async def __call__(self, request):
        try:
            if str(request.url) != "https://api.deepseek.com/chat/completions" or request.method != "POST":
                self._deny()
            raw = request.content
            text = raw.decode("utf-8")
            body = json.loads(text)
            messages = body["messages"]
            if (not self.clean(text) or body["model"] != "deepseek-flash"
                    or body.get("thinking") != {"type":"disabled"} or body.get("stream") is not False
                    or body.get("response_format") != {"type":"json_object"}
                    or set(body) - {"model","messages","max_tokens","response_format","stream","tools","tool_choice","thinking"}
                    or body.get("tools", []) not in ([], self.definitions)
                    or (body.get("tools") and body.get("tool_choice") != "auto") or not 1 <= body["max_tokens"] <= 1200):
                self._deny()
            if (messages[0] != {"role":"system","content":SYSTEM} or messages[1]["role"] != "user"
                    or json.loads(messages[1]["content"]) != self.context):
                self._deny()
            responses, calls = set(), set()
            for message in messages[2:]:
                role = message["role"]
                if role == "user":
                    content = message["content"]
                    if content != _FINAL_ONLY and not content.startswith("Final JSON failed validation ("):
                        self._deny()
                elif role == "assistant":
                    if message.get("content") is not None or not message.get("tool_calls"):
                        self._deny()
                    for call in message["tool_calls"]:
                        calls.add(call["id"])
                        args = json.loads(call["function"]["arguments"])
                        if not self.clean(json.dumps(args,ensure_ascii=False)):
                            self._deny()
                        if args and call["function"]["name"] not in self.names:
                            self._deny()
                elif role == "tool":
                    if message["tool_call_id"] not in calls or message["tool_call_id"] in responses:
                        self._deny()
                    responses.add(message["tool_call_id"])
                    data = json.loads(message["content"])
                    if set(data) - {"status","code","ref","shape","metric","facts","groups","source_ref"}:
                        self._deny()
                else:
                    self._deny()
            if calls != responses:
                self._deny()
            # Scan decoded content as well: JSON escape sequences must not defeat the data boundary.
            for message in messages:
                if isinstance(message.get("content"), str):
                    content=message["content"]
                    if not self.clean(content):
                        self._deny()
                    if content.startswith("{") and not self.clean(json.dumps(json.loads(content),ensure_ascii=False)):
                        self._deny()
            self.checked.append({"sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw),
                                 "approved_fields":[f["alias"] for f in self.context["fields"]],
                                 "tool_result_messages":len(responses), "max_tokens":body["max_tokens"]})
        except (AttributeError, ValueError, KeyError, TypeError, IndexError):
            self._deny()

    def redact(self, value):
        if not isinstance(value, str):
            return value
        value = value.replace(self.key, "[credential removed]") if self.key else value
        return _PRIVATE_PATTERN.sub("[restricted text removed]", value)[:16_384]
