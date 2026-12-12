# Phase 03 Provider 合同

2026-12-11 · 异步 Chat Completions 适配

`Provider.complete(messages, tools, timeout, max_tokens)` 返回 `Reply`，含最终文本或结构化调用，以及 Provider 可用的用量统计。调用含唯一 `id`、版本化函数名和 JSON 参数字符串。每个响应只接受一个 choice。段长截断、内容过滤、非 function 工具或意外 finish_reason 被视为协议失败。模型工具消息后只发送带同一 `tool_call_id` 的受控回执。执行层会验证重复 ID、批次数及参数格式。 [适配器源码](../workspace/agent/provider.py#L94)　[DeepSeek 工具调用](https://api-docs.deepseek.com/guides/tool_calls/)

## 模式与配置

| 模式 | 行为 |
| --- | --- |
| DemoProvider | 规则驱动的本地演示，生成原生格式调用、读取真实本地工具结果并生成最终 JSON。用于无密钥 UI |
| ScriptedProvider | 程序化响应、错误与回调，用于精确验证多工具协议和预算 |
| OpenAICompatibleProvider | SDK 2.38.0，HTTPX 0.28.1。Chat Completions、`tool_choice=auto`、JSON object 输出，关闭 SDK 额外重试、重定向与环境代理。DeepSeek 默认配置显式使用 non-thinking |

真实模式要求可信进程环境配置 `AGENT_REAL_ENABLED=1`，并选择模式、固定问题及本次外传授权。模型由 `AGENT_MODEL` 选择，地址由 `AGENT_BASE_URL` 配置，校验 HTTPS、端口与安全路径，凭据来自 `AGENT_API_KEY`。工作区默认不读取旧 `.env`。本阶段 API Key 保持为空的示例。真实 SDK 按需导入与构建，日志压到 WARNING，适配错误只发布固定错误码。环境锁为 Windows x64/CPython 3.12 的 49 个带哈希 wheel。 [配置与输运代码](../workspace/agent/provider.py#L67)　[环境锁](../requirements.txt)

## 模型可见的范围

- 真实模式只接受 W1/W2 原始字节的指定 SHA-256（含已知 LF/CRLF 两种版本）、默认解析配置和 E01/E02/E06 固定问题。模型只会收到公开语义白名单字段及类型、合成行数、确认标识、批准期间，以及最多 8 组的必要结果投影。未确认、非批准日期的周报合同不给模型使用。
- 演示也走同样的工具结果投影。非合成文件的非 ID 字段用 `f1` 等别名，分组用不透明标签，模型参数中不允许未知文本类别。未在问题明确给出或未在合同确认的日期窗口拒绝执行。模型看不到原始行、文件路径、行预览、订单 ID 或完整 ToolResult。真实模式也不转发任意输入文本和历史。
- 实际 ToolResult 和可核对标签只在本地 UI 证据中展示。模型回执只含必要事实及错码。参数遇到失败时回送空的参数副本及限制后的错误回执。原生协议 ID 从模型回复提取，经边界校验用于消息配对。数据内容不进入系统指令。

输入 Token 预留使用消息和工具定义 UTF-8 字节加协议余量的保守估计。已报告用量也参与后续限流，输出由 API 的 `max_tokens` 限制。API 网关实际计费以其返回为准。 [数据策略源码](../workspace/agent/policy.py#L36)　[数据投影](../workspace/agent/answer.py#L133)
