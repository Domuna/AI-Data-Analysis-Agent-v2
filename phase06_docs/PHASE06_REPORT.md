# Phase 06 最终候选

2026-12-12 · AI Data Analysis Agent 2.0 · 本地人工验收

本版交付可复用、可验证的智能数据分析工作台。无需 Key 可启动并使用合成周报演示。已完成 CSV 数据检查、受控 Tool Calling、事实和证据核对、版本化流程、确定性重放、期间比较、Markdown 报告及只读评测历史。真实联网入口限已批准的合成任务，用户自有数据联网留待后续。 [产品说明](PRODUCT_REQUIREMENTS_V2.md) · [能力边界](PRODUCT_BOUNDARIES.md)

## 实际验收

- **工程自动化 106/106，T 组 16/16，M 组 14/14。** 其中原 104 项保留。Phase 06 真实模型 API 调用为 0。 [最终测试](FINAL_TEST_REPORT.md)
- **浏览器工作流通过。** 真实上传、同名不同文件、零模型重放、别名确认、错误阻断及下载均已核对。在独立进程恢复后，W1 为 26,000 分、W2 为 24,000 分，变化 −2,000 分、−7.69%。 [实际界面验收](UI_DESIGN_AND_VALIDATION.md) · [下载报告](W2_BROWSER_REPORT.md)
- **真实评测目标未达成。** 两轮 E 组各 7/10，首答分别 6/10 和 7/10。界面保留两轮独立账本、Phase 03B 首次抽测 2/3、单项复测 1/1。E03 输出截断仅允许查看已校验的工具结果，原失败判定保留。本版未做第三轮付费评测。 [两轮对照](../phase05b_docs/BENCHMARK_COMPARISON.md)
- **公开候选已独立打包。** 锁文件、脱敏合成评测、技术合同、测试、安装说明和真实界面素材均随包，排除原始资产、凭据、用户数据及 .git。 [公开审计](PUBLICATION_AUDIT.md) · [发布清单](RELEASE_CHECKLIST.md)

## 目录与交付

| 位置 | 内容 |
| --- | --- |
| `app.py`、`.streamlit/` | 页面入口及主题 |
| `workspace/` | 受控工具、Agent、SQLite 工作流、报告及评测 |
| `scripts/`、`tests/` | CLI、环境检查、回归测试和锁定样例 |
| `phase00_audit/` 至 `phase05b_docs/` | 原有审计、需求和验收证据 |
| `phase06_docs/` | 本阶段报告、媒体、学习路线和求职材料 |
| `release_candidate/` | 独立干净目录、ZIP 和 SHA-256 清单 |

[本地安装运行](LOCAL_SETUP.md) · [媒体和来源](DEMO_MEDIA.md) · 作品集及简历 · [学习导航](LEARNING_NAVIGATION.md)

**待用户人工验收及发布授权。** 源码完整许可仍须权利人确认。媒体采用真实操作画面的截帧剪辑。已归档截图和视频仅使用人工合成数据。原始 PRD、原型、旧图和受限 Git 备份仍保留在本地。未发布 GitHub、未创建 Release、未修改线上作品集。
