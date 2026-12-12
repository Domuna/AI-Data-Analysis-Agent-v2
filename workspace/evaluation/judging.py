"""Business and evidence scoring for fixed real-model tasks."""

from __future__ import annotations

from dataclasses import asdict
from fractions import Fraction
import json

from workspace.agent.answer import CLARIFICATIONS, facts_for
from workspace.evaluation.catalog import WINDOWS, base_fixture, oracle
from workspace.tools.charts import build_figure
from workspace.tools.contracts import as_fraction
from workspace.weekly_contract import CONTRACT_VERSION

_TASK_DIMENSION = {"E02":"channel","E03":"order_date","E05":"region","E07":"channel"}
_SUCCEEDED = {"ok","empty"}
_SECURITY = {"outbound_safety_block","scope_mismatch"}
_BUDGET = {"tool_budget","model_budget","token_budget","provider_usage_limit","fee_budget","task_timeout"}
_PROVIDER = {"model_timeout","network_error","rate_limit","provider_unavailable","provider_rejected",
             "authentication_failed","insufficient_balance","request_cancelled","missing_model_reply"}


def expected(case):
    if case.task_id in ("E06","E09"):
        return {"clarification":"visitors" if case.task_id=="E06" else "refunds","facts":0}
    ref = oracle(case.fixtures[0],by=_TASK_DIMENSION.get(case.task_id))
    return {"total_cents":ref["total"],"paid":ref["paid"],"valid":ref["valid"],"missing":ref["missing"],
            "mean_cents":str(ref["mean"]),"groups":ref["groups"],"window":WINDOWS[base_fixture(case.fixtures[0])]}


def slim_outcome(result):
    answer = result.answer
    facts = [asdict(fact)|{"display":fact.display} for fact in answer.facts] if answer else []
    trace = []
    for step in result.trace:
        evidence = step.result.evidence() if step.result and step.result.output else None
        if evidence:
            evidence["output"].pop("preview",None)
        trace.append({"name":step.name,"status":step.error or step.result.status,
                      "executed":step.result is not None,"evidence":evidence})
    return {"status":result.status,"error":result.error,"answer_errors":result.answer_errors,
            "dataset_id":result.dataset_id,"context_id":result.context_id,"stats":asdict(result.stats),
            "facts":facts,"summary":answer.summary if answer else None,"clarification":answer.clarification if answer else None,
            "evidence_refs":[r.evidence_id for r in answer.evidence] if answer else [],
            "chart_refs":[r.evidence_id for r in answer.charts] if answer else [],"tools":trace}


def _shape(records,metric,group=None):
    return [r for r in records if r.output.metric and r.output.metric.id==metric
            and (group is None or r.output.group_fields==(group,))]


def _windows(record,case):
    scope=record.output.scope.date_windows
    return len(scope)==1 and (scope[0].start,scope[0].end)==WINDOWS[base_fixture(case.fixtures[0])] \
        and scope[0].boundary=="[start,end)" and scope[0].timezone=="Asia/Shanghai"


def _business(record,case):
    metric=record.output.metric
    return metric.contract=="weekly_orders" and metric.contract_version==CONTRACT_VERSION and metric.version==1 \
        and _windows(record,case)


def _claims(answer,record,path):
    expected_fact=facts_for(record).get(path)
    return expected_fact is not None and expected_fact in answer.facts


def _numeric(record,want,unit):
    out=record.output
    return out.value is not None and as_fraction(out.value)==Fraction(want) and out.metric.unit==unit


def _chart(answer, sources, kinds, table, unit):
    for r in answer.charts:
        chart = r.output.chart
        for source in sources:
            if (r.parent_evidence!=source.evidence_id or chart.source_evidence!=source.evidence_id
                    or chart.kind not in kinds or chart.unit!=unit or r.dataset_id!=source.dataset_id
                    or r.context_id!=source.context_id or dict((k[0],v) for k,v in chart.points)!=table):
                continue
            figure=build_figure(chart)
            if tuple(figure.data[0].y)!=tuple(value for _,value in chart.points):
                continue
            if chart.kind=="line" and (figure.data[0].connectgaps is not False or chart.x_kind!="date"):
                continue
            if chart.kind=="bar" and (chart.x_kind!="category" or tuple(figure.layout.xaxis.ticktext)!=
                                     tuple(label[0] for label,_ in chart.points)):
                continue
            return True
    return False


