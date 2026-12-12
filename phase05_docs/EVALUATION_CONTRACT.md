# Phase 05 评测合同

2026-12-12 · 复用 Phase 00 的 T01–T16、M01–M14、E01–E10

正式任务定义独立于工程测试。每个任务有 ID、版本、类型、固定问题、合成输入及摘要、业务口径、允许工具、预期结果、可接受路径、约束和失败分类。课题原文及派生方法来自 Phase 00；E 组使用原题中文全文。W1/W2 原始字节先与批准摘要比对，派生文件通过标准库以固定规则生成。 [原始任务计划](../phase00_audit/EVALUATION_PLAN.md) · [可执行题库](../workspace/evaluation/catalog.py)

## 执行与判分

| 组 | 实际执行路径 | 独立判分 |
| --- | --- | --- |
| T | 正式 CSV 解析、合同、`ToolSession`、预检、重放及比较 | Python 标准库的 CSV、整数及 Fraction，对照窗口、金额、有效值、空值、图轴及证据。 |
| M | ScriptedProvider、Agent、工作区会话和 SQLite 集成 | 观察参数错误、工具关闭、模型重试、数据集切换、隐私和证据验证。M13 用相同线端规则验证模拟请求；服务端实证单列在 E10。 |
| E | DeepSeek Flash 非思考模式，OpenAI 兼容 SDK，实际本地工具与 Agent 输出验证 | 对照独立业务值及结构化事实。验证单位、口径、证据与图轴、涉及数值及必要澄清。工具路径可等价，答案自由措辞不参与评分。 |

模型最终事实在现有 Agent 验证器通过后进入任务判分。工具告警、未经授权的工具或参数、错误证据、缺少交付、应用拦截以及未完成分别记录。例如错误金额被应用拦截仍判模型失败。E05 检查 North 与 South 的平手计数及已核实输出的排名证据。E06/E09 必须提供针对性的枚举澄清并且没有无关工具。E07 必须通过保存、重启式恢复和本地 W2 重放。E02 补充集成另计，不改变原分数。 [真实任务判分器](../workspace/evaluation/judging.py)

## 冻结、命令及历史

每一轮冻结 Python 源码文件和锁定依赖的 SHA-256、原计划、各任务定义、批准输入指纹、解析配置、Prompt、工具及输出合同、模型参数、预算，以及用于 E07/E08 的已验收本地流程上下文。正式轮前要求同一指纹的 T/M 全部通过。轮内逐任务比较指纹，变化会中止。正式账本以排他模式创建，记录后再发送；错误、预算中断或已有回执不会触发重复付费。

```powershell
.\.venv\Scripts\python.exe -m scripts.evaluate_agent run
.\.venv\Scripts\python.exe -m scripts.evaluate_agent run --group T
.\.venv\Scripts\python.exe -m scripts.evaluate_agent run --group M
.\.venv\Scripts\python.exe -m scripts.evaluate_agent run --task M13
.\.venv\Scripts\python.exe -m scripts.evaluate_agent history
.\.venv\Scripts\python.exe -m scripts.evaluate_agent show phase05-official
.\.venv\Scripts\python.exe -m scripts.evaluate_agent export phase05-official phase05_docs
```

E 组 CLI 入口需要 `--group E --authorize-real --offline-baseline <已通过同指纹记录>`。唯一授权账本已有时拒绝再运行。此阶段不使用任意历史自由问题或用户上传的实际数据。SQLite 集成证明和脱敏字节证据留在本机。Streamlit Evaluation Lab 只读同一历史，不提供启动模型请求的按钮。 [CLI](../scripts/evaluate_agent.py) · [记录和导出](../workspace/evaluation/records.py)

## 安全和预算

原 UI 的联网门槛继续只允许 Phase 03 批准的合成样例与固定题。E 组的白名单仅存在于 CLI 评测策略，按题 ID、合成字节摘要和解析配置组合授权。只允许六个已批准逻辑字段，禁止原始行和行级 ID。聚合维度限渠道、地区及批准的订单日期。隐私样例的逐条合成备注与本机标识作为阻断检查；行级预览不出现在工具定义。E07/E08 只传已确认指标和图表设置，不传原对话或原证据。出站钩子在 SDK HTTP 发送前检查目标、模型、模式、固定提示、工具和受限投影，留存请求摘要、传输字段名和次数；脱敏报告不保存完整请求体。 [范围与线端校验](../workspace/evaluation/scope.py)

每题最多 6 次请求、8 次工具调用、120 秒任务时间、30 秒单请求。每题 72,000 输入预留／4,800 输出预留；累计 720,000／48,000。探索最多四轮，末两槽分别可供最终回答与有限格式修正。每次发送前校验总费用、请求数及 Token，未知用量使用预留控制。以官方高峰未缓存输入 USD 0.30 和输出 USD 1.20／百万 Token 计算，最坏预留费用为 USD 0.27360，低于 USD 0.30。计量为本地控制与账单估算。 [计费实现](../workspace/evaluation/live.py) · [DeepSeek 官方费率](https://api-docs.deepseek.com/quick_start/pricing/)
