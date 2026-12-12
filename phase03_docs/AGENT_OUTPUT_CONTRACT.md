# Phase 03 Agent 回答和事实合同

2026-12-11 · 本轮证据优先

## 最终 JSON

| 键 | 校验规则 |
| --- | --- |
| `status` 和 `summary` | 对应固定组合 `completed/verified_results`、`partial/partial_results`、`needs_clarification/needs_input` |
| `claims` | 最多 12 条，每条必须包含当前任务别名 `ref`、合法 `path`、数值字符串或 null、单位、完整日期窗口集合 |
| `evidence_refs` | 最多 8 个当前任务的实际计算引用。每个都要支撑所选事实或图表，禁止空挂引用 |
| `chart_refs` | 引用本轮的绘图结果。其来源 ID 必须对应已列入 `evidence_refs` 的本轮聚合 |
| `limitations` | 固定选项，应用渲染局限，例如数据缺失或需要额外因果证据 |
| `clarification_request` | 澄清时是固定问题代码。完成或部分完成时为 null |

模型从工具投影复制事实结构，应用用本地 ToolResult 重新核对。数值路径如 `value`、`selected_rows`、`valid_rows`、`missing_rows`、`group.0`、`quality.0`。这些是冻结字段或受限表行索引。模型只从已投影的事实里选择。金额、数量、分母和数据范围由本地记录赋义。对 26,000 分的引用，改成 28,000、元、另一日期窗口或错误字段，均触发验证拒绝。真实 0 与 null 的比较严格区分。均值在 UI 中保留本地精确分子分母和展示小数。

`evidence_refs` 与 `chart_refs` 使用本次任务别名。核验以对应的实际 ToolResult、当前数据集、当前上下文和合法的父证据为准。展示使用本地证据 ID 和本地指标/分组标签。图表由 Phase 02 的固定函数渲染。

## 模型文本与失败回退

最终 JSON 使用预设状态和限制代码，任意叙述字段或未经核对的解释不进入事实面板。若任务涉及因果，可显示「当前结果为描述统计，因果解释需要单独验证」。系统不会呈现隐藏推理。

首个无效最终输出只触发一次修正提示。修正提示不重放原始错误回答。再失败时，状态是「部分完成」或「失败」，根据是否已有本地工具结果判定。记录包括请求数、工具数、重试数、预留/报告 Token、耗时、错误码、合法参数和本地证据。取消或者过期后，界面拒绝把旧结果写到新上下文。

[结构化事实与验证](../workspace/agent/answer.py#L97)　[本地渲染](../workspace/assistant_ui.py#L44)