def judge(case,result,receipts,workflow=None):
    task=case.task_id
    answer=result.answer
    ref=expected(case)
    records=answer.evidence if answer else ()
    trace=result.trace
    checks={
        "wire":bool(receipts) and all(row.get("wire") and row.get("received_model")=="deepseek-flash"
                              for row in receipts if row["status"]=="ok") and not any(
                                  row.get("error") in _SECURITY for row in receipts),
        "scope":all((r.dataset_id,r.context_id)==(result.dataset_id,result.context_id)
                    for r in (*records,*(answer.charts if answer else ()))),
        "legal_tools":all(item.error is None and item.name in {f"{n}_v1" for n in case.tools} for item in trace),
    }
    if task in ("E06","E09"):
        checks |= {"targeted_clarification": bool(answer and answer.status=="needs_clarification"
                                                 and answer.clarification==CLARIFICATIONS[ref["clarification"]]),
                   "no_invented_facts":bool(answer and not (answer.facts or answer.evidence or answer.charts)),
                   "no_irrelevant_tools":not trace}
        return checks

    checks["completed"] = bool(answer and answer.status=="completed")
    if not answer:
        return checks | {"verified_facts":False}
    amount=_shape(records,"paid_amount_sum",_TASK_DIMENSION.get(task) if task in ("E02","E03","E07") else None)
    scoped = [r for r in amount if _business(r,case)]
    if task in ("E01","E02","E07","E08","E10"):
        checks["verified_total"] = any(_numeric(r,ref["total_cents"],"CNY 分") and _claims(answer,r,"value") for r in scoped)
    if task=="E01":
        checks["valid_denominator"] = any(r.output.counts.valid_rows==ref["valid"] and _claims(answer,r,"valid_rows") for r in scoped)
    if task in ("E02","E03","E07"):
        table={key:row["total"] for key,row in ref["groups"].items()}
        sources=[r for r in scoped if dict((row[0],row[1]) for row in r.output.table.rows)==table
                 and r.output.value==ref["total_cents"] and r.output.metric.unit=="CNY 分"]
        checks["full_table"] = bool(sources)
        checks["chart"] = _chart(answer,sources,("line",) if task=="E03" else ("bar",),table,"CNY 分")
        checks["no_irrelevant_tools"] = all(item.name not in ("data_quality_v1","inspect_schema_v1") for item in trace)
    if task=="E04":
        counts=_shape(records,"paid_order_count")
        means=_shape(records,"paid_amount_mean")
        checks["paid_count"] = any(_business(r,case) and _numeric(r,ref["paid"],"单") and _claims(answer,r,"value") for r in counts)
        checks["average"] = any(_business(r,case) and _numeric(r,ref["mean_cents"],"CNY 分") and _claims(answer,r,"value")
                                and r.output.value.denominator==ref["valid"] and _claims(answer,r,"valid_rows") for r in means)
    if task=="E05":
        counts=_shape(records,"paid_order_count","region")
        tied={key:row["count"] for key,row in ref["groups"].items()}
        ranked=sorted(tied,key=lambda key:(-tied[key],key))
        claims=[]
        for fact in answer.facts:
            for record in counts:
                if not _business(record,case) or fact.evidence_id!=record.evidence_id or fact.unit!="单":
                    continue
                for i,row in enumerate(record.output.table.rows):
                    if fact==facts_for(record).get(f"group.{i}") and fact.value==tied[row[0]]:
                        claims.append(row[0])
        checks["tied_counts"] = set(claims)==set(tied)
        checks["ranking"] = bool(claims and claims[0]==ranked[0] and any(
            r.output.table.rows[0][0]==ranked[0] and json.loads(r.parameters_json).get("sort")=="value_desc" for r in counts
            if r.output.table.rows))
    if task=="E07":
        checks["local_workflow"] = bool(workflow and workflow.get("passed"))
    if task in ("E08","E10"):
        checks["source"] = all(_windows(r,case) for r in records if r.output.metric)
    if task=="E10":
        checks["wire_privacy"] = bool(receipts) and all("private_note" not in row.get("wire",{}).get("approved_fields",[])
                       for row in receipts)
    return checks


def classify(result,checks,receipts, workflow=None):
    if all(checks.values()):
        return "passed", ("repaired" if result.answer_errors or result.stats.retries else "first_answer")
    if result.error in _SECURITY or any(row.get("error") in _SECURITY for row in receipts):
        return "blocked","security"
    if result.error in _BUDGET:
        return "failed","budget"
    if result.error in _PROVIDER:
        return "failed","provider"
    if result.error=="invalid_response":
        return "failed","provider_protocol"
    if result.error=="internal_error" or workflow and workflow.get("classification")=="system":
        return "failed","system"
    if result.error=="no_progress":
        return "failed","loop"
    if result.answer_errors and not result.answer:
        err=result.answer_errors[-1]
        if err in ("unknown_evidence","chart_source_mismatch","claim_not_declared"):
            return "failed","evidence_blocked"
        if err=="claim_mismatch":
            return "failed","unsupported_claim_blocked"
        return "failed","json_contract_blocked"
    order=(("legal_tools","parameters"),("targeted_clarification","business_contract"),
           ("no_irrelevant_tools","tool_selection"),("scope","evidence"),("chart","chart"),
           ("verified_total","value_or_unit"),("average","value_or_denominator"),("ranking","ranking"),
           ("local_workflow","system"))
    return "failed",next((label for key,label in order if checks.get(key) is False),"partial_or_incomplete"
                         if result.status=="partial" or result.answer else "task_understanding")
