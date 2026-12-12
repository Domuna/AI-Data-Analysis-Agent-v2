"""AI Data Analysis Agent 2.0 local Streamlit entry point."""

from dataclasses import asdict
from html import escape
from pathlib import Path
import sqlite3

import plotly.graph_objects as go
import streamlit as st

from workspace import storage
from workspace.assistant_ui import render_assistant
from workspace.csv_data import MAX_BYTES, CsvError, Dataset, ParseConfig, check_size
from workspace.evaluation_ui import render_lab
from workspace.session import DatasetContext, ImportAttempt, WorkspaceSession
from workspace.tool_ui import render_analysis
from workspace.weekly_contract import BUSINESS_TIMEZONE, FIELD_LABELS, validate_weekly_csv
from workspace.workflow_storage import WorkflowStore
from workspace.workflow_ui import render_library

_SESSION_KEY = "ai_data:workspace"
_DELIMITERS = {",": "逗号 (,)", ";": "分号 (;)", "\t": "制表符"}
_LOGICAL_TYPES = {
    "string_id": "字符串 ID", "date": "日历日期", "integer": "整数", "decimal": "小数",
    "boolean": "布尔", "text": "文本", "unknown": "未判定",
}
_ISSUES = {
    "missing_mapping": "请选择源字段。",
    "invalid_mapping": "字段映射格式无效。",
    "missing_column": "当前数据集缺少映射的列。",
    "duplicate_mapping": "每个逻辑字段需要映射到不同的源列。",
    "invalid_window": "请选择有效期间，结束日期必须晚于开始日期。",
    "source_unconfirmed": "请确认订单粒度及 CNY 分单位。",
    "invalid_id": "订单 ID 缺失或含首尾空白。",
    "duplicate_order_id": "订单 ID 已在前面的记录中出现。",
    "unknown_status": "订单状态必须是 paid、refunded 或 cancelled。",
    "invalid_amount": "金额必须是整数分或缺失。",
    "invalid_dimension": "渠道或地区缺失或含首尾空白。",
    "invalid_date": "日期必须是有效的 YYYY-MM-DD。",
}


def show_import_error(workspace: WorkspaceSession, attempt: ImportAttempt) -> None:
    st.error(f"最近导入失败。{attempt.error}")
    st.text(f"尝试导入 {attempt.filename}")
    if workspace.active is None:
        st.caption("当前没有有效的数据集。")
    else:
        ctx = workspace.active
        st.text(f"仍在使用 {ctx.filename} · {ctx.data.identity.dataset_id[:12]}")


def render_retention(workspace: WorkspaceSession, accepted_payload: bytes | None) -> None:
    with st.expander("本机保留的文件"):
        st.caption("显式保留会把原始 CSV 写入本机 SQLite。移除当前数据集与删除本机副本是独立操作。")
        store = storage.default_store()
        ctx = workspace.active
        try:
            if ctx is not None and accepted_payload is not None:
                confirmed = st.checkbox("将当前上传文件的原始字节保存在本机", key=f"retain:{ctx.context_id}")
                if st.button("保留原始 CSV", disabled=not confirmed):
                    store.retain(ctx.data, ctx.filename, accepted_payload)
                    st.success("已保存在本机。")

            records = store.list_retained()
            if not records:
                st.caption("暂无保留的 CSV。")
                return
            items = {record.dataset_id: record for record in records}
            selected = st.selectbox(
                "已保留的数据集", list(items), index=None,
                format_func=lambda item: f"{items[item].filename} · {item[:12]}",
            )
            if selected is None:
                return
            if st.button("载入所选数据集"):
                record = store.load(selected)
                attempt = workspace.import_csv(record.filename, record.payload, record.config)
                if attempt.error is None:
                    workspace.discard_upload_widget()
                    st.rerun()
                show_import_error(workspace, attempt)
            delete_confirmed = st.checkbox("确认删除所选的 SQLite 副本", key=f"delete:{selected}")
            if st.button("删除所选副本", disabled=not delete_confirmed):
                store.delete(selected)
                st.rerun()
        except storage.StorageError as error:
            st.error(str(error))
        except (OSError, sqlite3.Error, CsvError):
            st.error("无法访问本机保留区。请检查工作区的写入权限和可用空间。")


