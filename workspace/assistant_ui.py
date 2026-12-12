"""The local chat tab. Only the session owning a completed task may render it."""

import json
import os
from urllib.parse import urlsplit
from uuid import uuid4

import streamlit as st

from workspace.agent.demo import DemoProvider
from workspace.agent.policy import DataPolicy, PILOT_QUESTIONS, PolicyError
from workspace.agent.provider import OpenAICompatibleProvider, ProviderFailure, Settings
from workspace.agent.runner import Budget, Outcome, PILOT_BUDGET
from workspace.session import DatasetContext
from workspace.tool_ui import _rows
from workspace.tools.charts import build_figure
from workspace.workflow_storage import WorkflowStore
from workspace.workflow_ui import render_save

_CHANNEL_DEMO = "本周按渠道统计已支付金额并画柱状图"

_ERRORS = {
    "external_not_approved": "联网模式只接受已批准的合成数据与固定抽测问题。",
    "real_disabled": "联网抽测尚未启用。",
    "provider_configuration": "模型名称或 HTTPS 地址配置无效。",
    "missing_key": "联网抽测需要通过环境提供 API Key。",
    "authentication_failed": "模型服务认证或授权失败。",
    "model_timeout": "模型请求超时。",
    "task_timeout": "本次任务已超过时间预算。",
    "provider_usage_limit": "Provider 报告的 Token 使用已超出本次预算。",
    "invalid_response": "模型回复未通过协议校验，可能包含截断或格式错误。已完成的本地工具结果仍可查看。",
    "answer_unverified": "最终回答经修正仍未通过证据校验。请查看可复核的本地计算。",
    "no_progress": "多轮工具请求没有产生新证据。",
    "model_budget": "已达到模型请求上限。",
    "tool_budget": "已达到工具调用上限。",
    "token_budget": "已达到 Token 预算。",
    "cancelled": "本次任务已取消。",
    "invalid_question": "请填写 1–1,000 字符的问题。",
}
_STATUS = {"completed": "已完成", "needs_clarification": "需要澄清", "partial": "部分完成",
           "failed": "失败", "cancelled": "已取消"}


def _message(code: str) -> str:
    return _ERRORS.get(code, "本次任务未能完成。请查看运行与工具记录。")


def _publish(result: Outcome) -> None:
    with st.chat_message("assistant"):
        st.subheader(_STATUS[result.status])
        stats = result.stats
        st.caption(f"{result.provider} · {stats.elapsed_ms:,} ms · 模型请求 {stats.requests} · 工具调用 {stats.tools} · 重试 {stats.retries}")
        if result.retry_of:
            st.caption(f"重试关联 · {result.retry_of[:12]}")
        if result.error:
            st.warning(_message(result.error))
        answer = result.answer
        if answer is not None:
            st.text(answer.summary)
            if answer.clarification:
                st.info(answer.clarification)
            if answer.facts:
                primary, *other = answer.facts
                st.metric(primary.label, f"{primary.display} {primary.unit or ''}".strip(), border=True)
                if other:
                    st.dataframe([{"指标": fact.label, "结果": fact.display, "单位": fact.unit or "—"}
                                  for fact in other], hide_index=True)
                with st.expander("已验证事实与证据来源"):
                    for fact in answer.facts:
                        details = "、".join(f"{start} 至 {end}（不含）" for start, end in fact.windows)
                        st.text(f"{fact.label} · {fact.evidence_id}" + (f" · {details}" if details else ""))
            for item in answer.limitations:
                st.caption(item)
            for record in answer.charts:
                st.plotly_chart(build_figure(record.output.chart), width="stretch", key=f"agentchart:{result.task_id}:{record.evidence_id}")
                for note in record.output.notes:
                    st.caption(note)
        else:
            verified = [trace.result for trace in result.trace if trace.result is not None
                        and trace.result.status in ("ok", "empty") and trace.result.output is not None]
            if verified:
                st.info("以下为已执行的局部计算。Agent 未提交通过校验的完整回答。")
                for index, record in enumerate(verified):
                    output = record.output
                    if output.chart:
                        st.plotly_chart(build_figure(output.chart), width="stretch",
                                        key=f"agent-fallback:{result.task_id}:{index}")
                    elif output.table is not None and output.table.rows:
                        st.dataframe(_rows(output.table, output.group_fields), hide_index=True, width="stretch")
        if result.trace:
            with st.expander(f"实际工具调用 · {len(result.trace)} 次"):
                for index, trace in enumerate(result.trace, 1):
                    local = trace.result
                    flag = trace.error or (local.status if local else "error")
                    st.text(f"{index}. {trace.name} · {flag}")
                    if local is not None:
                        if local.output is not None and local.output.table is not None and local.output.table.rows:
                            st.dataframe(_rows(local.output.table, local.output.group_fields), hide_index=True, width="stretch")
                        with st.expander(f"参数与证据 {local.evidence_id[3:15]}"):
                            st.code(json.dumps(local.evidence(), ensure_ascii=False, indent=2, allow_nan=False), language="json")
        with st.expander("调用预算记录"):
            st.text(f"输入 Token 预留 {stats.reserved_input_tokens:,} · 输出 Token 预留 {stats.reserved_output_tokens:,}")
            st.text(f"Provider 报告输入 {stats.reported_input_tokens:,} · 输出 {stats.reported_output_tokens:,}")


