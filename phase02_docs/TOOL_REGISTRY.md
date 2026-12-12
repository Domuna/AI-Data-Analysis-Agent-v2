# Phase 02 工具注册表

2026-12-11 · 受控工具版本 v1 · 现有本地 CSV 工作区

所有工具共享 `ToolSession.execute(ToolRequest(...), contract=...)`。请求带当前 `dataset_id`、`context_id` 和登记的工具名/版本。派发器依次检查登记项、允许列表、数据集与上下文、工作区容量、JSON 参数预算、Draft 2020-12 Schema、证据引用，以及字段和业务语义，然后调用固定函数。新旧页面均可照常上传和预览单个 CSV。 [统一派发器](../workspace/tools/engine.py#L91)

## 七项工具及输入输出

| 工具及版本 | 参数合同 | 输入与返回 |
| --- | --- | --- |
| `inspect_schema@1` | 可选 `fields`，至多 50 个互异字段。可选 `preview_rows` 0–5，默认 0 | 当前数据集 → 类型及角色表、可选源序预览 |
| `data_quality@1` | 可选 `fields`，以及 `unique_field` 一列 | 当前数据集 → 每字段缺失、类型问题、全表完全重复行。查重时还给重复值数、首次之后的额外行数、含重复值的记录数，排除空键 |
| `filter_rows@1` | 可选 `conditions`（最多 6 个，按给定顺序 AND）、`date_window`、`source_ref`、`preview_fields`（至多 8 个）、`preview_rows`（1–20，指定列时默认 5） | 当前数据集或已有选择 → 匹配行计数、可选预览、能够被后续工具引用的内部选择。完整选择用位值字节存储 |
| `aggregate@1` | `operation` 必填。按操作选 `field` 和 `numeric_type`。可选 `source_ref`、`group_by`（至多 2 个互异字段）、`sort`、`top_k`（1–50） | 当前数据集或已有选择 → 标量或分组表。分组后仍输出独立全量结果 |
| `daily_series@1` | `operation` 和 `date_field` 必填，其余聚合字段和 `source_ref` 与通用聚合相同 | 当前数据集或已有选择 → 按观测日期升序的日表。缺少日期的行排除并单计 |
| `weekly_metric@1` | `metric` 为 `paid_order_count`、`paid_amount_sum` 或 `paid_amount_mean`。可用 `group_by`（逻辑字段 `channel`、`region`），及分组时的 `sort`、`top_k`。或用 `by_day: true` | 当前数据集和已确认的周报合同 → 标量、分组表或日表。版本、期间、源字段和单位均来自已通过的合同 |
| `plot_result@1` | `source_ref` 和 `kind` 必填。类型为 `bar`、`line` 或 `dot`，折线仅接受日表。可选 `point_limit` 1–50，默认 20 | 同上下文分组表或日表 → 有界的 `ChartSpec`，包含源证据、全量结果、实际展示点与分组总数 |

[登记项与 JSON Schema 源码](../workspace/tools/registry.py)　[结果类型](EVIDENCE_CONTRACT.md)

## 通用计算约定

- **筛选**　`eq`、`ne` 比较原始字符串，字段缺失时两者均不匹配。 `in` 接受 1–20 个原始字符串。 `is_null`、`not_null` 只检查缺失。 `gt`、`gte`、`lt`、`lte` 需要字符串阈值和显式 `numeric_type`。字符串值始终作为数据比较。日期窗口为 `{field, start, end}`，使用有效的 `YYYY-MM-DD` 和 `[start, end)`。先检查日期窗口，再按顺序应用条件。窗口内所需的类型错误作为结构化失败返回。
- **聚合**　操作为 `count`、`count_distinct`、`sum`、`mean`、`min`、`max`。`count` 留空字段时计所选行，指定字段时计非空值。`count_distinct` 按原值去重并忽略缺失，保留字符串大小写和前导零。数值操作必须显式给出字段与类型。`integer` 读取单值有符号 64 位整数后，用 Python 整数求和。`decimal` 使用普通十进制文本，最多 30 位整数和 12 位小数。以固定 12 位比例存整数进行精确运算。遇到非法非空值会失败并报告本地记录位置。
- **精度和空值**　整数类求和与极值用精确整数返回。非整数十进制结果和均值保留明确分子、分母与 6 位小数展示值，采用 half-even 舍入。整数均值的分母是有效值个数。小数均值的分母含固定比例，可同时由计数字段复核有效值。空选择是 `empty`，数值无结果，计数为 0。非空的全缺失数值为 `ok`，值为 null、有效 0。真实零是 0，仍计入有效值。
- **排序与范围**　最多 200 个普通分组、366 个观测日期，每个分组值限 256 字符。超限请求直接以错误结束。默认 `key_asc` 按 Unicode 分组键升序，空键独立且最后。`value_desc` / `value_asc` 依据精确数比较，平手用同一分组键规则，null 指标最后。Top K 只在全量计算完成后切表，独立全量值、计数和分组总数不变。按日顺序固定，未观测到的日期不补零。
- **资源边界**　沿用 25 MiB、100,000 行、50 列。参数最大深度 8、最多 400 个节点、32,768 字符总预算。预览单元格最多展示 160 字符，并用省略号标识。输出可追溯至完整选择，工具预览与聚合独立。没有将源字段名称解释为业务口径的路径。

## 后续 Tool Calling 接口

`native_tool_definitions(allowed=None)` 导出独立的原生 Tool Calling 函数描述，例如 `aggregate_v1`，带说明及同一份 JSON Schema。返回的 Schema 可独立序列化。从业务调用方封装受信 `ToolRequest` 和上下文，显式传给同一派发器。周报时期和单位由用户已确认的合同提供。当前只有本地界面及测试使用这些工具定义。 [定义导出](../workspace/tools/engine.py#L64)