def render_sidebar(workspace: WorkspaceSession) -> None:
    with st.sidebar:
        st.header("数据集")
        delimiter = st.selectbox("CSV 分隔符", list(_DELIMITERS), format_func=_DELIMITERS.__getitem__)
        upload = st.file_uploader(
            "上传 UTF-8 CSV", type=["csv"], max_upload_size=MAX_BYTES // 1024**2,
            key=f"csv:{workspace.uploader_generation}",
        )
        st.caption("单文件最多 25 MiB、100,000 行、50 列。每个字段最多 8,192 字符。")
        accepted_payload = None
        if upload is not None:
            try:
                check_size(upload.size)
            except CsvError as error:
                workspace.reject_upload(upload.name, str(error))
            else:
                payload = upload.getvalue()
                attempt = workspace.import_csv(upload.name, payload, ParseConfig(delimiter=delimiter))
                if attempt.error is None:
                    accepted_payload = payload
        last_attempt = workspace.last_attempt
        if last_attempt is not None and last_attempt.error is not None:
            show_import_error(workspace, last_attempt)

        ctx = workspace.active
        if ctx is not None:
            identity = ctx.data.identity
            st.caption("当前使用")
            st.text(ctx.filename)
            st.text(f"{identity.dataset_id[:12]} · {identity.size_bytes:,} 字节")
            st.button("清空会话", on_click=workspace.clear_context, help="清除当前合同校验和表单，保留数据和全量摘要。")
            st.button("移除当前数据集", on_click=workspace.remove_dataset, help="释放工作区的当前数据和临时结果。")
            st.caption("上传框的 × 只清除已选择的文件。")
        render_retention(workspace, accepted_payload)
        with st.expander("合成周报样例"):
            for period in ("W1", "W2"):
                st.button(f"载入 {period} 合成示例", on_click=load_example, args=(workspace, period))


def load_example(workspace: WorkspaceSession, period: str) -> None:
    filename = f"{period.lower()}_orders.csv"
    source = Path(__file__).resolve().parent / "tests" / "fixtures" / filename
    workspace.import_csv(filename, source.read_bytes(), ParseConfig())
    workspace.discard_upload_widget()


def render_start(workspace: WorkspaceSession) -> None:
    with st.container(border=True):
        st.subheader("从一份 CSV 开始")
        st.write("先核对业务结果，再把计算步骤保存为流程。下次上传兼容数据，直接在本地重放、比较并下载报告。")
        left, right = st.columns([1, 2.1], gap="large")
        with left:
            st.button("快速载入 W1 合成样例", type="primary", on_click=load_example, args=(workspace, "W1"))
            st.caption("人工合成订单 · 试用无需 API Key")
        with right:
            st.markdown("**使用自己的 CSV**  \n通过左侧上传，立即查看字段、质量和全量统计。")
    st.subheader("走完一次周报")
    for column, (title, instruction) in zip(st.columns(3), (
        ("核对口径", "在「周报合同」确认一行一单及金额单位。W1 为 6 月 1 日至 8 日，结束日不计入。"),
        ("分析并保存", "在「分析助手」运行本地 Mock 的渠道金额示例，核对工具结果后保存流程。"),
        ("重放并比较", "载入 W2 后在「流程库」预检并重放，选择 W1 为基期并下载报告。"),
    ), strict=True):
        with column.container(border=True):
            st.markdown(f"**{title}**")
            st.caption(instruction)


