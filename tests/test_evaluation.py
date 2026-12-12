"""Evaluation contract, scoped wire, scoring, budget and archival regressions."""

import asyncio
from dataclasses import replace
from decimal import Decimal
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from workspace.agent.provider import ProviderFailure, ScriptedProvider
from workspace.agent.runner import SYSTEM, analyze
from workspace.evaluation.catalog import CASES, PRIVATE, fixture, fixture_sha, oracle
from workspace.evaluation.judging import classify, judge
from workspace.evaluation.live import Ledger, MAX_INPUT, MAX_OUTPUT, USD_CAP, peak
from workspace.evaluation.offline import answer, evaluate, policy, returned, weekly
from workspace.evaluation.records import aggregate, manifest, render_csv, render_markdown, report_of, save
from workspace.evaluation.scope import EvaluationPolicy, WireCheck


def approved(task_id):
    case=CASES[task_id]
    spec=policy(case.fixtures[0])
    return EvaluationPolicy(spec.dataset,spec.weekly,external=True,approved=True,task_id=task_id)


class EvaluationContractTests(unittest.TestCase):
    def test_all_cases_and_fixture_fingerprints_are_frozen(self):
        self.assertEqual(list(CASES),[f"{group}{index:02}" for group,n in (("T",16),("M",14),("E",10))
                                      for index in range(1,n+1)])
        meta=manifest()
        self.assertEqual(meta["fingerprint"],manifest()["fingerprint"])
        self.assertEqual(meta["fixtures"]["W2-隐私"],fixture_sha("W2-隐私"))
        self.assertIn(PRIVATE.encode(),fixture("W2-隐私"))
        self.assertNotEqual(meta["fixtures"]["W2"],meta["fixtures"]["W2-隐私"])
        self.assertEqual((oracle("W1")["total"],oracle("W2-别名")["total"]),(26000,24000))

    def test_offline_tasks_do_not_construct_real_sdk(self):
        with patch("openai.AsyncOpenAI",side_effect=AssertionError("SDK")) as sdk:
            for task in ("T15","M13"):
                row=evaluate(CASES[task])
                self.assertTrue(all(row["checks"].values()),row)
                self.assertEqual(row["model_requests"],0)
        self.assertFalse(sdk.called)

    def test_wire_hook_rejects_wrong_destination_question_history_and_privacy(self):
        scope=approved("E10")
        allowed={(tool,1) for tool in CASES["E10"].tools}
        guard=WireCheck(scope,allowed,"fixture-key-1234567")
        ok={"model":"deepseek-flash","thinking":{"type":"disabled"},"stream":False,"max_tokens":550,
            "response_format":{"type":"json_object"},
            "messages":[{"role":"system","content":SYSTEM},{"role":"user","content":json.dumps(guard.context)}]}
        def packet(body=ok,url="https://api.deepseek.com/chat/completions"):
            return SimpleNamespace(method="POST",url=url,content=json.dumps(body).encode())
        asyncio.run(guard(packet()))
        self.assertEqual(len(guard.checked),1)
        self.assertNotIn("private_note",guard.checked[0]["approved_fields"])
        with self.assertRaisesRegex(ProviderFailure,"outbound_safety_block"):
            asyncio.run(guard(packet(url="https://example.com/chat/completions")))
        for text in (PRIVATE,"fixture-key-1234567","SYNTH_HISTORY_KEEP_LOCAL","任意用户输入"):
            spoof=ok|{"messages":[ok["messages"][0],{"role":"user","content":text}]}
            with self.assertRaisesRegex(ProviderFailure,"outbound_safety_block"):
                asyncio.run(guard(packet(spoof)))
        self.assertEqual(len(guard.checked),1)

    def test_eval_allowlist_does_not_open_normal_product(self):
        scope=approved("E10")
        self.assertTrue(scope.synthetic)
        bad=replace(scope,task_id="E01")
        self.assertFalse(bad.synthetic)
        with self.assertRaises(ValueError):
            bad.question(CASES["E10"].question,())
        from workspace.agent.policy import DataPolicy
        self.assertFalse(DataPolicy(scope.dataset,scope.contract,True,True).synthetic)
        with self.assertRaises(ValueError):
            scope.question("任意数据",())

    def test_paid_ledger_is_exclusive_and_enforces_request_and_token_caps(self):
        self.assertEqual(peak(MAX_INPUT,MAX_OUTPUT),Decimal("0.2736"))
        self.assertLess(peak(MAX_INPUT,MAX_OUTPUT),USD_CAP)
        with TemporaryDirectory() as folder:
            path=Path(folder)/"ledger.json"
            ledger=Ledger(path,[CASES["E01"]],{"fingerprint":"test"})
            for i in range(6):
                row=ledger.reserve("E01",12000,800,30)
                self.assertEqual(row["request"],i+1)
            with self.assertRaisesRegex(ProviderFailure,"fee_budget"):
                ledger.reserve("E01",1,1,30)
            self.assertEqual(json.loads(path.read_text())["halt"],"fee_budget")
            with self.assertRaises(FileExistsError):
                Ledger(path,[CASES["E01"]],{})
        with TemporaryDirectory() as folder:
            ledger=Ledger(Path(folder)/"j.json",[CASES["E01"]],{})
            with self.assertRaisesRegex(ProviderFailure,"fee_budget"):
                ledger.reserve("E01",17001,1,30)
            self.assertFalse(ledger.rows)

    def test_failed_claim_block_is_not_evaluation_pass(self):
        case=CASES["E01"]
        scope=approved(case.task_id)
        bad=lambda m,_:answer(returned(m)[-1],bad={"value":"999999"})
        scripted=ScriptedProvider([weekly(),bad,bad])
        scripted.external=True
        result=asyncio.run(analyze(scripted,scope,"bench-test",case.question))
        wire=[{"status":"ok","wire":True,"received_model":"deepseek-flash"}]
        checks=judge(case,result,wire)
        self.assertEqual(classify(result,checks,wire),("failed","unsupported_claim_blocked"))
        self.assertIsNone(result.answer)

    def test_reports_preserve_blocked_and_unknown_telemetry(self):
        meta=manifest()
        rows=[{"task_id":"T01","group":"T","status":"passed","classification":"deterministic","model_requests":0,
               "checks":{"match":True},"latency_ms":1},
              {"task_id":"E01","group":"E","status":"blocked","classification":"security","model_requests":1,
               "checks":{"wire":False},"latency_ms":9}]
        requests=[{"task_id":"E01","wire":{"verified":True},"latency_ms":8,"status":"error"}]
        data=report_of("run","now",meta,rows,requests)
        summary=aggregate(rows,requests)["E"]
        self.assertEqual((summary["blocked"],summary["usage_unknown_requests"],summary["pass_rate"]["denominator"]),(1,1,1))
        self.assertIn("E01",render_markdown(data))
        self.assertEqual(len(list(csv.DictReader(render_csv(data).splitlines()))),2)
        with TemporaryDirectory() as folder:
            save(data,Path(folder))
            self.assertEqual(json.loads((Path(folder)/"BENCHMARK_RESULTS.json").read_text())["manifest"],meta)
            self.assertTrue((Path(folder)/"BENCHMARK_RESULTS.md").is_file())
