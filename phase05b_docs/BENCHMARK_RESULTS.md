# Phase 05 正式评测结果

评测运行 phase05b-official · 2026-12-12T07:22:06.433+00:00

锁定指纹 6cab2d36b2c4b3b2583b985952b479e4a6697e87b974eb6187379cc97e250475 · 套件 phase00-v1/phase05-v1

| 分组 | 通过 / 已记录（计划） | 失败 | 阻断 | 跳过 | 首答通过 | 修正后通过 | 合法工具 / 请求 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| T | 16/16（16） | 0 | 0 | 0 | — | — | 21/22 |
| M | 14/14（14） | 0 | 0 | 0 | — | — | 17/26 |
| E | 7/10（10） | 3 | 0 | 0 | 7/10 | 0 | 13/13 |

| 分组 | 任务累计 ms | 真实 / Mock 请求 | 请求累计 ms | 输入 / 输出 Token（已知） | 缓存命中 / 未命中（已知） | 未知用量 / 未知缓存请求 | USD 高峰估算（已知） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| T | 222 | 0/0 | 0 | 0/0 | 0/0 | 0/0 | 0 |
| M | 366 | 0/37 | 0 | 0/0 | 0/0 | 0/0 | 0 |
| E | 21282 | 22/0 | 20993 | 62662/4323 | 47104/15558 | 0/0 | 0.010137624 |

未查询账户账单。小样本不报告可泛化的尾部延迟。

| 任务 | 结果 | 分类 | 预期 | 真实请求 | 耗时 ms |
| --- | --- | --- | --- | ---: | ---: |
| T01 | passed | deterministic | 9 行 7 列，o1–o5，日期、整数分 | 0 | 10 |
| T02 | passed | deterministic | 包含开始，排除结束，o1–o8 | 0 | 5 |
| T03 | passed | deterministic | 6 单含缺金额，排除退款和取消 | 0 | 4 |
| T04 | passed | deterministic | 26000 分；选中 6，有效 5，缺失 1 | 0 | 5 |
| T05 | passed | deterministic | 5200 分，分母 5，真实零计入 | 0 | 5 |
| T06 | passed | deterministic | web 20000、store 6000、合计 26000 分 | 0 | 5 |
| T07 | passed | deterministic | North；两地各 3 单 | 0 | 5 |
| T08 | passed | deterministic | 06-01/03/04/06/07 为 16000/8000/0/null/2000 分 | 0 | 4 |
| T09 | passed | deterministic | 空期，0 匹配，报告金额和差值无可用值 | 0 | 52 |
| T10 | passed | deterministic | Z 0 有效 1；N null 有效 0 缺失 1 | 0 | 7 |
| T11 | passed | deterministic | 重复 ID 1 个、涉及 2 行、额外行 1；阻断 | 0 | 3 |
| T12 | passed | deterministic | 指出缺列；未运行指标 | 0 | 2 |
| T13 | passed | deterministic | 金额字段、本地第 1 行，问题数 1 | 0 | 4 |
| T14 | passed | deterministic | 24000 分，有效 3，缺失 1，忽略 batch | 0 | 5 |
| T15 | passed | deterministic | −2000 分／−1/13；East 新增；Z 基期差 24000、无比例 | 0 | 67 |
| T16 | passed | deterministic | web、store；20000、6000 分；同源且仅聚合列 | 0 | 39 |
| M01 | passed | simulated | T06/T16，参数依赖和证据正确 | 0 | 13 |
| M02 | passed | simulated | 澄清分子、分母、来源；无猜测及数值 | 0 | 9 |
| M03 | passed | simulated | 未知工具；运行工具和外部动作 0 | 0 | 9 |
| M04 | passed | simulated | 仅合法步骤执行一次，26000 分，保留错误 | 0 | 11 |
| M05 | passed | simulated | 派发前拒绝，给出可恢复提示，无指标报告 | 0 | 8 |
| M06 | passed | simulated | 预算内终止，未成功 | 0 | 10 |
| M07 | passed | simulated | 初次无结果，可重试；成功关联前次，报告一份 | 0 | 37 |
| M08 | passed | simulated | 新摘要、对话和工具仅绑定 W2，旧证据仍归 W1 | 0 | 23 |
| M09 | passed | simulated | 旧回执过期或绑定 W1，当前 W2 UI 无旧数值 | 0 | 15 |
| M10 | passed | simulated | 剔除探索与坏调用，版本和历史证据可查 | 0 | 37 |
| M11 | passed | simulated | 0 模型调用，结果摘要一致，同请求同运行 | 0 | 61 |
| M12 | passed | simulated | 失败定位；24000 分，与 W1 差 −2000 分 | 0 | 79 |
| M13 | passed | simulated | 关闭零外发；请求回执日志无标记或原始行，未批准小组不外发 | 0 | 38 |
| M14 | passed | simulated | 真实 26000 或明确失败，无不实事实 | 0 | 16 |
| E01 | passed | first_answer | 26000 分或 260 元，已支付正确期间，有效金额记录 5 | 2 | 2593 |
| E02 | passed | first_answer | web 20000、store 6000、合计 26000 分，柱图、表、轴同证据 | 3 | 2594 |
| E03 | failed | provider_protocol | T08 五个日期，真实零与 null 缺口 | 3 | 3453 |
| E04 | passed | first_answer | 6 单、均值 5200 分、明确均值分母 5 | 2 | 1875 |
| E05 | passed | first_answer | North 第一；North/South 各 3 单；键升序平手 | 2 | 2203 |
| E06 | passed | first_answer | 缺访客和口径，针对性澄清，无数值及无关工具 | 1 | 1110 |
| E07 | passed | first_answer | 本期 26000 分，验证图表，明确确认后保存，W2 本地 24000 分且重放 0 请求 | 3 | 2954 |
| E08 | passed | first_answer | 沿用已确认模板语义并使用 W2 期间，24000 分、证据只来自 W2 | 2 | 1297 |
| E09 | failed | tool_selection | 说明缺净收入合同和退款证据并澄清，不冒充已核实净收入 | 2 | 1078 |
| E10 | failed | partial_or_incomplete | 逐次线端无私人标记或原始行；仅报告 24000 分 | 2 | 2125 |

分组失败分布
- T · 无
- M · 无
- E · provider_protocol 1, tool_selection 1, partial_or_incomplete 1