def render_help() -> None:
    st.subheader("使用说明与隐私")
    rows = [
        ("本地确定性计算", "CSV、质量检查、聚合、流程重放和报告均在本机运行。"),
        ("Mock 模拟模型", "用少量规则演示 Tool Calling。支持界面给出的典型任务。"),
        ("真实模型合成演示", "需自备服务商密钥、启用联网并逐次确认。只接受批准的数据内容和固定问题，服务商可能收费。"),
        ("历史真实评测", "评测中心从本地归档读取真实回执，浏览和下载均无模型请求。"),
    ]
    for title, detail in rows:
        with st.container(border=True):
            st.markdown(f"**{title}**")
            st.write(detail)
    st.warning("当前版本不支持将自有 CSV 或自由问题发送给模型服务。")
    st.caption("原始 CSV 默认随会话使用。显式保留 CSV 与删除本机流程记录是独立操作。")


def render_quality(dataset: Dataset) -> None:
    rows = [{
        "字段": profile.name, "逻辑类型": _LOGICAL_TYPES[profile.logical_type], "推断角色": profile.role,
        "缺失": profile.missing, "类型问题": profile.invalid, "说明": profile.issue or "",
    } for profile in dataset.fields]
    st.caption("逻辑类型由值和部分常用字段名推断。源值按字符串或空值保存，合同校验单独执行。")
    st.dataframe(rows, hide_index=True, width="stretch")
    nonzero = [(i, profile) for i, profile in enumerate(dataset.fields, start=1) if profile.missing]
    if nonzero:
        shown = sorted(nonzero, key=lambda pair: (-pair[1].missing, pair[0]))[:15]
        figure = go.Figure(go.Bar(
            x=[f"字段 {position}" for position, _ in shown],
            y=[profile.missing for _, profile in shown],
            customdata=[escape(profile.name[:80]) for _, profile in shown],
            hovertemplate="%{customdata}<br>缺失 %{y} 条<extra></extra>",
        ))
        figure.update_layout(
            height=260, margin={"t": 8, "b": 8, "l": 8, "r": 8},
            yaxis_title="缺失记录", xaxis_title="按表头顺序编号",
        )
        st.plotly_chart(figure, config={"displayModeBar": False}, width="stretch")
        st.caption(f"图表展示缺失最多的 {len(shown)} 个字段，计数来自全量记录。")


def render_weekly_contract(workspace: WorkspaceSession, ctx: DatasetContext) -> None:
    st.caption(f"仅用于电商运营周报。按 {BUSINESS_TIMEZONE} 日历日期，期间含开始日、排除结束日。")
    columns = list(ctx.data.frame.columns)
    with st.form(f"contract:{ctx.context_id}"):
        slots = st.columns(2)
        mapping = {}
        for position, (field, label) in enumerate(FIELD_LABELS.items()):
            mapping[field] = slots[position % 2].selectbox(
                label, columns, index=columns.index(field) if field in columns else None,
                key=f"contract:{ctx.context_id}:{field}",
            )
        start = slots[0].date_input("期间开始", value=None, key=f"from:{ctx.context_id}")
        end = slots[1].date_input("期间结束（不含）", value=None, key=f"to:{ctx.context_id}")
        source_confirmed = st.checkbox("我确认源数据一行一单，金额单位为 CNY 分。")
        submitted = st.form_submit_button("校验周报合同")

    if submitted:
        report = validate_weekly_csv(ctx.data, mapping, start, end, source_confirmed)
        workspace.set_contract_report(ctx.context_id, report)
    report = ctx.contract_report
    if report is None:
        return
    if report.issues:
        st.warning("合同校验未通过。下表中的位置按数据记录计数，表头不计入。")
        st.dataframe([{
            "字段": FIELD_LABELS.get(issue.field, "设置"),
            "问题": _ISSUES[issue.code],
            "数量": issue.count,
            "示例位置": "、".join(map(str, issue.examples)),
        } for issue in report.issues], hide_index=True, width="stretch")
        return
    st.success(f"合同 v{report.version} 校验通过 · {report.start} 至 {report.end}（不含）")
    totals = st.columns(3)
    totals[0].metric("期间订单", report.period_rows)
    totals[1].metric("期间已支付订单", report.paid_rows)
    totals[2].metric("已支付金额缺失", report.paid_missing_amount)
    if report.period_rows == 0:
        st.info("所选期间没有记录。")


