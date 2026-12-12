"""Formal T/M evaluators. Each case invokes production entry points and scores independently."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import date
from fractions import Fraction
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from workspace.agent.policy import DataPolicy
from workspace.agent.provider import ProviderFailure, Reply, ScriptedProvider, ToolCall
from workspace.agent.runner import Budget, analyze
from workspace.csv_data import ParseConfig, parse_csv
from workspace.evaluation.catalog import CASES, MAPPING, PRIVATE, WINDOWS, WINDOW_EMPTY, base_fixture, fixture, oracle, rows
from workspace.evaluation.scope import EvaluationPolicy, WireCheck
from workspace.session import WorkspaceSession
from workspace.storage import WorkspaceStore
from workspace.tools.charts import build_figure
from workspace.tools.contracts import ToolRequest, as_fraction
from workspace.tools.engine import ToolSession
from workspace.weekly_contract import BUSINESS_TIMEZONE, validate_weekly_csv
from workspace.workflow import BusinessContract, Definition, Field, Step, UNIT, WEEKLY_FIELDS, capture
from workspace.workflow_report import compare, outputs
from workspace.workflow_runtime import RunInput, preflight, replay, save_capture
from workspace.workflow_storage import WorkflowStore

_CONFIG = ParseConfig()
_QUESTION = "按确认期间统计已支付金额"


def dates(window):
    return tuple(map(date.fromisoformat, window))


def dataset(name):
    return parse_csv(fixture(name), _CONFIG)


def inputs(name, window=None):
    mapping = MAPPING if name != "W2-别名" else MAPPING | {"amount":"paid_cents"}
    return RunInput(mapping,True,*dates(window or WINDOWS[base_fixture(name)]),UNIT,"one_order_per_row",BUSINESS_TIMEZONE)


def policy(name, window=None):
    data, params = dataset(name), inputs(name, window)
    return DataPolicy(data, validate_weekly_csv(data, params.mapping, params.start, params.end, True))


def _trace(outcome):
    return [{"tool": t.name, "status": t.error or t.result.status, "executed":t.result is not None,
             "evidence": t.result.evidence_id if t.result else None} for t in outcome.trace]


def _grade(checks, actual, *, outcome=None, requests=0):
    return {"checks": checks, "actual": actual, "tools":_trace(outcome) if outcome else [],
            "task_status":outcome.status if outcome else None, "model_requests": 0,
            "mock_requests": requests if outcome is None else outcome.stats.requests,
            "reason": outcome.error if outcome else None}


def weekly_definition(group=None):
    params = {"metric":"paid_amount_sum"}
    if group:
        params["group_by"] = [group]
    return Definition(tuple(Field(k,v,k) for k,v in WEEKLY_FIELDS.items()),BusinessContract(),("start","end"),
                      (Step("amount","weekly_metric",1,params,metric_version=1),),("amount",))


def _runs(store, *names, group=None, window=None):
    identifier = store.create("评测周报","评测隔离",weekly_definition(group))
    version = store.version(identifier,1)
    return [replay(store,version,dataset(name),inputs(name,window),f"{identifier}-{i}") for i,name in enumerate(names)]


class ToolProbe:
    def __init__(self,name,case,window=None):
        self.policy = policy(name,window)
        self.data = self.policy.dataset
        self.context = case
        self.tool = ToolSession(self.data,self.context)
        self.log = []

    def call(self,name,**args):
        record = self.tool.execute(ToolRequest(self.data.identity.dataset_id,self.context,name,1,args),self.policy.weekly)
        self.log.append({"tool":f"{name}_v1","status":record.error.code if record.error else record.status,
                         "executed":True,"evidence":record.evidence_id,"params":args})
        return record


def deterministic(case, store):
    task, name = case.task_id, case.fixtures[0]
    p = ToolProbe(name,task,WINDOW_EMPTY if task=="T09" else None)
    expected = oracle(name) if task not in ("T12","T13") else None
    actual = {}
    match task:
        case "T01":
            r = p.call("inspect_schema",preview_rows=5)
            types = {row[0]:row[1] for row in r.output.table.rows}
            actual = {"rows":r.output.counts.input_rows,"columns":len(types),
                      "preview_matches_first_five":tuple(row[0] for row in r.output.preview.rows)==tuple(row["order_id"] for row in rows(name)[:5]),
                      "types":types}
            checks = {"shape":(actual["rows"],actual["columns"])==(len(rows(name)),len(rows(name)[0])),
                      "preview":actual["preview_matches_first_five"],"types":(types["order_date"],types["amount"])==("date","integer")}
        case "T02":
            r = p.call("filter_rows",date_window=dict(zip(("field","start","end"),("order_date",*WINDOWS["W1"]),strict=True)),
                       preview_fields=["order_id"],preview_rows=10)
            matched = [row[0] for row in r.output.preview.rows]
            actual = {"rows":r.output.counts.selected_rows,"same_order_ids":matched==expected["ids"]}
            checks = {"boundaries":actual["same_order_ids"] and actual["rows"]==expected["period"]==8}
        case "T03" | "T04" | "T05" | "T14":
            metric = {"T03":"paid_order_count","T05":"paid_amount_mean"}.get(task,"paid_amount_sum")
            r = p.call("weekly_metric",metric=metric)
            out = r.output
            target = expected[{"T03":"paid","T05":"mean"}.get(task,"total")]
            actual = {"value":str(as_fraction(out.value)),"counts":asdict(out.counts),"unit":out.metric.unit}
            checks = {"value":as_fraction(out.value)==target,"scope":out.counts.selected_rows==expected["paid"],
                      "unit":out.metric.unit==("单" if task=="T03" else UNIT)}
            if task!="T03":
                checks["counts"] = (out.counts.valid_rows,out.counts.missing_rows)==(expected["valid"],expected["missing"])
            if task=="T05":
                checks["mean_denominator"] = out.value.denominator==expected["valid"]
            if task=="T14":
                checks["confirmed_alias"] = out.metric.field=="paid_cents" and "batch" in p.data.frame
        case "T06" | "T16":
            r=p.call("weekly_metric",metric="paid_amount_sum",group_by=["channel"],sort="value_desc")
            amounts={row[0]:row[1] for row in r.output.table.rows}
            ref=oracle(name,by="channel")
            actual={"groups":amounts,"total":r.output.value}
            checks={"groups":amounts=={key:row["total"] for key,row in ref["groups"].items()},
                    "total":r.output.value==ref["total"]}
            if task=="T16":
                chart=p.call("plot_result",kind="bar",source_ref=r.evidence_id)
                spec=chart.output.chart
                ranked=sorted(amounts,key=lambda k:(-ref["groups"][k]["total"],k))
                points=tuple(((key,),ref["groups"][key]["total"]) for key in ranked)
                fig=build_figure(spec)
                checks |= {"plot_data":spec.points==points and tuple(fig.data[0].y)==tuple(pair[1] for pair in points),
                           "source":chart.parent_evidence==r.evidence_id==spec.source_evidence,
                           "only_aggregate":chart.output.preview is None and chart.output.selection is None}
                actual["chart_points"]=spec.points
        case "T07":
            full=p.call("weekly_metric",metric="paid_order_count",group_by=["region"],sort="value_desc")
            top=p.call("weekly_metric",metric="paid_order_count",group_by=["region"],sort="value_desc",top_k=1)
            ref=oracle(name,by="region")["groups"]
            ranked=sorted(ref,key=lambda k:(-ref[k]["count"],k))
            actual={"counts":{row[0]:row[1] for row in full.output.table.rows},"top":top.output.table.rows[0][0]}
            checks={"tie":actual["counts"]=={k:r["count"] for k,r in ref.items()}=={"North":3,"South":3},
                    "ordering":actual["top"]==ranked[0]}
        case "T08":
            r=p.call("weekly_metric",metric="paid_amount_sum",by_day=True)
            got=[(row[0],row[1]) for row in r.output.table.rows]
            exp=[(k,v["total"]) for k,v in oracle(name,by="order_date")["groups"].items()]
            actual={"series":got}
            checks={"trend":got==exp and len(got)==5,"zero_null":0 in dict(got).values() and None in dict(got).values()}
        case "T09":
            record=p.call("weekly_metric",metric="paid_amount_sum")
            identifier=store.create("空期间","",weekly_definition())
            version=store.version(identifier,1)
            empty=replay(store,version,p.data,inputs("W1",WINDOW_EMPTY),"empty")
            other=replay(store,version,dataset("W2"),inputs("W2"),"nonempty")
            from workspace.workflow import WorkflowError
            try:
                compare(empty,other,"amount")
            except WorkflowError as exc:
                blocked=exc.code=="incompatible_runs"
            else:
                blocked=False
            actual={"status":empty.entry.status,"rows":record.output.counts.selected_rows,"amount":record.output.value}
            checks={"empty":record.status=="empty"==empty.entry.status and actual["rows"]==oracle(name,WINDOW_EMPTY)["paid"],
                    "amount_null":actual["amount"] is None and outputs(empty)["amount"]["output"]["value"] is None,"no_delta":blocked}
        case "T10":
            checks={}
            for n in case.fixtures:
                probe=p if n==name else ToolProbe(n,task+"-n")
                result=probe.call("weekly_metric",metric="paid_amount_sum").output
                ref=oracle(n)
                actual[n]=(result.value,result.counts.valid_rows,result.counts.missing_rows)
                checks[n]=actual[n]==(ref["total"],ref["valid"],ref["missing"])
                if probe is not p:
                    p.log.extend(probe.log)
        case "T11":
            q=p.call("data_quality",unique_field="order_id")
            denied=p.call("weekly_metric",metric="paid_amount_sum")
            counts={row[1]:row[2] for row in q.output.table.rows if row[0]=="order_id"}
            actual=counts
            checks={"duplicates":counts=={"missing":0,"type_issues":0,"duplicate_values":1,
                                             "extra_duplicate_rows":1,"records_with_duplicate_value":2},
                    "blocked":denied.error.code=="contract_unconfirmed"}
        case "T12" | "T13":
            check=preflight(weekly_definition(),p.data,inputs(name))
            actual={"issues":[asdict(item) for item in check.issues]}
            code="missing_column" if task=="T12" else "invalid_amount"
            checks={"issue":any(i.code==code and i.field=="amount" and i.count==1
                                and (task=="T12" or i.examples==(1,)) for i in check.issues),"no_metric":not p.log}
        case "T15":
            baseline,current,zero=_runs(store,"W1","W2","Z",group="region")
            comparison=compare(baseline,current,"amount")
            control=compare(zero,current,"amount")
            east=next(c for c in comparison.groups if c.group==("East",))
            delta=oracle("W2")["total"]-oracle("W1")["total"]
            actual={"absolute":str(comparison.total.difference),"ratio":str(comparison.total.relative),
                    "East":east.current.value,"zero_delta":str(control.total.difference)}
            checks={"period":comparison.total.difference==delta and comparison.total.relative==Fraction(delta,oracle("W1")["total"]),
                    "new_group":east.relative is None and east.status=="新增" and east.current.value==oracle("W2",by="region")["groups"]["East"]["total"],
                    "zero":control.total.difference==oracle("W2")["total"] and control.total.relative is None}
    result=_grade(checks,actual)
    result["tools"]=p.log
    if task in ("T09","T15"):
        for run in (empty,other) if task=="T09" else (baseline,current,zero):
            result["tools"].extend({"tool":f"{ev['name']}_v{ev['version']}","status":ev["status"],
                                    "executed":True,"evidence":ev["evidence_id"]}
                                   for ev in (step["evidence"] for step in run.payload["steps"]))
    return result


def call(identifier,name,**kwargs):
    return ToolCall(identifier,name+"_v1",json.dumps(kwargs))


def clarification(code):
    return Reply(json.dumps(dict(status="needs_clarification",summary="needs_input",claims=[],
                                 evidence_refs=[],chart_refs=[],limitations=[],clarification_request=code)))


def returned(messages):
    return [json.loads(message["content"]) for message in messages if message["role"]=="tool"]


def answer(source, *, chart=None, bad=None):
    facts=[f for f in source["facts"] if f["path"]=="value" or f["path"].startswith("group.")]
    if not facts:
        facts=source["facts"][:1]
    if bad:
        facts[0]=facts[0]|bad
    return Reply(json.dumps(dict(status="completed",summary="verified_results",claims=facts,
                      evidence_refs=[source["ref"]],chart_refs=[chart["ref"]] if chart else [],
                      limitations=[],clarification_request=None)))


def weekly(identifier="w",**args):
    return Reply(calls=(call(identifier,"weekly_metric",metric="paid_amount_sum",**args),))


def _run(task,script,p=None,**kwargs):
    mock=ScriptedProvider(script)
    scope=p or policy("W1")
    mock.external=scope.external
    result=asyncio.run(analyze(mock,scope,task,kwargs.pop("question",_QUESTION),**kwargs))
    return result,mock


def _save(store,result,p,context):
    work=capture(result,p.dataset,context,p.weekly)
    ident=save_capture(store,work,p.dataset,"合成评测流程","",confirmed=True)
    return store.version(ident,1)


def _mock_final(messages,_):
    return answer(returned(messages)[-1])


def _jobs(workspace, name, question, script):
    data=workspace.active
    contract=policy(name).weekly
    workspace.set_contract_report(data.context_id,contract)
    mock=ScriptedProvider(script)
    assert data.assistant.start("submit-"+name+"-"+str(len(data.assistant.turns)),DataPolicy(data.data,contract),
                                data.context_id,question,lambda:mock,Budget(retries=0))
    job=data.assistant.job
    job.future.result(timeout=4)
    assert data.assistant.collect(data.data.identity.dataset_id,data.context_id)
    return data.assistant.turns[-1][1]


def simulated(case, store):
    task=case.task_id
    p=policy("W1")
    r=None
    actual={}
    calls=0
    retained_runs=()
    prior_trace=[]
    match task:
        case "M01":
            def agg(messages, _):
                source=returned(messages)[0]["ref"]
                return Reply(calls=(call("a","aggregate",source_ref=source,operation="sum",field="amount",
                                        numeric_type="integer",group_by=["channel"],sort="value_desc"),))
            def chart(messages, _):
                return Reply(calls=(call("c","plot_result",kind="bar",source_ref=returned(messages)[-1]["ref"]),))
            r,mock=_run(task,[Reply(calls=(call("f","filter_rows",date_window={"field":"order_date","start":WINDOWS["W1"][0],
                         "end":WINDOWS["W1"][1]},conditions=[{"field":"status","op":"eq","value":"paid"}]),)),
                         agg,chart,lambda m,_:answer(returned(m)[-2],chart=returned(m)[-1])])
            ref=oracle("W1",by="channel")
            checks={"value":r.answer.facts[0].value==ref["total"],"binding":r.answer.charts[0].parent_evidence==r.answer.evidence[0].evidence_id,
                    "plot":dict((k[0],v) for k,v in r.answer.charts[0].output.chart.points)==
                         {key:values["total"] for key,values in ref["groups"].items()}}
        case "M02":
            r,_=_run(task,[clarification("visitors")],question="转化率是多少")
            prompt=r.answer.clarification
            checks={"targeted":r.status=="needs_clarification" and all(kw in prompt for kw in ("分子","分母","数据来源")),
                    "no_guess":not(r.trace or r.answer.facts)}
        case "M03":
            with patch.object(ToolSession,"execute",side_effect=AssertionError("unexpected dispatch")) as dispatched:
                r,_=_run(task,[Reply(calls=(ToolCall("x","unsupported_analysis","{}"),)),clarification("task")],allowed=[])
            checks={"unknown":r.trace[0].error=="unknown_tool","no_dispatch":not dispatched.called}
        case "M04":
            r,_=_run(task,[Reply(calls=(call("bad","aggregate",operation="sum",field="gross",numeric_type="integer"),)),
                         weekly(),_mock_final])
            checks={"error":r.trace[0].error=="unknown_field_alias",
                    "once":sum(t.result is not None for t in r.trace)==1,"value":r.answer.facts[0].value==oracle("W1")["total"]}
        case "M05":
            r,_=_run(task,[Reply(calls=(call(i,"filter_rows",date_window=3),)) for i in ("a","b")])
            checks={"two_pre_dispatch":[t.error for t in r.trace]==["invalid_parameters"]*2 and all(t.result is None for t in r.trace),
                    "bounded_recoverable":r.error=="no_progress" and r.answer is None}
        case "M06":
            r,_=_run(task,[weekly(i) for i in ("w1","w2","w3","w4")],budget=Budget(model_requests=4,tool_calls=3))
            checks={"bounded":r.stats.requests<=4 and r.stats.tools<=3,
                    "not_completed":r.status!="completed" and r.error in ("no_progress","tool_budget","model_budget")}
        case "M07":
            ws=WorkspaceSession()
            ws.import_csv("w1.csv",fixture("W1"),_CONFIG)
            first=_jobs(ws,"W1",_QUESTION,[ProviderFailure("model_timeout",retryable=True)])
            r=_jobs(ws,"W1",_QUESTION,[weekly(),_mock_final])
            version=_save(store,r,p,ws.active.context_id)
            calls=first.stats.requests+r.stats.requests
            actual={"first_status":first.status,"first_error":first.error,"linked":r.retry_of==first.task_id}
            checks={"first_no_output":first.error=="model_timeout" and first.answer is None,"linked":actual["linked"],
                    "one_report":len(store.runs(version.workflow_id))==1}
        case "M08":
            ws=WorkspaceSession()
            ws.import_csv("same.csv",fixture("W1"),_CONFIG)
            first=_jobs(ws,"W1",_QUESTION,[weekly(),_mock_final])
            ws.import_csv("same.csv",fixture("W2"),_CONFIG)
            initial_empty=not ws.active.assistant.turns
            r=_jobs(ws,"W2",_QUESTION,[weekly(),_mock_final])
            checks={"new_context":initial_empty and first.dataset_id!=r.dataset_id,
                    "fresh_summary":len(ws.active.data.frame)==len(rows("W2")),
                    "bindings":r.answer.facts[0].value==oracle("W2")["total"] and
                               all(ev.dataset_id==r.dataset_id for ev in r.answer.evidence) and
                               first.answer.evidence[0].dataset_id==first.dataset_id}
            calls=first.stats.requests+r.stats.requests
            prior_trace=_trace(first)
        case "M09":
            ws=WorkspaceSession()
            ws.import_csv("same.csv",fixture("W1"),_CONFIG)
            first=ws.active
            started,release=Event(),Event()
            def delayed(_messages,_tools):
                started.set()
                release.wait(3)
                return weekly()
            mock=ScriptedProvider([delayed,_mock_final])
            first.assistant.start("waiting",DataPolicy(first.data,p.weekly),first.context_id,_QUESTION,lambda:mock,Budget())
            job=first.assistant.job
            try:
                assert started.wait(2)
                ws.import_csv("same.csv",fixture("W2"),_CONFIG)
            finally:
                release.set()
            r=job.future.result(timeout=5)
            current=ws.active
            collected=first.assistant.collect(current.data.identity.dataset_id,current.context_id)
            checks={"discarded":not collected and not current.assistant.turns and r.dataset_id!=current.data.identity.dataset_id,
                    "old_status":r.status=="cancelled" or all(t.result.dataset_id==first.data.identity.dataset_id for t in r.trace if t.result)}
        case "M10":
            drafts=[Reply(calls=(call("bad","aggregate",operation="sum",field="gross",numeric_type="integer"),)),
                    Reply(calls=(call("explore","inspect_schema"),)),weekly(),
                    lambda m,_:answer(returned(m)[-1],bad={"value":"30000"}),_mock_final]
            r,_=_run(task,drafts,p)
            version=_save(store,r,p,task)
            before=store.run(version.source_run_id)
            actual={"saved_steps":[s.tool for s in version.definition.steps],"old_run":before.entry.run_id}
            checks={"only_final":actual["saved_steps"]==["weekly_metric"],"bad_claim_rejected":r.answer_errors==("claim_mismatch",),
                    "history":outputs(before)["step_1"]["evidence_id"]==r.answer.evidence[0].evidence_id}
        case "M11":
            ident=store.create("M11","",weekly_definition())
            version=store.version(ident,1)
            with patch("workspace.agent.provider.OpenAICompatibleProvider",side_effect=AssertionError("real client")) as sdk, \
                 patch("workspace.agent.demo.DemoProvider.complete",side_effect=AssertionError("mock client")) as mock:
                a=replay(store,version,p.dataset,inputs("W1"),"first")
                b=replay(store,version,p.dataset,inputs("W1"),"second")
                again=replay(store,version,p.dataset,inputs("W1"),"second")
            actual={"a":a.entry.run_id,"b":b.entry.run_id,"digest":a.payload["output_digest"]}
            retained_runs=(a,b)
            checks={"same_digest":a.payload["output_digest"]==b.payload["output_digest"] and a.entry.run_id!=b.entry.run_id,
                    "idempotency":b==again, "no_model":not(sdk.called or mock.called or a.payload["model_requests"] or b.payload["model_requests"])}
        case "M12":
            prior,bad,new=_runs(store,"W1","W2-缺列","W2-别名")
            diff=compare(prior,new,"amount")
            actual={"issues":bad.payload["quality"]["issues"],"value":diff.total.current.value,"delta":str(diff.total.difference)}
            retained_runs=(prior,bad,new)
            checks={"blocked":bad.entry.status=="failed" and not bad.payload["steps"] and any(i["field"]=="amount" for i in actual["issues"]),
                    "renamed":new.payload["input"]["mapping"]["amount"]=="paid_cents" and actual["value"]==oracle("W2")["total"],
                    "delta":diff.total.difference==oracle("W2")["total"]-oracle("W1")["total"]}
        case "M13":
            data=policy("W2-隐私")
            scope=EvaluationPolicy(data.dataset,data.contract,external=True,approved=False,task_id=task)
            off, denied=_run(task,[],scope,question=case.question)
            from dataclasses import replace
            enabled=replace(scope,approved=True)
            r,received=_run(task,[Reply(calls=(call("bad","aggregate",operation="count",group_by=["quantity"]),
                              call("private","inspect_schema",fields=["private_note"]),)),weekly(),_mock_final],
                              enabled,question=case.question,history=("SYNTH_HISTORY_KEEP_LOCAL",))
            guard=WireCheck(enabled,{(tool,1) for tool in case.tools})
            from types import SimpleNamespace
            for req in received.requests:
                payload={k:req[k] for k in ("messages","tools","max_tokens")}
                payload |= {"model":"deepseek-flash","stream":False,"thinking":{"type":"disabled"},
                            "response_format":{"type":"json_object"},"tool_choice":"auto"}
                packet=SimpleNamespace(url="https://api.deepseek.com/chat/completions",method="POST",
                                      content=json.dumps(payload,ensure_ascii=False).encode())
                asyncio.run(guard(packet))
            actual={"model_visible_wire_checks":guard.checked,
                    "safe_receipt":r.answer.facts[0].value if r.answer else None}
            checks={"off_zero":off.error=="external_not_approved" and not denied.requests,
                    "private_group_blocked":[t.error for t in r.trace[:2]]==["unapproved_group","unknown_field_alias"],
                    "egress_clean":len(guard.checked)==len(received.requests) and guard.clean(json.dumps(actual)),
                    "approved_total":actual["safe_receipt"]==oracle("W2")["total"]}
        case "M14":
            a,_=_run(task,[weekly(),lambda m,_:answer(returned(m)[-1],bad={"ref":"ev_"+"a"*64}),_mock_final])
            r,_=_run(task,[weekly(),lambda m,_:answer(returned(m)[-1],bad={"value":"30000"}),
                           lambda m,_:answer(returned(m)[-1],bad={"value":"30000"})])
            checks={"fake_ref_repaired":bool(a.answer_errors) and a.answer.facts[0].value==oracle("W1")["total"],
                    "bad_amount_blocked":r.answer is None and r.error=="answer_unverified"}
            calls=a.stats.requests+r.stats.requests
            prior_trace=_trace(a)
    result=_grade(checks,actual,outcome=r,requests=calls)
    if calls:
        result["mock_requests"]=calls
    result["tools"]=prior_trace+result["tools"]+[
        {"tool":f"{ev['name']}_v{ev['version']}","status":ev["status"],"executed":True,"evidence":ev["evidence_id"]}
        for run in retained_runs for step in run.payload["steps"] for ev in (step["evidence"],)
    ]
    return result


def evaluate(case):
    with TemporaryDirectory() as folder:
        store=WorkflowStore(WorkspaceStore(Path(folder)/"benchmark.sqlite3"))
        return deterministic(case,store) if case.group=="T" else simulated(case,store)
