"""Independent checks for workflow extraction, SQLite, and zero-model replay."""

import asyncio
import copy
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import date
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.reference_weekly import reference_totals
from tests.test_agent import finish, policy_of, responses, wire_call
from tests.test_workspace import CONFIG, MAPPING, W1, W2, WINDOW_1, WINDOW_2
from workspace.agent.demo import DemoProvider
from workspace.agent.provider import Reply, ScriptedProvider
from workspace.agent.runner import analyze
from workspace.csv_data import parse_csv
from workspace.storage import WorkspaceStore
from workspace.weekly_contract import BUSINESS_TIMEZONE
from workspace.workflow import BusinessContract, Definition, Step, UNIT, WorkflowError, capture, revise
from workspace.workflow_report import chart_figure, compare, comparison_figure, markdown_report, outputs
from workspace.workflow_runtime import RunInput, preflight, replay, save_capture
from workspace.workflow_storage import WorkflowStore

CONTEXT = "source-confirmed"
QUESTION = "本周按渠道统计已支付金额并画柱状图"


def approved(window=WINDOW_1, mapping=None, **changes):
    setup = dict(mapping=MAPPING if mapping is None else mapping, confirmed=True, start=window[0], end=window[1],
                 unit=UNIT, grain="one_order_per_row", timezone=BUSINESS_TIMEZONE)
    return RunInput(**(setup | changes))


def prepare(store, group="channel"):
    policy = policy_of()
    prompt = QUESTION if group == "channel" else "本周按地区统计已支付金额并画柱状图"
    result = asyncio.run(analyze(DemoProvider(), policy, CONTEXT, prompt))
    draft = capture(result, policy.dataset, CONTEXT, policy.weekly)
    workflow = save_capture(store, draft, policy.dataset, "运营周报", "测试合成数据", confirmed=True)
    version = store.version(workflow, 1)
    return version, store.run(version.source_run_id), policy, draft


def load(payload):
    return parse_csv(payload, CONFIG)


