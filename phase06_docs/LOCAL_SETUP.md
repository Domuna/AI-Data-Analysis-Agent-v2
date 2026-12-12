# 本地安装与运行

公开候选可从空目录安装。锁文件针对 **Windows x64 和 CPython 3.12**，需要 Git 执行测试。日常工作台无需 Git 或模型密钥。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python.exe -m scripts.check_environment
.\.venv\Scripts\python.exe -m streamlit run app.py
```

依赖安装访问 PyPI，安装后可以离线使用。默认打开 [本机工作台](http://127.0.0.1:8501/)。开发验收通过固定 wheel 缓存验证了完全离线安装，常规包不包括 wheel 缓存和独立环境。终端中按 Ctrl+C 停止。项目未提供 EXE 安装器。

快速开始时载入 W1 样例，确认周报窗口 `2026-06-01` 至 `2026-06-08`（不含结束日），打开分析助手执行 Mock 渠道金额，核对后保存流程。载入 W2，在流程库填写 `2026-06-08` 至 `2026-06-15`、CNY 分、Asia/Shanghai 和一行一单，明确确认字段映射。预检成功可重放，选择基期后导出 Markdown。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m scripts.evaluate_agent run
```

真实合成演示需要修改受信任的进程环境并显式同意，可能产生费用。日常离线验收用内置 Mock 和只读历史记录即可。 [产品边界](PRODUCT_BOUNDARIES.md)
