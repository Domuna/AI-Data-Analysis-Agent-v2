# 源码学习与面试导航

1. **数据边界。** 从导入组件跟到内容指纹、重复上传复用和活动上下文切换。练习说明同名文件为何不等同，以及一次失败如何保留旧数据。 [UI](../app.py) · [CSV](../workspace/csv_data.py) · [会话](../workspace/session.py)
2. **真实计算。** 实际跟随工具注册表的 JSON Schema、二次参数校验和计算。推导整数分与精确分数在金额求和、均值和变化率中的区别。 [注册](../workspace/tools/registry.py) · [派发](../workspace/tools/engine.py) · [计算](../workspace/tools/calculation.py) · [周报合同](../workspace/weekly_contract.py)
3. **Agent 工程。** 画出一次经过请求、工具调用、多轮回传、结构化验真和结束的时序。解释真实 Provider 与 Mock 的决策差异。 [循环](../workspace/agent/runner.py) · [Provider](../workspace/agent/provider.py) · [策略](../workspace/agent/policy.py) · [证据验证](../workspace/agent/answer.py)
4. **流程与存储。** 解释保存时的快照和运行时的步骤依赖为何在不同层。复现 W2 字段别名，观察新运行和新证据。 [工作流定义](../workspace/workflow.py) · [版本事务](../workspace/workflow_storage.py) · [预检与重放](../workspace/workflow_runtime.py) · [比较及报告](../workspace/workflow_report.py)
5. **评测与失败。** 阅读确定性基准和独立参考。解释 E03 的图表为什么可验证但任务失败，E10 为何隐私通过而成绩失败。 [任务](../workspace/evaluation/catalog.py) · [判分](../workspace/evaluation/judging.py) · [独立参考](../tests/reference_weekly.py) · [结果](../phase05b_docs/BENCHMARK_COMPARISON.md)
6. **发布工程。** 用干净目录及新虚拟环境装锁文件，查看数据及媒体的允许清单。面试中可演示无 Key 启动、两期重放、真实评测账本和已知限制。 [运行说明](../README.md) · [隐私边界](PRODUCT_BOUNDARIES.md) · [发布审计](PUBLICATION_AUDIT.md)