class Workflows(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "workspace.sqlite3"
        self.store = WorkflowStore(WorkspaceStore(self.path))
        self.version, self.original, self.policy, self.draft = prepare(self.store)
        self.w2 = load(W2.read_bytes())

    def run_w2(self, inputs=None, request="w2"):
        return replay(self.store, self.version, self.w2, inputs or approved(WINDOW_2), request)

    def test_m10_only_verified_closure_is_saved_and_original_evidence_retained(self):
        def report(messages, _tools):
            return finish(responses(messages)[-2])
        provider = ScriptedProvider([
            Reply(calls=(wire_call("bad", "aggregate", operation="sum", field="invalid", numeric_type="integer"),)),
            Reply(calls=(wire_call("unused", "inspect_schema"),)),
            Reply(calls=(wire_call("kept", "weekly_metric", metric="paid_amount_sum"),)),
            Reply(calls=(wire_call("again", "weekly_metric", metric="paid_amount_sum"),)),
            report,
        ])
        outcome = asyncio.run(analyze(provider, self.policy, CONTEXT, "合计金额"))
        draft = capture(outcome, self.policy.dataset, CONTEXT, self.policy.weekly)
        body = draft.definition.serialize()
        self.assertEqual([step.tool for step in draft.definition.steps], ["weekly_metric"])
        self.assertNotIn(outcome.dataset_id, body)
        self.assertNotIn(outcome.context_id, body)
        self.assertNotIn(outcome.answer.evidence[0].evidence_id, body)
        self.assertNotIn("26000", body)
        self.assertEqual(Definition.read(body), draft.definition)
        key = save_capture(self.store, draft, self.policy.dataset, "精简", "", confirmed=True)
        retained = self.store.run(self.store.version(key, 1).source_run_id)
        self.assertEqual(outputs(retained)["step_1"]["evidence_id"], outcome.answer.evidence[0].evidence_id)
        self.assertEqual(len(retained.payload["steps"]), 1)

    def test_unverified_or_cross_context_or_changed_contract_cannot_save(self):
        source = self.draft.source
        cases = [(replace(source, status="partial"), CONTEXT, self.policy.weekly),
                 (replace(source, answer=None), CONTEXT, self.policy.weekly),
                 (source, "other", self.policy.weekly),
                 (source, CONTEXT, replace(self.policy.weekly, end=date(2026, 6, 9)))]
        for outcome, context, contract in cases:
            with self.assertRaises(WorkflowError):
                capture(outcome, self.policy.dataset, context, contract)
        with self.assertRaisesRegex(WorkflowError, "确认"):
            save_capture(self.store, self.draft, self.policy.dataset, "未批准", "", confirmed=False)
        self.assertEqual(len(self.store.workflows()), 1)

    def test_m11_repeat_digest_and_retry_request_are_idempotent_without_models(self):
        with patch("workspace.agent.demo.DemoProvider.complete", side_effect=AssertionError("Mock called")) as mock, \
             patch("openai.AsyncOpenAI", side_effect=AssertionError("SDK constructed")) as sdk:
            first = self.run_w2(request="repeat")
            again = self.run_w2(request="repeat")
            fresh = self.run_w2(request="fresh")
        self.assertEqual(first, again)
        self.assertEqual((first.entry.status, first.payload["model_requests"]), ("completed", 0))
        self.assertEqual(first.payload["output_digest"], fresh.payload["output_digest"])
        self.assertNotEqual(first.entry.run_id, fresh.entry.run_id)
        self.assertNotEqual(outputs(first)["step_1"]["evidence_id"], outputs(fresh)["step_1"]["evidence_id"])
        self.assertEqual((mock.call_count, sdk.call_count), (0, 0))
        with self.assertRaisesRegex(WorkflowError, "绑定"):
            replay(self.store, self.version, self.policy.dataset, approved(), "repeat")

    def test_m12_missing_column_then_confirmed_alias_and_independent_comparison(self):
        missing = load(W2.read_bytes().replace(b",amount,", b",unmapped,"))
        invalid = replay(self.store, self.version, missing, approved(WINDOW_2), "missing")
        self.assertEqual((invalid.entry.status, invalid.payload["steps"]), ("failed", []))
        self.assertIn("missing_column", {issue["code"] for issue in invalid.payload["quality"]["issues"]})
        renamed = load(W2.read_bytes().replace(b",amount,", b",paid_cents,"))
        mapping = MAPPING | {"amount": "paid_cents"}
        inputs = approved(WINDOW_2, mapping)
        self.assertFalse(preflight(self.version.definition, renamed, inputs).issues)
        unconfirmed = preflight(self.version.definition, renamed, replace(inputs, confirmed=False))
        self.assertIn("mapping_unconfirmed", {issue.code for issue in unconfirmed.issues})
        result = replay(self.store, self.version, renamed, inputs, "alias")
        expected = reference_totals(W2, *WINDOW_2)["total_cents"]
        self.assertEqual(outputs(result)["step_1"]["output"]["value"], expected)
        self.assertEqual(outputs(result)["step_1"]["output"]["metric"]["field"], "paid_cents")
        self.assertEqual(compare(self.original, result, "step_1").total.difference, -2000)

    def test_w2_replay_matches_reference_and_chart_uses_current_evidence(self):
        reference = reference_totals(W2, *WINDOW_2)
        result = self.run_w2()
        got = outputs(result)
        aggregate, chart = got["step_1"], got["step_2"]
        self.assertEqual(aggregate["output"]["value"], reference["total_cents"])
        self.assertEqual({row[0]: row[1] for row in aggregate["output"]["table"]["rows"]}, reference["by_channel"])
        self.assertEqual((aggregate["output"]["counts"]["valid_rows"], aggregate["output"]["counts"]["missing_rows"]),
                         (reference["valid_amounts"], reference["missing_amounts"]))
        self.assertEqual(chart["parent_evidence"], aggregate["evidence_id"])
        self.assertEqual(chart["output"]["chart"]["source_evidence"], aggregate["evidence_id"])
        self.assertEqual(tuple(chart_figure(chart, result).data[0].y), (17000, 7000))
        old = outputs(self.original)["step_1"]
        self.assertNotEqual((old["dataset_id"], old["context_id"], old["evidence_id"]),
                            (aggregate["dataset_id"], aggregate["context_id"], aggregate["evidence_id"]))

    def test_versions_metadata_copy_deletion_and_reopen(self):
        workflow = self.version.workflow_id
        updated = revise(self.version.definition, {"step_2": {"kind": "dot"}})
        self.assertEqual(self.store.add_version(self.version, updated), 2)
        self.store.update_metadata(workflow, "更新名称", "说明")
        copy_id = self.store.copy(workflow, 2, "副本")
        restored = WorkflowStore(WorkspaceStore(self.path))
        self.assertEqual(restored.versions(workflow), [2, 1])
        self.assertEqual(restored.version(workflow, 1).definition.steps[1].params["kind"], "bar")
        self.assertEqual(restored.version(workflow, 2).definition.steps[1].params["kind"], "dot")
        self.assertEqual(restored.run(self.original.entry.run_id).entry.version, 1)
        self.assertEqual(restored.runs(copy_id), [])
        self.assertEqual(restored.version(copy_id, 1).definition, updated)
        with self.assertRaises(WorkflowError):
            restored.add_version(self.version, updated)
        restored.workspace.retain(self.policy.dataset, "w1.csv", W1.read_bytes())
        restored.delete(workflow)
        self.assertFalse(restored.runs(workflow))
        with self.assertRaises(WorkflowError):
            restored.run(self.original.entry.run_id)
        self.assertEqual(restored.workspace.load(self.policy.dataset.identity.dataset_id).payload, W1.read_bytes())
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_amount_units_types_timezone_grain_status_and_duplicate_id_block_replay(self):
        cases = [
            (self.w2, approved(WINDOW_2, unit="CNY 元"), "incompatible_unit"),
            (self.w2, approved(WINDOW_2, timezone="UTC"), "incompatible_timezone"),
            (self.w2, approved(WINDOW_2, grain="one_row_many_orders"), "incompatible_grain"),
            (load(W2.read_bytes().replace(b",13000,", b",130.00,")), approved(WINDOW_2), "invalid_amount"),
            (load(W2.read_bytes().replace(b",paid,", b",unpaid,")), approved(WINDOW_2), "unknown_status"),
            (load(W2.read_bytes().replace(b"q2,", b"q1,")), approved(WINDOW_2), "duplicate_order_id"),
            (load(W2.read_bytes().replace(b"2026-06-12", b"2026-13-12")), approved(WINDOW_2), "invalid_date"),
        ]
        for index, (data, inputs, code) in enumerate(cases):
            with self.subTest(code=code):
                result = replay(self.store, self.version, data, inputs, f"bad-{index}")
                self.assertEqual((result.entry.status, result.payload["steps"]), ("failed", []))
                self.assertIn(code, {issue["code"] for issue in result.payload["quality"]["issues"]})

    def test_tool_versions_contract_versions_cycles_and_legacy_evidence_are_rejected(self):
        definition = self.version.definition
        first, second = definition.steps
        mutants = [
            (replace(definition, steps=(replace(first, tool_version=999), second)), "tool_version"),
            (replace(definition, contract=BusinessContract(version=2)), "contract_version"),
            (replace(definition, steps=(replace(first, metric_version=2), second)), "metric_version"),
            (replace(definition, steps=(replace(first, source=second.step_id), second)), "invalid_dependency"),
            (replace(definition, steps=(first, replace(second, source=second.step_id))), "invalid_dependency"),
            (replace(definition, steps=(first, replace(second, params=second.params | {
                "source_ref": outputs(self.original)["step_1"]["evidence_id"]}))), "invalid_parameters"),
            (replace(definition, steps=(first, replace(second, params={"kind": "line"}))), "invalid_dependency"),
        ]
        for item, code in mutants:
            with self.subTest(code=code):
                with self.assertRaises(WorkflowError) as ctx:
                    Definition.read(item.serialize())
                self.assertEqual(ctx.exception.code, code)

    def test_midstep_chart_precision_failure_preserves_trace_without_success(self):
        huge = load(W2.read_bytes().replace(b",13000,", b",9007199254740992,"))
        result = replay(self.store, self.version, huge, approved(WINDOW_2), "huge")
        self.assertEqual((result.entry.status, result.payload["failed_step"]), ("failed", "step_2"))
        self.assertEqual([s["evidence"]["status"] for s in result.payload["steps"]], ["ok", "error"])
        self.assertEqual(result.payload["error"]["code"], "chart_precision")
        self.assertFalse(outputs(result))
        with self.assertRaises(WorkflowError):
            markdown_report(self.store.workflows()[0], self.version, result)

    def test_group_comparison_evidence_and_report(self):
        result = self.run_w2()
        diff = compare(self.original, result, "step_1")
        w1, w2 = [reference_totals(path, *dates) for path, dates in ((W1, WINDOW_1), (W2, WINDOW_2))]
        self.assertEqual(diff.total.relative, Fraction(w2["total_cents"] - w1["total_cents"], w1["total_cents"]))
        pairs = {change.group[0]: change for change in diff.groups}
        self.assertEqual(pairs["web"].relative, Fraction(-3, 20))
        self.assertEqual(pairs["store"].relative, Fraction(1, 6))
        self.assertEqual(comparison_figure(diff).layout.meta["baseline_evidence"], diff.baseline_evidence)
        info = self.store.workflows()[0]
        report = markdown_report(info, self.version, result, diff)
        for content in ("26000", "24000", "-7.69%", "-15.00%", "16.67%", diff.baseline_evidence,
                        diff.current_evidence, self.original.entry.run_id, "本次模型请求 0"):
            self.assertIn(content, report)
        for hidden in ("q1,", str(self.path), "源行预览"):
            self.assertNotIn(hidden, report)
        self.assertNotIn(r"D:\users\private.csv", markdown_report(
            replace(info, name=r"D:\users\private.csv"), self.version, result))
        with self.assertRaises(WorkflowError):
            compare(result, self.original, "step_1")
        with self.assertRaises(WorkflowError):
            compare(result, result, "step_1")
        body = copy.deepcopy(result.payload)
        body["steps"][0]["evidence"]["output"]["metric"]["unit"] = "CNY 元"
        with self.assertRaises(WorkflowError):
            compare(self.original, replace(result, payload=body), "step_1")

    def test_null_zero_new_disappeared_and_limited_groups_remain_distinct(self):
        alt = load(W2.read_bytes().replace(b",store,South,", b",partner,South,"))
        result = replay(self.store, self.version, alt, approved(WINDOW_2), "alt")
        grouped = {x.group[0]: x for x in compare(self.original, result, "step_1").groups}
        self.assertEqual((grouped["partner"].status, grouped["store"].status), ("新增", "消失"))
        self.assertIsNone(grouped["store"].difference)
        negative = load(b"order_id,order_date,channel,region,status,amount\nz,2026-06-01,web,North,paid,0\n")
        previous = replay(self.store, self.version, negative, approved(), "zero")
        self.assertEqual(compare(previous, result, "step_1").total.baseline.value, 0)
        self.assertEqual(compare(previous, result, "step_1").total.percent_reason, "基期为零")
        null = load(b"order_id,order_date,channel,region,status,amount\nz,2026-06-01,web,North,paid,\n")
        previous = replay(self.store, self.version, null, approved(), "null")
        self.assertEqual(compare(previous, result, "step_1").total.baseline.state, "null")
        self.assertIsNone(compare(previous, result, "step_1").total.difference)
        top = revise(self.version.definition, {"step_1": {"top_k": 1}})
        num = self.store.add_version(self.version, top)
        limited = self.store.version(self.version.workflow_id, num)
        prior = replay(self.store, limited, self.policy.dataset, approved(), "top1")
        current = replay(self.store, limited, self.w2, approved(WINDOW_2), "top2")
        diff = compare(prior, current, "step_1")
        self.assertTrue(diff.limited)
        self.assertEqual(diff.total.difference, -2000)

    def test_generic_dag_with_three_tool_rounds_and_typed_mapping(self):
        def aggregate(messages, _tools):
            return Reply(calls=(wire_call("g", "aggregate", source_ref=responses(messages)[-1]["ref"], operation="sum",
                                          field="amount", numeric_type="integer", group_by=["channel"]),))
        def chart(messages, _tools):
            return Reply(calls=(wire_call("c", "plot_result", source_ref=responses(messages)[-1]["ref"], kind="bar"),))
        def complete(messages, _tools):
            return finish(responses(messages)[-2], charts=[responses(messages)[-1]["ref"]])

        provider = ScriptedProvider([
            Reply(calls=(wire_call("f", "filter_rows",
                                   date_window={"field":"order_date","start":"2026-06-01","end":"2026-06-08"},
                                   conditions=[{"field":"status","op":"eq","value":"paid"}]),)), aggregate, chart, complete])
        outcome = asyncio.run(analyze(provider, self.policy, CONTEXT, "按渠道统计已支付金额"))
        self.assertEqual((outcome.status, outcome.stats.requests, outcome.stats.tools), ("completed", 4, 3))
        draft = capture(outcome, self.policy.dataset, CONTEXT, self.policy.weekly)
        self.assertIsNone(draft.definition.contract)
        self.assertEqual([step.source for step in draft.definition.steps], [None, "step_1", "step_2"])
        key = save_capture(self.store, draft, self.policy.dataset, "通用流程", "", confirmed=True)
        version = self.store.version(key, 1)
        inputs = RunInput(draft.mapping, True, *WINDOW_2)
        result = replay(self.store, version, self.w2, inputs, "generic")
        self.assertEqual(outputs(result)["step_2"]["output"]["value"], reference_totals(W2, *WINDOW_2)["total_cents"])
        wrong = load(W2.read_bytes().replace(b",13000,", b",foo,"))
        self.assertIn("type_mismatch", {i.code for i in preflight(version.definition, wrong, inputs).issues})

    def test_empty_window_is_explicit_and_not_comparable(self):
        later = (date(2026, 7, 1), date(2026, 7, 8))
        run = self.run_w2(approved(later), "empty")
        self.assertEqual(run.entry.status, "empty")
        self.assertIsNone(outputs(run)["step_1"]["output"]["value"])
        with self.assertRaises(WorkflowError):
            compare(self.original, run, "step_1")

    def test_sqlite_v1_migrates_and_recovery_marks_old_running_attempt(self):
        path = self.path.with_name("older.sqlite")
        with closing(sqlite3.connect(path)) as sql, sql:
            sql.executescript("""CREATE TABLE retained_datasets (dataset_id TEXT PRIMARY KEY, content_sha256 TEXT,
                              parser_json TEXT, filename TEXT, size_bytes INTEGER, payload BLOB,
                              retained_at TEXT DEFAULT CURRENT_TIMESTAMP); PRAGMA user_version=1;""")
        old = WorkspaceStore(path)
        old.retain(self.policy.dataset, "preserved.csv", W1.read_bytes())
        with closing(sqlite3.connect(path)) as sql:
            self.assertEqual(sql.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(old.load(self.original.entry.dataset_id).payload, W1.read_bytes())
        run_id, fresh = self.store.reserve(self.version, self.w2.identity.dataset_id, "interrupted", "digest",
                                           {"input": {}, "steps": [], "model_requests": 0})
        self.assertTrue(fresh)
        with closing(sqlite3.connect(self.path)) as sql, sql:
            sql.execute("UPDATE workflow_runs SET created_at='2026-01-01T00:00:00Z' WHERE run_id=?", (run_id,))
        self.store.runs(self.version.workflow_id)
        self.assertEqual(self.store.run(run_id).payload["error"]["code"], "interrupted")
