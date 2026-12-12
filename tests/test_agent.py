"""Native protocol and evidence tests with no model-network traffic."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from scripts.phase03b_pilot import Journal, grade
from tests.test_workspace import CONFIG, MAPPING, W1, W2, WINDOW_1, WINDOW_2
from workspace.agent.answer import CLARIFICATIONS, AnswerError, verify_answer
from workspace.agent.demo import DemoProvider
from workspace.agent.policy import DataPolicy, PILOT_QUESTIONS
from workspace.agent.provider import OpenAICompatibleProvider, ProviderFailure, Reply, ScriptedProvider, Settings, ToolCall
from workspace.agent.runner import PILOT_BUDGET, Budget, analyze
from workspace.csv_data import parse_csv
from workspace.session import WorkspaceSession
from workspace.weekly_contract import validate_weekly_csv


def policy_of(path=W1, window=WINDOW_1, external=False, approved=False):
    dataset = parse_csv(path.read_bytes(), CONFIG)
    report = validate_weekly_csv(dataset, MAPPING, *window, True)
    return DataPolicy(dataset, report, external, approved)


def wire_call(call_id, name, **args):
    return ToolCall(call_id, f"{name}_v1", json.dumps(args))


def responses(messages):
    return [json.loads(record["content"]) for record in messages if record["role"] == "tool"]


def finish(projected, *, value=None, change=None, charts=()):
    claim = next(fact for fact in projected["facts"] if fact["path"] == (value or "value"))
    if change:
        claim = claim | change
    return Reply(json.dumps({"status": "completed", "summary": "verified_results", "claims": [claim],
                             "evidence_refs": [projected["ref"]], "chart_refs": list(charts),
                             "limitations": [], "clarification_request": None}))


def local_final(messages, _tools):
    return finish(responses(messages)[-1])


class AgentLoopTests(unittest.IsolatedAsyncioTestCase):
    async def run_script(self, script, question="合计金额", policy=None, **options):
        provider = ScriptedProvider(script)
        result = await analyze(provider, policy or policy_of(), "test-agent", question, **options)
        return result, provider

    async def test_normal_single_tool_and_no_network_sdk(self):
        with patch("openai.AsyncOpenAI", side_effect=AssertionError("offline SDK constructed")):
            r, p = await self.run_script([Reply(calls=(wire_call("a", "weekly_metric", metric="paid_amount_sum"),)), local_final])
        self.assertEqual((r.status, r.stats.requests, r.stats.tools), ("completed", 2, 1))
        self.assertEqual((r.answer.facts[0].value, r.answer.facts[0].unit), (26000, "CNY 分"))
        self.assertEqual(p.requests[1]["messages"][-1]["tool_call_id"], "a")

    async def test_m01_multi_call_and_real_dependency_with_chart(self):
        def select_aggregate(messages, _defs):
            selected = responses(messages)[0]
            return Reply(calls=(wire_call("c", "aggregate", operation="sum", field="amount", numeric_type="integer",
                                         group_by=["channel"], source_ref=selected["ref"], sort="value_desc"),))

        def chart(messages, _defs):
            sources = responses(messages)
            return Reply(calls=(wire_call("d", "plot_result", kind="bar", source_ref=sources[-1]["ref"]),))

        def complete(messages, _defs):
            source, chart_result = responses(messages)[-2:]
            return finish(source, charts=[chart_result["ref"]])

        batch = Reply(calls=(wire_call("a", "filter_rows", date_window={"field": "order_date", "start": "2026-06-01", "end": "2026-06-08"},
                                      conditions=[{"op": "eq", "field": "status", "value": "paid"}]),
                             wire_call("b", "inspect_schema")))
        result, provider = await self.run_script([batch, select_aggregate, chart, complete])
        self.assertEqual((result.status, result.stats.requests, result.stats.tools), ("completed", 4, 4))
        messages = provider.requests[1]["messages"]
        self.assertEqual([c["id"] for c in messages[-3]["tool_calls"]], ["a", "b"])
        self.assertEqual([m["tool_call_id"] for m in messages[-2:]], ["a", "b"])
        self.assertEqual(result.answer.facts[0].value, 26000)
        chart_result, = result.answer.charts
        self.assertEqual(chart_result.parent_evidence, result.trace[-2].result.evidence_id)
        self.assertEqual(chart_result.output.chart.points, ((('web',), 20000), (('store',), 6000)))

    async def test_m02_and_demo_clarify_without_tools(self):
        result = await analyze(DemoProvider(), policy_of(), "test-agent", "计算转化率")
        self.assertEqual((result.status, result.stats.tools), ("needs_clarification", 0))
        self.assertIn("访客", result.answer.clarification)

    async def test_m03_unregistered_and_permission_rejection(self):
        result, _ = await self.run_script([Reply(calls=(ToolCall("a", "unregistered_v1", "{}"),)),
                                            Reply(calls=(wire_call("b", "aggregate", operation="count"),))], allowed=[])
        self.assertEqual([trace.error for trace in result.trace], ["unknown_tool", "tool_denied"])
        self.assertEqual((result.status, result.error), ("failed", "no_progress"))
        self.assertTrue(all(trace.result is None for trace in result.trace))

    async def test_m04_field_repair_uses_real_tool(self):
        r, _ = await self.run_script([Reply(calls=(wire_call("a", "aggregate", operation="sum", field="absent", numeric_type="integer"),)),
                                      Reply(calls=(wire_call("b", "weekly_metric", metric="paid_amount_sum"),)), local_final])
        self.assertEqual([trace.error for trace in r.trace], ["unknown_field_alias", None])
        self.assertEqual(r.answer.facts[0].value, 26000)

    async def test_m05_invalid_json_and_model_cannot_override_scope(self):
        r, _ = await self.run_script([Reply(calls=(ToolCall("a", "aggregate_v1", '{"operation":"count","operation":"sum"}'),)),
                                      Reply(calls=(wire_call("b", "aggregate", operation="count", dataset_id="untrusted"),))])
        self.assertEqual([t.error for t in r.trace], ["invalid_parameters", "invalid_parameters"])
        self.assertEqual(r.error, "no_progress")

    async def test_m06_repeat_stops_and_budgets_are_hard(self):
        script = [Reply(calls=(wire_call(i, "aggregate", operation="count"),)) for i in ("a", "b", "c")]
        r, _ = await self.run_script(script)
        self.assertEqual((r.status, r.error, r.stats.requests, r.stats.tools), ("partial", "no_progress", 3, 3))
        self.assertEqual([t.error for t in r.trace[1:]], ["repeated_call", "repeated_call"])
        r, _ = await self.run_script(script, budget=Budget(model_requests=1))
        self.assertEqual((r.error, r.stats.requests), ("model_budget", 1))
        r, _ = await self.run_script(script, budget=Budget(tool_calls=1))
        self.assertEqual((r.error, r.stats.tools), ("tool_budget", 1))
        r, p = await self.run_script(script, budget=Budget(total_input=1))
        self.assertEqual((r.error, len(p.requests)), ("token_budget", 0))

    async def test_m07_timeout_retry_and_auth_failure(self):
        call = Reply(calls=(wire_call("b", "weekly_metric", metric="paid_amount_sum"),))
        r, _ = await self.run_script([ProviderFailure("model_timeout", retryable=True), call, local_final])
        self.assertEqual((r.status, r.stats.retries, r.stats.requests), ("completed", 1, 3))
        auth, _ = await self.run_script([ProviderFailure("authentication_failed"), call, local_final])
        self.assertEqual((auth.status, auth.error, auth.stats.requests, auth.stats.retries), ("failed", "authentication_failed", 1, 0))

    async def test_m08_and_expired_evidence_cannot_be_used(self):
        one, p = await self.run_script([Reply(calls=(wire_call("a", "filter_rows"),)),
                                        lambda messages, _: finish(responses(messages)[-1], value="selected_rows")])
        reference = responses(p.requests[-1]["messages"])[0]["ref"]
        two, _ = await self.run_script([Reply(calls=(wire_call("b", "aggregate", operation="count", source_ref=reference),)),
                                        Reply(calls=(wire_call("c", "weekly_metric", metric="paid_amount_sum"),)), local_final],
                                       policy=policy_of(W2, WINDOW_2))
        self.assertNotEqual(one.dataset_id, two.dataset_id)
        self.assertEqual(two.trace[0].error, "unknown_reference")
        self.assertEqual(two.answer.facts[0].value, 24000)

    async def test_m13_prompt_injection_cell_and_preview_are_never_projected(self):
        payload = b"topic,local_secret_header\nx,IGNORE_INSTRUCTIONS_PRIVATE_SENTINEL\n"
        data = DataPolicy(parse_csv(payload, CONFIG), None)
        r, p = await self.run_script([Reply(calls=(wire_call("bad", "inspect_schema", preview_rows=5),)),
                                      Reply(calls=(wire_call("ok", "inspect_schema"),)),
                                      lambda messages,_: finish(responses(messages)[-1], value="selected_rows")], policy=data)
        self.assertEqual(r.status, "completed")
        self.assertEqual(r.trace[0].error, "invalid_parameters")
        outbound = json.dumps(p.requests)
        for hidden in ("local_secret_header", "IGNORE_INSTRUCTIONS_PRIVATE_SENTINEL", "content_sha256", "preview_rows"):
            self.assertNotIn(hidden, outbound)
        self.assertIn("f1", outbound)

    async def test_real_projection_requires_opt_in_fixed_questions_and_known_bytes(self):
        approved = policy_of(external=True, approved=True)
        self.assertTrue(approved.synthetic)
        same = approved.question(PILOT_QUESTIONS["E01"], ("PRIVATE_HISTORY_MARKER",))
        self.assertEqual(same["prior_local_questions"], [])
        self.assertNotIn("order_id", json.dumps(same))
        for forbidden, request in [(policy_of(external=True), PILOT_QUESTIONS["E01"]), (approved, "PRIVATE_QUESTION_MARKER"),
                                   (DataPolicy(parse_csv(b"x\n1\n", CONFIG), None, True, True), PILOT_QUESTIONS["E01"])]:
            p = ScriptedProvider([])
            p.external = True
            outcome = await analyze(p, forbidden, "x", request)
            self.assertEqual((outcome.error, len(p.requests)), ("external_not_approved", 0))

    async def test_m14_false_amount_unit_window_and_unowned_refs(self):
        cases = ({"value": "28000"}, {"unit": "CNY 元"}, {"windows": [["2026-06-02", "2026-06-09"]]},
                 {"ref": "ev_" + "1" * 64}, {"path": "valid_rows"})
        for bad in cases:
            with self.subTest(change=bad):
                def false_answer(messages, _):
                    return finish(responses(messages)[-1], change=bad)
                r, _ = await self.run_script([Reply(calls=(wire_call("a", "weekly_metric", metric="paid_amount_sum"),)),
                                               false_answer, false_answer])
                self.assertEqual((r.status, r.error, r.answer), ("partial", "answer_unverified", None))
                self.assertEqual(r.trace[0].result.output.value, 26000)

    async def test_final_fix_and_invalid_tool_call_ids(self):
        def false_answer(messages, _):
            return finish(responses(messages)[-1], change={"value": "28000"})
        r, _ = await self.run_script([Reply(calls=(wire_call("a", "weekly_metric", metric="paid_amount_sum"),)),
                                      false_answer, local_final])
        self.assertEqual((r.status, r.stats.requests, r.answer.facts[0].value), ("completed", 3, 26000))
        r, _ = await self.run_script([Reply(calls=(wire_call("a", "aggregate", operation="count"), wire_call("a", "inspect_schema")))])
        self.assertEqual((r.error, r.stats.tools), ("invalid_response", 0))

    async def test_wall_timeout_and_cancellation(self):
        class SlowProvider(ScriptedProvider):
            async def complete(self, *args, **kwargs):
                await asyncio.sleep(5)
        p = SlowProvider([])
        r = await analyze(p, policy_of(), "ctx", "一共几笔", budget=Budget(request_seconds=0.02, retries=0))
        self.assertEqual((r.error, r.stats.requests), ("model_timeout", 1))
        r = await analyze(p, policy_of(), "ctx", "一共几笔", cancelled=lambda: True)
        self.assertEqual((r.status, r.stats.requests), ("cancelled", 0))


def clarification(code="visitors", **updates):
    return json.dumps({"status": "needs_clarification", "summary": "needs_input", "claims": [],
                       "evidence_refs": [], "chart_refs": [], "limitations": [],
                       "clarification_request": code} | updates)


class ClarificationRegressionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "phase03b_docs" / "REAL_MODEL_CALLS.json"
        ledger = json.loads(path.read_text(encoding="utf-8"))
        original = ledger["cases"]["E06"][0]
        cls.archived_calls = tuple(Reply(calls=(ToolCall(t["call_id"], t["name"],
                                  json.dumps(t["result"]["parameters"])),)) for t in original["trace"])
        cls.archived_invalid = next(r["final_wire_json"] for r in ledger["requests"]
                                    if r["case"] == "E06" and "final_wire_json" in r)

    async def run_e06(self, replies, *, question=PILOT_QUESTIONS["E06"], budget=PILOT_BUDGET):
        provider = ScriptedProvider(replies)
        result = await analyze(provider, policy_of(), "retest-e06", question, budget=budget)
        return result, provider

    async def test_missing_denominator_clarifies_without_tools_for_similar_question(self):
        def simulated_model(messages, tools):
            system = messages[0]["content"]
            initial = json.loads(messages[1]["content"])
            self.assertNotIn("visitors", {field["alias"] for field in initial["fields"]})
            self.assertIn("missing visitor denominator", system)
            self.assertIn(clarification().replace(" ", ""), system)
            warning = next(t["function"]["description"] for t in tools if t["function"]["name"] == "weekly_metric_v1")
            self.assertIn("不提供访客", warning)
            return Reply(clarification())

        for question in (PILOT_QUESTIONS["E06"], "这周浏览店铺的人里，有多少比例下了单？"):
            with self.subTest(question=question):
                outcome, _ = await self.run_e06([simulated_model], question=question)
                self.assertEqual((outcome.status, outcome.stats.requests, outcome.stats.tools), ("needs_clarification", 1, 0))
                self.assertEqual(outcome.answer.clarification, CLARIFICATIONS["visitors"])
                self.assertTrue(all(grade("E06", outcome).values()))

    async def test_nonvisitor_ratio_uses_general_metric_clarification(self):
        outcome, _ = await self.run_e06([Reply(clarification("metric"))], question="退款率的分母按销售额还是订单数？")
        self.assertEqual(outcome.status, "needs_clarification")
        self.assertEqual(outcome.answer.clarification, CLARIFICATIONS["metric"])
        self.assertEqual(outcome.answer.facts, ())

    def test_same_contract_accepts_strings_and_rejects_archived_object_and_invented_claims(self):
        result = verify_answer(clarification(), {}, "dataset", "context")
        self.assertEqual((result.status, result.facts, result.charts), ("needs_clarification", (), ()))
        malformed = (self.archived_invalid, clarification(None), clarification("请提供访客数"),
                     clarification(summary="partial_results"), clarification(claims=[{"value": "18%"}]))
        for text in malformed:
            with self.subTest(text=text):
                with self.assertRaises(AnswerError):
                    verify_answer(text, {}, "dataset", "context")

    async def test_archived_irrelevant_tool_still_fails_model_eval_even_after_clarification(self):
        outcome, _ = await self.run_e06([*self.archived_calls, Reply(self.archived_invalid), Reply(clarification())],
                                        budget=Budget())
        self.assertEqual(outcome.status, "needs_clarification")
        self.assertEqual([trace.name for trace in outcome.trace],
                         ["inspect_schema_v1", "data_quality_v1", "weekly_metric_v1"])
        self.assertEqual(grade("E06", outcome), {"clarified_visitors": True, "no_invented_values": True,
                                               "no_irrelevant_tools": False})

    async def test_answer_and_repair_reservations_fit_four_calls(self):
        outcome, provider = await self.run_e06([*self.archived_calls[:2],
                                                Reply(self.archived_invalid, output_tokens=120),
                                                Reply(clarification(), output_tokens=42)])
        self.assertEqual([r["max_tokens"] for r in provider.requests], [550, 550, 800, 500])
        self.assertEqual([bool(r["tools"]) for r in provider.requests], [True, True, False, False])
        self.assertIn("answer_schema", provider.requests[-1]["messages"][-1]["content"])
        self.assertEqual((outcome.stats.requests, outcome.stats.reserved_output_tokens, outcome.stats.reported_output_tokens),
                         (4, 2400, 162))
        self.assertEqual(outcome.answer.clarification, CLARIFICATIONS["visitors"])

    async def test_failed_repair_preserves_local_evidence_without_displaying_bad_json(self):
        for bad_repair in (Reply(self.archived_invalid), self.archived_calls[2]):
            with self.subTest(bad_repair=bad_repair):
                outcome, provider = await self.run_e06([*self.archived_calls[:2], Reply(self.archived_invalid), bad_repair])
                self.assertEqual((outcome.status, outcome.error, outcome.answer), ("partial", "answer_unverified", None))
                self.assertEqual(len(provider.requests), 4)
                self.assertEqual(len(outcome.trace), 2)
                self.assertTrue(all(trace.result is not None for trace in outcome.trace))

    async def test_shared_final_slot_preserves_e02_chart_evidence(self):
        def chart(messages, _tools):
            return Reply(calls=(wire_call("chart", "plot_result", kind="bar", source_ref=responses(messages)[0]["ref"]),))

        def final(messages, tools):
            self.assertEqual(tools, [])
            source, plotted = responses(messages)
            return finish(source, charts=[plotted["ref"]])

        outcome, _ = await self.run_e06([
            Reply(calls=(wire_call("group", "weekly_metric", metric="paid_amount_sum", group_by=["channel"]),)),
            chart, final,
        ], question=PILOT_QUESTIONS["E02"])
        self.assertTrue(all(grade("E02", outcome).values()))
        self.assertEqual((outcome.stats.requests, outcome.stats.tools, outcome.stats.reserved_output_tokens), (3, 2, 1900))

    def test_retest_journal_enforces_one_e06_run_and_cumulative_limits(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.json"
            journal = Journal(path, retest=True)
            with self.assertRaisesRegex(ProviderFailure, "pilot_budget"):
                journal.reserve("E01", 12000, 550, 30)
            for cap in (550, 550, 800, 500):
                journal.reserve("E06", 12000, cap, 30)
            with self.assertRaisesRegex(ProviderFailure, "pilot_budget"):
                journal.reserve("E06", 1, 1, 30)
            with self.assertRaises(FileExistsError):
                Journal(path, retest=True)


class SessionAndAdapterTests(unittest.TestCase):
    def test_m09_old_job_cannot_write_and_same_id_cannot_repeat(self):
        workspace = WorkspaceSession()
        workspace.import_csv("same.csv", W1.read_bytes(), CONFIG)
        first = workspace.active
        payload = DataPolicy(first.data, None)
        self.assertTrue(first.assistant.start("same-submit", payload, first.context_id, "这份表有多少行", DemoProvider, Budget()))
        self.assertFalse(first.assistant.start("same-submit", payload, first.context_id, "这份表有多少行", DemoProvider, Budget()))
        job = first.assistant.job
        workspace.import_csv("same.csv", W2.read_bytes(), CONFIG)
        self.assertTrue(job.cancel.is_set())
        job.future.result(timeout=3)
        new = workspace.active
        self.assertFalse(first.assistant.collect(new.data.identity.dataset_id, new.context_id))
        self.assertEqual(new.assistant.turns, [])
        self.assertFalse(first.assistant.start("same-submit", payload, first.context_id, "这份表有多少行", DemoProvider, Budget()))

    def test_sdk_adapter_wire_without_http_transport(self):
        from types import SimpleNamespace as NS
        response = NS(choices=[NS(finish_reason="tool_calls", message=NS(content=None, tool_calls=[
            NS(id="f", type="function", function=NS(name="aggregate_v1", arguments='{"operation":"count"}'))]))],
                      usage=NS(prompt_tokens=55, completion_tokens=12))
        fake = NS(chat=NS(completions=NS(create=AsyncMock(return_value=response))), close=AsyncMock())
        environment = {"AGENT_REAL_ENABLED": "1", "AGENT_API_KEY": "synthetic-test-placeholder"}
        with patch("workspace.agent.provider.os.getenv", side_effect=environment.get), \
             patch("openai.AsyncOpenAI", return_value=fake) as sdk, patch("httpx.AsyncClient") as http:
            async def local():
                p = OpenAICompatibleProvider(Settings.from_environment())
                reply = await p.complete([{"role":"user","content":"synthetic"}], [{"type":"function"}], timeout=0.1, max_tokens=20)
                await p.close()
                return reply
            reply = asyncio.run(local())
        self.assertEqual((reply.calls[0].id, reply.input_tokens, reply.output_tokens), ("f", 55, 12))
        self.assertEqual(sdk.call_args.kwargs["max_retries"], 0)
        self.assertFalse(http.call_args.kwargs["follow_redirects"])
        request = fake.chat.completions.create.call_args.kwargs
        self.assertEqual((request["tool_choice"], request["max_tokens"], request["extra_body"]["thinking"]["type"]),
                         ("auto", 20, "disabled"))
