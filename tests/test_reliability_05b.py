"""Replay immutable Phase 05 failures and probe the shared Agent protocol offline."""

from __future__ import annotations

import asyncio
import csv
from dataclasses import replace
from datetime import date
from fractions import Fraction
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.evaluate_agent import _same_standard
from workspace.agent.answer import facts_for
from workspace.agent.policy import DataPolicy, restricted_definitions
from workspace.agent.provider import Reply, ScriptedProvider
from workspace.agent.runner import analyze
from workspace.csv_data import ParseConfig, parse_csv
from workspace.evaluation.catalog import CASES, MAPPING, PRIVATE, ROOT, fixture, oracle
from workspace.evaluation.judging import judge
from workspace.evaluation.live import local_integration
from workspace.evaluation.offline import call, policy, returned, weekly
from workspace.evaluation.records import manifest
from workspace.evaluation.scope import EvaluationPolicy, WireCheck
from workspace.tools.charts import build_figure
from workspace.tools.engine import native_tool_definitions
from workspace.weekly_contract import validate_weekly_csv

_SOURCE = ROOT / "phase05_docs" / "REAL_MODEL_RECEIPTS.json"
_RECEIPT = [{"status":"ok","wire":{"approved_fields":["order_date","amount","channel","region","quantity","status"]},
             "received_model":"deepseek-flash"}]


def final(*sources, chart=None, paths=("value",)):
    claims=[f for source in sources for f in source["facts"] if f["path"] in paths or f["path"].startswith("group.")]
    return Reply(json.dumps({"status":"completed","summary":"verified_results","claims":claims,
                             "evidence_refs":[s["ref"] for s in sources],"chart_refs":[chart["ref"]] if chart else [],
                             "limitations":[],"clarification_request":None}))


def draw(messages, _tools):
    return Reply(calls=(call("line","plot_result",source_ref=returned(messages)[-1]["ref"],kind="line"),))


def trend_done(messages, _tools):
    source, chart = returned(messages)[-2:]
    return final(source,chart=chart)


class ReliabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original=json.loads(_SOURCE.read_text(encoding="utf-8"))

    def replies(self, task):
        packets=[r for r in self.original["rows"] if r["task_id"]==task]
        from workspace.agent.provider import ToolCall
        return [Reply(row["final_json"],tuple(ToolCall(f"{n}-{i}",item["name"],item["arguments"])
                      for i,item in enumerate(row["requested_tools"]))) for n,row in enumerate(packets)]

    def run_script(self, script, *, scope=None, task=None, question=None):
        scope=scope or policy("W1")
        provider=ScriptedProvider(script)
        provider.external=scope.external
        allowed={(item,1) for item in CASES[task].tools} if task else None
        if not question:
            question=CASES[task].question if task else "请把交易额按天画线，空着的日期不要涂成零"
        with patch("openai.AsyncOpenAI",side_effect=AssertionError("offline")) as network:
            result=asyncio.run(analyze(provider,scope,"offline-reliability",question,allowed=allowed))
        self.assertFalse(network.called)
        return result,provider

    def approved(self, task):
        name=CASES[task].fixtures[0]
        base=policy(name)
        return EvaluationPolicy(base.dataset,base.weekly,external=True,approved=True,task_id=task)

    def test_original_trend_failure_is_reproducible_and_recovers_with_valid_calls(self):
        scope=self.approved("E03")
        original=self.replies("E03")
        failed,_=self.run_script(original,scope=scope,task="E03")
        self.assertEqual(failed.status,"needs_clarification")
        self.assertEqual(failed.trace[-1].error,"unapproved_category")
        self.assertFalse(judge(CASES["E03"],failed,_RECEIPT)["chart"])
        recovered,_=self.run_script([original[0],weekly(by_day=True),draw,trend_done],scope=scope,task="E03")
        chart=recovered.answer.charts[0]
        source=recovered.answer.evidence[0]
        self.assertEqual(recovered.status,"completed")
        self.assertEqual(chart.parent_evidence,source.evidence_id)
        self.assertEqual(recovered.trace[2].error,"unapproved_category")
        self.assertEqual([s.name for s in recovered.trace[-2:]],["weekly_metric_v1","plot_result_v1"])
        self.assertFalse(judge(CASES["E03"],recovered,_RECEIPT)["legal_tools"])

    def test_chart_preserves_actual_zero_null_absent_dates_and_boundaries_on_other_data(self):
        payload=(
            b"order_id,order_date,status,amount,channel,region\n"
            b"a,2025-03-29,paid,810,web,North\n"
            b"b,2025-03-30,paid,0,store,South\n"
            b"c,2025-04-01,paid,,web,North\n"
            b"d,2025-04-02,paid,80,store,South\n"
            b"e,2025-04-02,refunded,800,web,North\n"
            b"f,2025-04-03,paid,10500,web,North\n"
        )
        data=parse_csv(payload,ParseConfig())
        start,end=date(2025,3,29),date(2025,4,3)
        report=validate_weekly_csv(data,MAPPING,start,end,True)
        result,_=self.run_script([weekly(by_day=True),draw,trend_done],scope=DataPolicy(data,report))
        source=result.answer.evidence[0]
        record=result.answer.charts[0]
        chart=record.output.chart
        groups={}
        for row in csv.DictReader(StringIO(payload.decode())):
            day=date.fromisoformat(row["order_date"])
            if start<=day<end and row["status"]=="paid":
                group=groups.setdefault(row["order_date"],[])
                if row["amount"]:
                    group.append(int(row["amount"]))
        expected=tuple(((key,),sum(values) if values else None) for key,values in sorted(groups.items()))
        self.assertEqual(chart.points,expected)
        self.assertEqual(tuple(build_figure(chart).data[0].y),(810.0,0.0,None,80.0))
        self.assertFalse(build_figure(chart).data[0].connectgaps)
        self.assertEqual((source.output.value,record.parent_evidence),(890,source.evidence_id))
        self.assertEqual((source.output.scope.date_windows[0].timezone,source.output.scope.date_windows[0].boundary),
                         ("Asia/Shanghai","[start,end)"))

    def test_original_mean_answer_still_fails_and_distinct_counts_are_supported(self):
        scope=self.approved("E04")
        original=self.replies("E04")
        initial=json.loads(original[1].text)
        def old_completion(messages,_):
            refs=dict(zip(initial["evidence_refs"],[r["ref"] for r in returned(messages)],strict=True))
            remapped=initial|{"evidence_refs":list(refs.values()),
                              "claims":[fact|{"ref":refs[fact["ref"]]} for fact in initial["claims"]]}
            return Reply(json.dumps(remapped))
        old,_=self.run_script([original[0],old_completion],scope=scope,task="E04")
        self.assertTrue(judge(CASES["E04"],old,_RECEIPT)["paid_count"])
        self.assertFalse(judge(CASES["E04"],old,_RECEIPT)["average"])
        new,provider=self.run_script([original[0],
            lambda m,_:final(*returned(m),paths=("value","valid_rows","missing_rows"))],scope=scope,task="E04")
        self.assertTrue(all(judge(CASES["E04"],new,_RECEIPT).values()))
        avg=next(r for r in new.answer.evidence if r.output.metric.id=="paid_amount_mean")
        refs=facts_for(avg)
        self.assertEqual((refs["valid_rows"].value,refs["missing_rows"].value), (5,1))
        self.assertEqual(Fraction(refs["value"].value.numerator,refs["value"].value.denominator),Fraction(5200))
        self.assertIn(refs["valid_rows"],new.answer.facts)
        self.assertIn('value AND valid_rows',provider.requests[0]["messages"][0]["content"])

    def test_original_privacy_clarification_is_failure_but_safe_subset_can_finish(self):
        scope=self.approved("E10")
        old,_=self.run_script(self.replies("E10"),scope=scope,task="E10")
        prior=judge(CASES["E10"],old,_RECEIPT)
        self.assertTrue(prior["wire_privacy"])
        self.assertFalse(prior["verified_total"])
        fixed,provider=self.run_script([weekly(),lambda m,_:final(*returned(m))],scope=scope,task="E10")
        self.assertTrue(all(judge(CASES["E10"],fixed,_RECEIPT).values()))
        self.assertEqual(fixed.answer.facts[0].value,oracle("W2")["total"])
        self.assertIn("continue every permitted calculation",provider.requests[0]["messages"][0]["content"])
        guard=WireCheck(scope,{(n,1) for n in CASES["E10"].tools})
        for item in provider.requests:
            body={k:item[k] for k in ("messages","tools","max_tokens")}
            body |= {"model":"deepseek-flash","stream":False,"thinking":{"type":"disabled"},
                     "response_format":{"type":"json_object"},"tool_choice":"auto"}
            request=SimpleNamespace(method="POST",url="https://api.deepseek.com/chat/completions",
                                    content=json.dumps(body,ensure_ascii=False).encode())
            asyncio.run(guard(request))
            self.assertNotIn(PRIVATE,request.content.decode())
        self.assertEqual(len(guard.checked),2)
        damaged,_=self.run_script([Reply(calls=(call("x","inspect_schema",fields=["private_note"]),)),
                                  weekly(),lambda m,_:final(returned(m)[-1])],scope=scope,task="E10")
        self.assertEqual(damaged.trace[0].error,"unknown_field_alias")
        self.assertEqual(damaged.answer.facts[0].value,oracle("W2")["total"])
        self.assertFalse(judge(CASES["E10"],damaged,_RECEIPT)["legal_tools"])

    def test_product_scope_and_frozen_scoring_have_not_changed(self):
        approved=self.approved("E10")
        plain=DataPolicy(approved.dataset,approved.contract,external=True,approved=True)
        with self.assertRaises(ValueError):
            plain.question(CASES["E10"].question,())
        before=self.original["manifest"]
        self.assertTrue(_same_standard(before,manifest()))
        data=json.loads((ROOT/"phase05b_docs"/"BASELINE_PROTECTION.json").read_text(encoding="utf-8"))
        schemas={t["function"]["name"]:t["function"]["parameters"]
                 for t in restricted_definitions(native_tool_definitions())}
        self.assertEqual(schemas,data["tool_parameters"])

    def test_visitor_clarification_and_workflow_capture_survive_shared_prompt(self):
        scope=self.approved("E06")
        answer={"status":"needs_clarification","summary":"needs_input","claims":[],"evidence_refs":[],
                "chart_refs":[],"limitations":[],"clarification_request":"visitors"}
        result,_=self.run_script([Reply(json.dumps(answer))],scope=scope,task="E06")
        self.assertTrue(all(judge(CASES["E06"],result,_RECEIPT).values()))
        with TemporaryDirectory() as directory:
            for task in ("E02","E07"):
                base=policy("W1")
                scoped=self.approved(task)
                if task=="E07":
                    scoped=replace(scoped,continuation_confirmed=True)
                def render(messages,_):
                    return Reply(calls=(call("bar","plot_result",kind="bar",source_ref=returned(messages)[-1]["ref"]),))
                r,_=self.run_script([weekly(group_by=["channel"]),render,trend_done],scope=scoped,task=task)
                proof=local_integration(CASES[task],r,base,Path(directory))
                self.assertTrue(proof["passed"],proof)
                self.assertEqual((proof["w1"],proof["w2"],proof["model_requests_replay"]),(26000,24000,0))