def _start(ctx: DatasetContext, question: str, external: bool, consent: bool) -> None:
    policy = DataPolicy(ctx.data, ctx.contract_report, external, consent)
    if external:
        policy.question(question, ())
        settings = Settings.from_environment()
        factory = lambda: OpenAICompatibleProvider(settings)
    else:
        factory = DemoProvider
    ctx.assistant.start(uuid4().hex, policy, ctx.context_id, question, factory, PILOT_BUDGET if external else Budget())


def render_assistant(ctx: DatasetContext, workflows: WorkflowStore) -> None:
    state = ctx.assistant
    dataset_id = ctx.data.identity.dataset_id
    st.subheader("分析助手")
    st.caption(f"当前数据集 · {ctx.filename} · {dataset_id[:12]}")
    try:
        state.collect(dataset_id, ctx.context_id)
    except (PolicyError, ProviderFailure) as error:
        st.error(_message(str(error)))
    except Exception:
        st.error(_message("internal_error"))
    for question, result in state.turns:
        with st.chat_message("user"):
            st.text(question)
        _publish(result)
        render_save(ctx, result, workflows)

    if state.job is not None:
        @st.fragment(run_every=0.5)
        def running() -> None:
            job = state.job
            if job.future.done():
                st.rerun()
            st.info("分析运行中。完成后会显示实际工具调用和证据。")
            if st.button("取消当前任务", disabled=job.cancel.is_set()):
                state.cancel()

        running()
        return

    mode = st.radio("模型模式", ("Mock · 本地示例", "真实 Provider · 合成演示"), horizontal=True,
                    key=f"assistant-mode:{ctx.context_id}")
    try:
        if mode.startswith("Mock"):
            st.caption("Mock 用规则演示少量预设任务，工具会真实读取本机数据。开放式问题可能只得到澄清提示。")
            if st.button("运行渠道金额示例", type="primary", disabled=not ctx.contract_report or bool(ctx.contract_report.issues),
                         help="先在周报合同确认期间、字段与金额单位。"):
                _start(ctx, _CHANNEL_DEMO, False, False)
                st.rerun()
            question = st.chat_input("试问「这份表有多少行」", max_chars=1000, key=f"assistant-question:{ctx.context_id}")
            if question:
                _start(ctx, question, False, False)
                st.rerun()
        else:
            st.info("已批准的合成样例与固定问题可用于真实演示。自有 CSV 和自由问题使用本地工具。历史真实回执可在评测中心只读查看。")
            if os.getenv("AGENT_REAL_ENABLED") != "1":
                st.caption("当前为离线设置。合成演示需要显式启用并配置服务商密钥。")
                return
            settings = Settings.from_environment()
            policy = DataPolicy(ctx.data, ctx.contract_report, external=True)
            if not policy.synthetic:
                st.warning("先载入批准的 W1 或 W2 合成验收文件。")
                return
            try:
                host = urlsplit(settings.base_url).hostname
            except ValueError:
                host = None
            st.text(f"目标服务 · {host or '无效地址'} · {settings.model}")
            st.info("会发送所选固定问题、合成字段别名与类型、已确认期间及有界聚合事实。原始 CSV、行级值、订单 ID 和对话历史留在本机。请求可能计费。")
            pilot = st.selectbox("固定抽测问题", list(PILOT_QUESTIONS), format_func=PILOT_QUESTIONS.__getitem__)
            consent = st.checkbox("我授权本次固定合成问题和上述信息发送到当前 Provider。",
                                  key=f"pilot-consent:{ctx.context_id}:{pilot}")
            if st.button("执行联网抽测", disabled=not consent):
                _start(ctx, PILOT_QUESTIONS[pilot], True, consent)
                st.rerun()
    except (PolicyError, ProviderFailure) as error:
        st.error(_message(str(error)))