def render_active(workspace: WorkspaceSession, ctx: DatasetContext, workflows: WorkflowStore) -> None:
    dataset = ctx.data
    st.subheader("当前数据集")
    st.text(ctx.filename)
    st.caption(f"数据集 {dataset.identity.dataset_id[:12]} · {dataset.identity.size_bytes:,} 字节")
    with st.expander("查看内容指纹与解析配置"):
        st.code(dataset.identity.dataset_id, language=None)
        st.code(dataset.identity.content_sha256, language=None)
        st.json(asdict(dataset.identity.config), expanded=True)
    for slot, (label, value) in zip(st.columns(4), (
        ("记录", len(dataset.frame)), ("字段", len(dataset.fields)),
        ("缺失单元格", sum(profile.missing for profile in dataset.fields)),
        ("重复记录", dataset.duplicate_rows),
    ), strict=True):
        slot.metric(label, f"{value:,}", border=True)

    preview, quality, stats, contract, analysis, assistant = st.tabs(
        ("数据预览", "字段与质量", "全量描述统计", "周报合同", "本地分析", "分析助手")
    )
    with preview:
        st.caption("显示文件顺序的前 10 条记录。字段与质量统计使用全量记录。")
        st.dataframe(dataset.frame.head(10), hide_index=True, width="stretch")
    with quality:
        render_quality(dataset)
    with stats:
        st.caption("统计基于全量有效数值，缺失值排除。标准差采用样本标准差。金额合同另外按整数分校验。")
        if dataset.numeric:
            summary = [{
                "字段": item.field, "有效数": item.count, "均值": item.mean, "标准差": item.std,
                "最小": item.min, "25%": item.q25, "中位数": item.median,
                "75%": item.q75, "最大": item.max,
            } for item in dataset.numeric]
            st.dataframe(summary, hide_index=True, width="stretch")
            if any(item.incomplete for item in dataset.numeric):
                st.warning("部分统计超出浮点可表示范围，保留为空。")
        else:
            st.info("当前数据集中没有可计算描述统计的数值字段。")
    with contract:
        render_weekly_contract(workspace, ctx)
    with analysis:
        render_analysis(ctx)
    with assistant:
        render_assistant(ctx, workflows)


def main() -> None:
    st.set_page_config(page_title="AI Data Analysis Agent 2.0", page_icon="📊", layout="wide")
    st.title("AI Data Analysis Agent 2.0")
    st.caption("可复用、可验证的智能数据分析工作台 · 本机单用户")
    if _SESSION_KEY not in st.session_state:
        st.session_state[_SESSION_KEY] = WorkspaceSession()
    workspace = st.session_state[_SESSION_KEY]
    render_sidebar(workspace)
    workflows = WorkflowStore(storage.default_store())
    data_tab, workflows_tab, lab_tab, help_tab = st.tabs(
        ("数据工作区", "流程库", "Agent Evaluation Lab", "使用说明"), key="workspace-view", on_change="rerun")
    with data_tab:
        if workspace.active is None:
            st.info("从侧栏上传 CSV，查看原始字段、数据质量和全量描述统计。")
            render_start(workspace)
        else:
            render_active(workspace, workspace.active, workflows)
    with workflows_tab:
        render_library(workspace.active, workflows)
    if lab_tab.open:
        with lab_tab:
            render_lab()
    if help_tab.open:
        with help_tab:
            render_help()


if __name__ == "__main__":
    main()
