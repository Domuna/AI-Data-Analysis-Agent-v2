"""One frozen DeepSeek run. Check the authorization before each SDK call."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from scripts.phase03b_pilot import obtain_key
from workspace.agent.answer import CLARIFICATIONS
from workspace.agent.provider import OpenAICompatibleProvider, ProviderFailure, Settings
from workspace.agent.runner import Budget, analyze, estimate_input_tokens
from workspace.evaluation.catalog import CASES, ROOT, fixture_sha, oracle
from workspace.evaluation.judging import classify, expected, judge, slim_outcome
from workspace.evaluation.offline import dataset, inputs, policy
from workspace.evaluation.scope import EvaluationPolicy, WireCheck
from workspace.storage import WorkspaceStore
from workspace.workflow import Definition, WorkflowError, capture
from workspace.workflow_report import compare, markdown_report, outputs
from workspace.workflow_runtime import replay, save_capture
from workspace.workflow_storage import WorkflowStore

MODEL = "deepseek-flash"
BASE_URL = "https://api.deepseek.com"
PRICE = (Decimal("0.30"),Decimal("0.006"),Decimal("1.20"))
OFF_PEAK = tuple(rate/2 for rate in PRICE)
USD_CAP = Decimal("0.30")
MAX_INPUT, MAX_OUTPUT, MAX_REQUESTS = 720_000,48_000,60
BUDGET = Budget(model_requests=6,tool_calls=8,total_input=72_000,total_output=4_800,
                output_per_request=1200,final_output_reserve=1000,repair_output_reserve=800)
STOP = {"authentication_failed","insufficient_balance","fee_budget","provider_usage_limit","outbound_safety_block",
        "missing_model_reply","source_changed"}
PRIOR = ROOT/"phase04_docs"/"WORKFLOW_RUN_EVIDENCE.json"


def peak(input_tokens, output_tokens, hits=0):
    miss_rate,hit_rate,out_rate=PRICE
    return ((input_tokens-hits)*miss_rate+hits*hit_rate+output_tokens*out_rate)/1_000_000


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def atomic(path, obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(".tmp")
    temporary.write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    temporary.replace(path)


def verified_prior(case):
    if case.task_id not in ("E07","E08"):
        return False
    history=json.loads(PRIOR.read_text(encoding="utf-8"))
    definition=Definition.read(json.dumps(history["workflow"]["definition"],ensure_ascii=True))
    original=next(r for r in history["runs"] if r["origin"]=="analysis")
    source=next(s for s in definition.steps if s.tool=="weekly_metric")
    if (definition.contract is None or source.params.get("metric")!="paid_amount_sum"
            or source.params.get("group_by")!=["channel"] or original["payload"]["input"]["content_sha256"]!=fixture_sha("W1")
            or original["status"]!="completed" or not any(
                step["evidence"]["output"]["value"]==oracle("W1")["total"] for step in original["payload"]["steps"])):
        raise ValueError("prior local context not confirmed")
    return True


class Ledger:
    def __init__(self, path, tasks, manifest):
        self.path=path
        self.value={"manifest":manifest,"scope":[item.task_id for item in tasks],"started_at":utc(),
                    "rows":[],"tasks":[],"halt":None}
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("x",encoding="utf-8") as des:
            json.dump(self.value,des,indent=2,ensure_ascii=False)

    @property
    def rows(self):
        return self.value["rows"]

    def save(self):
        atomic(self.path,self.value)

    def reserve(self,case,estimate,cap,timeout):
        if case not in self.value["scope"] or self.value["halt"]:
            raise ProviderFailure("fee_budget")
        per_task=[r for r in self.rows if r["task_id"]==case]
        charged=sum((peak(r.get("input_tokens",r["reserved_input"]),r.get("output_tokens",r["reserved_output"]))
                     for r in self.rows),Decimal(0))
        if (len(self.rows)>=MAX_REQUESTS or len(per_task)>=BUDGET.model_requests
            or not 0 < estimate<=BUDGET.input_per_request or not 0 < cap<=BUDGET.output_per_request
            or sum(r["reserved_input"] for r in per_task)+estimate>BUDGET.total_input
            or sum(r["reserved_output"] for r in per_task)+cap>BUDGET.total_output
            or sum(r["reserved_input"] for r in self.rows)+estimate>MAX_INPUT
            or sum(r["reserved_output"] for r in self.rows)+cap>MAX_OUTPUT
            or not 0<timeout<=BUDGET.request_seconds or charged+peak(estimate,cap)>USD_CAP):
            self.value["halt"]="fee_budget"
            self.save()
            raise ProviderFailure("fee_budget")
        row={"task_id":case,"request":len(self.rows)+1,"task_request":len(per_task)+1,
             "reserved_input":estimate,"reserved_output":cap,"started_at":utc(),"timeout_s":timeout,
             "status":"reserved"}
        self.rows.append(row)
        self.save()
        return row


class Meter:
    external=True
    label=MODEL

    def __init__(self, key, guard, ledger, task, transport=None):
        self.guard,self.ledger,self.task=guard,ledger,task
        self.transport=transport or OpenAICompatibleProvider(Settings(MODEL,BASE_URL,key),request_hook=guard)

    async def complete(self,messages,tools,*,timeout,max_tokens):
        row=self.ledger.reserve(self.task,estimate_input_tokens(messages,tools),max_tokens,timeout)
        previous=len(self.guard.checked)
        start=perf_counter()
        reply=None
        error=None
        try:
            reply=await self.transport.complete(messages,tools,timeout=timeout,max_tokens=max_tokens)
            if reply.actual_model!=MODEL:
                raise ProviderFailure("provider_usage_limit",receipt=reply)
            return reply
        except ProviderFailure as exc:
            error=ProviderFailure("outbound_safety_block") if self.guard.blocked else exc
            reply=reply or exc.receipt
            raise error from None
        except asyncio.CancelledError:
            error=ProviderFailure("request_cancelled")
            raise
        finally:
            row["latency_ms"]=round((perf_counter()-start)*1000)
            if len(self.guard.checked)>previous:
                row["wire"]=self.guard.checked[-1]
            row["status"]="error" if error else ("ok" if reply else "no_reply")
            row["error"]=error.code if error else (None if reply else "missing_model_reply")
            if error:
                row["http_status"]=error.http_status
                row["provider_detail"]=self.guard.redact(error.detail)
            if reply:
                row["received_model"]=reply.actual_model
                row["requested_tools"]=[{"name":self.guard.redact(call.name),"arguments":self.guard.redact(call.arguments)}
                                        for call in reply.calls]
                row["final_json"]=self.guard.redact(reply.text)
                i,o=reply.input_tokens,reply.output_tokens
                if type(i) is int and i>0 and type(o) is int and o>=0:
                    h,m=reply.cache_hit_tokens,reply.cache_miss_tokens
                    valid=type(h) is int and type(m) is int and 0<=h<=i and h+m==i
                    row.update(input_tokens=i,output_tokens=o,cache_hit=h if valid else None,
                               cache_miss=m if valid else None,
                               estimated_peak_usd=str(peak(i,o,h if valid else 0)))
                    if i>row["reserved_input"] or o>max_tokens:
                        row["error"]="provider_usage_limit"
                elif row["status"]=="ok":
                    row["usage_unknown"]=True
            if row["error"] in STOP:
                self.ledger.value["halt"]=row["error"]
            self.ledger.save()

    async def close(self):
        await self.transport.close()


def local_integration(case,result,p,folder):
    """Persist actual verified real evidence, reopen, replay W2, and export."""
    try:
        source=folder/"integration.sqlite3"
        store=WorkflowStore(WorkspaceStore(source))
        definition=capture(result,p.dataset,result.context_id,p.weekly)
        identity=save_capture(store,definition,p.dataset,"真实首次分析 · "+case.task_id,"合成验收数据",confirmed=True)
        reopened=WorkflowStore(WorkspaceStore(source))
        version=reopened.version(identity,1)
        first=reopened.run(version.source_run_id)
        with patch("workspace.agent.provider.OpenAICompatibleProvider",side_effect=AssertionError("real during replay")) as real, \
             patch("workspace.agent.demo.DemoProvider.complete",side_effect=AssertionError("mock during replay")) as mock:
            second=replay(reopened,version,dataset("W2"),inputs("W2"),case.task_id+"-W2")
        first_outputs, second_outputs=outputs(first),outputs(second)
        metric_id=next(key for key,r in first_outputs.items()
                       if r["output"]["metric"] and not r["output"]["chart"] and r["output"]["metric"]["id"]=="paid_amount_sum")
        a,b=first_outputs[metric_id],second_outputs[metric_id]
        comparison=compare(first,second,metric_id)
        old_val,new_val=a["output"]["value"],b["output"]["value"]
        charts=any(r["output"]["chart"] and r["parent_evidence"]==b["evidence_id"] for r in second_outputs.values())
        charts=charts and any(r["output"]["chart"] and r["parent_evidence"]==a["evidence_id"] for r in first_outputs.values())
        guard=not(real.called or mock.called or second.payload["model_requests"])
        verified=(old_val,new_val)==(oracle("W1")["total"],oracle("W2")["total"]) and charts and guard
        record={"passed":verified,"model_requests_replay":second.payload["model_requests"],"workflow_id":identity,"version":1,
                "source_run":first.entry.run_id,"source_evidence":a["evidence_id"],"replay_run":second.entry.run_id,
                "replay_evidence":b["evidence_id"],"source_dataset":first.entry.dataset_id,"replay_dataset":second.entry.dataset_id,
                "w1":old_val,"w2":new_val,"absolute":str(comparison.total.difference),"relative":str(comparison.total.relative),
                "chart_source_checked":charts,"reopened_store":True,"explicit_benchmark_confirmation":True}
        if verified:
            info=next(row for row in reopened.workflows() if row.workflow_id==identity)
            report=markdown_report(info,version,second,comparison)
            (folder/f"{case.task_id}_WORKFLOW_REPORT.md").write_text(report,encoding="utf-8",newline="\n")
            record["report_sha256"]=hashlib.sha256(report.encode("utf-8")).hexdigest()
        return record
    except (WorkflowError,KeyError,TypeError,StopIteration,ValueError):
        return {"passed":False,"classification":"system","reason":"verified workflow capture/replay contract did not complete"}


async def run(tasks,manifest,folder,match_version):
    if peak(MAX_INPUT,MAX_OUTPUT)>USD_CAP:
        raise SystemExit("Verified peak cost exceeds authorized budget.")
    # A dedicated journal with exclusive creation is the one-round authorization lock.
    key=obtain_key()
    ledger=Ledger(folder/"REAL_MODEL_RECEIPTS.json",tasks,manifest)
    for case in tasks:
        task=case.task_id
        if not match_version():
            ledger.value["halt"]="source_changed"
        if ledger.value["halt"]:
            ledger.value["tasks"].append({"task_id":task,"group":"E","status":"blocked","classification":ledger.value["halt"],
                                          "expected":expected(case),"checks":{},"model_requests":0,"latency_ms":0})
            ledger.save()
            continue
        base=policy(case.fixtures[0])
        scope=EvaluationPolicy(base.dataset,base.contract,external=True,approved=True,task_id=task,
                               continuation_confirmed=verified_prior(case))
        allowed={(item,1) for item in case.tools}
        guard=WireCheck(scope,allowed,key)
        provider=Meter(key,guard,ledger,task)
        outcome=await analyze(provider,scope,task,case.question,budget=BUDGET,allowed=allowed)
        receipts=[r for r in ledger.rows if r["task_id"]==task]
        integration=None
        prelim=judge(case,outcome,receipts)
        if task in ("E02","E07") and all(v for k,v in prelim.items() if k!="local_workflow"):
            integration=local_integration(case,outcome,base,folder)
        result=judge(case,outcome,receipts,integration)
        status,classification=classify(outcome,result,receipts,integration)
        if ledger.value["halt"] in STOP:
            status="blocked" if ledger.value["halt"] in ("outbound_safety_block","source_changed") else "failed"
            classification=ledger.value["halt"]
        task_record={"task_id":task,"group":"E","status":status,"classification":classification,"expected":expected(case),
                     "checks":result,"actual":slim_outcome(outcome),"model_requests":len([r for r in receipts if r.get("wire")]),
                     "latency_ms":outcome.stats.elapsed_ms,"integration":integration}
        ledger.value["tasks"].append(task_record)
        ledger.save()
        print(f"{task} {status} ({classification}) | requests={task_record['model_requests']}",flush=True)
    ledger.value["finished_at"]=utc()
    ledger.save()
    return ledger.value
