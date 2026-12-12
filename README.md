# AI Data Analysis Agent 2.0

可复用、可验证的智能数据分析工作台。本机单用户可检查 CSV、核对分析结果，再把已验证的指标和计算步骤保存为流程，对下一批数据重放、比较并导出报告。

![实际界面录制：保存分析、预检、重放及期间比较。数据为人工合成](phase06_docs/media/WORKFLOW_PREVIEW.gif)

[产品界面与截图](phase06_docs/UI_DESIGN_AND_VALIDATION.md) · [79 秒演示](phase06_docs/media/AI_DATA_ANALYSIS_AGENT_2_DEMO.mp4) · [实际 Markdown 报告](phase06_docs/W2_BROWSER_REPORT.md)

## 可以做什么

- 本地导入 UTF-8 CSV，查看数据预览、字段类型、质量检查和全量描述统计。
- 使用受控工具分析和绘图，逐项核对金额、单位、日期窗口及图表对应的来源证据。
- 保存分析流程及版本。切换到兼容的新数据后，确认字段、单位和期间，再执行确定性重放。
- 比较两期总计、渠道分组变化和数据质量，导出可追溯的 Markdown。
- 在评测中心只读查看历史真实回执、两轮正式结果及失败分析。

## 快速开始

支持 Windows x64、CPython 3.12。安装时从 PyPI 获取锁定依赖。使用本地功能无需 API Key。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m scripts.check_environment
.\.venv\Scripts\python.exe -m streamlit run app.py
```

打开 [本机工作台](http://127.0.0.1:8501/)，快速载入 W1。按照周报合同确认一行一单、CNY 整数分、Asia/Shanghai 日历日期及 `2026-06-01` 至 `2026-06-08`（不含结束日）。在「分析助手」运行 Mock 渠道金额示例，核对后保存流程。载入 W2，在流程库确认 `2026-06-08` 至 `2026-06-15` 和字段映射，预检通过后重放并选择 W1 为基期。 [安装与运行细节](phase06_docs/LOCAL_SETUP.md)

## 技术架构

```text
Streamlit 工作区 → CSV 预检、类型与内容指纹
原生 Tool Calling → JSON Schema 与权限校验 → Pandas 受控工具
聚合结果 → 结构化事实校验、来源证据 → Plotly
已确认分析 → SQLite 流程及版本 → 本地确定性重放、对比与报告
```

模型只能提出已登记的工具名和结构化参数。应用核对工具范围、数据集及步骤依赖，计算在本机执行。最终业务输出须通过数值、单位、期间及来源证据校验。模型输出不作为程序代码执行。Mock 使用规则选择工具，适合预设示例。重放沿用已保存的工具参数与业务口径，模型调用为 0。 [Agent 架构](phase03_docs/AGENT_ARCHITECTURE.md) · [工具合同](phase02_docs/TOOL_REGISTRY.md) · [证据合同](phase02_docs/EVIDENCE_CONTRACT.md) · [工作流合同](phase04_docs/WORKFLOW_CONTRACT.md)

## 正式评测与已知限制

40 道固定合成任务分为 16 道确定性工具、14 道模拟模型与系统集成、10 道真实模型任务，分组计算成绩。两轮的题目与评分口径一致，运行版本和账本独立。

| 运行 | T 组 | M 组 | E 组 | E 组首答通过 |
| --- | ---: | ---: | ---: | ---: |
| Phase 05 首轮 | 16/16 | 14/14 | 7/10 | 6/10 |
| Phase 05B 回归 | 16/16 | 14/14 | 7/10 | 7/10 |

真实评测未达到 9/10 目标。回归中，E03 的局部统计和图表正确，最终回复截断。E09 澄清前多执行了一次无关聚合。E10 通过出站检查并得到正确金额，因最终状态为部分完成而失败。固定题目成绩适用于本套开发评测。评测页面只读加载历史账本。脱敏真实回复属于 AI 生成的历史记录，经证据校验，保留已测得的错误和失败。浏览及导出不会执行付费请求。 [两轮对照与失败分类](phase05b_docs/BENCHMARK_COMPARISON.md) · [评测合同](phase05_docs/EVALUATION_CONTRACT.md)

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m scripts.evaluate_agent run
```

## 数据隐私与联网边界

默认仅监听本机。原始 CSV 随会话使用，显式保留后才写入本机 SQLite。真实模型合成演示需要自备密钥、显式选择和确认，服务商可能收费。只发送已批准的固定合成问题、字段投影和必要汇总。用户自有 CSV、自由问题、原始行、订单 ID 和私人内容不进入此联网入口。单表预检上限为 25 MiB、100,000 行、50 列。 [产品与安全边界](phase06_docs/PRODUCT_BOUNDARIES.md)

## 项目贡献与许可

项目作者负责问题定义、产品取舍及阶段验收。新版实现、文档和验证过程包含 AI 辅助开发，具体实现可沿 [源码学习导航](phase06_docs/LEARNING_NAVIGATION.md) 核对。

**Copyright (c) 2026 Domuna。** Domuna 拥有且有权再许可的原创源码、技术文档、人工合成测试数据和原创示例报告采用 [MIT](LICENSE)。演示视频、GIF、封面及截图按展示范围提供。伴随评测的模型输出为 AI 生成，随包用于核查，未纳入项目 MIT。第三方依赖及内容沿用各自许可。 [适用范围](LICENSE_SCOPE.md) · [第三方及素材说明](THIRD_PARTY_NOTICES.md)
