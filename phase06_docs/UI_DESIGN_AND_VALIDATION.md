# 界面设计与实际浏览器验收

2026-12-12 · Windows x64 · Streamlit 1.68 · 内置 Chromium 浏览器

改版前先核对上传与保留、数据预览与质量、合同及本地分析、分析助手、流程保存和重放、评测详情。发现首次进入只有上传提示、工作流操作挤在一列、技术信息先于业务结果，以及首轮抽测与两轮正式记录只能分别查文件。新版使用 Streamlit 公共组件和主题配置。界面以白底、冷灰、蓝色强调和成对指标呈现，图表蓝色表示本期，灰蓝色表示基期。侧栏保留数据集和存储控制，主区按任务切换。技术信息放进折叠区，保留直接可核对的证据。

| 验收操作 | 实测结果 | 实拍 |
| --- | --- | --- |
| 无 API Key 启动，快速载入 W1 | 首次空态可引导上传或一键加载，显示 9 行 7 列 | [首页](media/01_HOME.jpg) · [数据](media/02_DATA.jpg) |
| 从磁盘选择两份同名 CSV | 浏览器选择器先上传 W1，再上传 W2。均显示 `period.csv`，活动身份由 `e4d412d6fd6d` 切到 `af4ebad798e1`，9 行变为 6 行 | [W1](media/18_W1_UPLOAD.jpg) · [W2](media/19_SAME_NAME_SWITCH.jpg) |
| 数据质量和 W1 口径 | 全量字段质量显示缺失。输入左闭右开窗口、确认金额为分，一行一单 | [字段质量](media/03_QUALITY.jpg) · [合同](media/04_CONTRACT.jpg) |
| Mock 渠道金额任务 | Mock 跑三次本地模拟决策，实际调用 `weekly_metric_v1` 和 `plot_result_v1`，合计 26,000 分，有实际图表 | [图及工具](media/30_TOOL_TRACE.jpg) |
| 核对并保存 | 确认保留聚合与证据，保存周报流程 v1 | [保存](media/06_SAVE.jpg) |
| 独立进程恢复 | 停止原进程，使用用锁文件新建的 Python 环境，再启动并打开同一隔离 SQLite，恢复 W1 记录及流程 v1 | [重启后](media/07_RESTART.jpg) |
| W2 正常上传和重放 | 实际文件选择器上传。确认映射、时区、粒度、单位及期间后，本地得到 24,000 分，模型调用 0 | [上传](media/08_W2_UPLOAD.jpg) · [预检](media/09_PREFLIGHT.jpg) · [运行](media/10_REPLAY.jpg) |
| 别名及单位 | 另外上传 `paid_cents.csv`。映射默认留空，手选别名。CNY 元预检失败，切回 CNY 分后通过并重放 24,000 分 | [单位错误](media/20_WRONG_UNIT.jpg) · [别名通过](media/21_ALIAS_VALID.jpg) |
| 缺列及非法文件 | 浏览器上传缺金额列样例，未映射的必需字段阻断。随后上传重复表头文件，错误提示显示仍在使用上一有效数据 | [缺列](media/22_MISSING_COLUMN.jpg) · [非法 CSV](media/23_INVALID_CSV.jpg) |
| 期间比较与报道下载 | 选定 W1 基期，业务卡显示 26,000、24,000、−2,000 分、−7.69%。网络请求只访问本机，浏览器下载事件已保存 Markdown 文件 | [比较](media/25_PERIOD_KPIS.jpg) · [浏览器下载](W2_BROWSER_REPORT.md) |
| 四个历史及两轮对照 | 查看首轮正式 20 次、回归正式 22 次请求和两轮对照，另查看 2/3 试测与 E06 1/1 复测 | [首轮](media/26_FORMAL_INITIAL.jpg) · [回归](media/27_FORMAL_FOLLOWUP.jpg) · [对照](media/12_COMPARISON_BENCHMARK.jpg) · [试测](media/13_PILOT.jpg) · [E06](media/14_E06.jpg) |
| 流程及运行管理 | 打开管理面板，复制为一个合成验收流程。副本没有原运行，原流程的首次分析及重放仍可单独选择。级联删除用工程测试验证 | [副本](media/24_WORKFLOW_COPY.jpg) |
| 用户真实联网边界 | 说明页显示任意自有 CSV 与自由问题不可外传，助手在验收实例的离线配置下不提供执行按钮。无 Key 阻断由自动化验证 | [使用说明](media/15_BOUNDARIES.jpg) · [联网开关](media/28_OFFLINE_GATE.jpg) |

测试使用实际前端文件选择器上传 W1、W2、别名、缺列和非法 CSV。一键加载在单独步骤验证。截图是界面实拍，组件大小受测试视口影响。所有验收数据均来自既有人工合成文件及其变体。
