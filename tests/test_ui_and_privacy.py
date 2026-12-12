import ast
from datetime import date
import ipaddress
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from tests.test_workspace import W1, W2
from workspace import session, storage

ROOT = Path(__file__).resolve().parents[1]
SESSION_KEY = "ai_data:workspace"


def widget(elements, label):
    return next(item for item in elements if item.label == label)


class OfflineUITests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = storage.WorkspaceStore(Path(folder) / "workspace.sqlite3")
        self.enterContext(patch.object(storage, "default_store", return_value=self.store))
        for key in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "OPENAI_ADMIN_KEY"):
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ.pop(key))

        self.blocked = []
        def allow_local(host):
            if host in (None, "localhost", "localhost."):
                return True
            try:
                return ipaddress.ip_address(host).is_loopback
            except ValueError:
                return False

        native_connect = socket.socket.connect
        native_connect_ex = socket.socket.connect_ex
        native_resolve = socket.getaddrinfo

        def local_connect(sock, address):
            if isinstance(address, tuple) and not allow_local(address[0]):
                self.blocked.append("connect")
                raise AssertionError("External connection blocked in offline UI test")
            return native_connect(sock, address)

        def local_connect_ex(sock, address):
            if isinstance(address, tuple) and not allow_local(address[0]):
                self.blocked.append("connect_ex")
                raise AssertionError("External connection blocked in offline UI test")
            return native_connect_ex(sock, address)

        def local_resolve(host, *args, **kwargs):
            if not allow_local(host):
                self.blocked.append("resolve")
                raise AssertionError("External resolution blocked in offline UI test")
            return native_resolve(host, *args, **kwargs)

        self.enterContext(patch.object(socket.socket, "connect", local_connect))
        self.enterContext(patch.object(socket.socket, "connect_ex", local_connect_ex))
        self.enterContext(patch.object(socket, "getaddrinfo", local_resolve))

    def tearDown(self):
        self.assertEqual(self.blocked, [], "Offline UI attempted external network access")

    def new_app(self):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=25).run()
        self.assertFalse(app.exception)
        return app

    def upload(self, app, payload, filename="same-name.csv"):
        app.file_uploader[0].set_value((filename, payload, "text/csv"))
        app.run()
        self.assertFalse(app.exception)

    def test_no_api_key_start_and_upload_component_limits(self):
        app = self.new_app()
        self.assertEqual(app.title[0].value, "AI Data Analysis Agent 2.0")
        self.assertEqual(app.file_uploader[0].allowed_type, [".csv"])
        self.assertEqual(app.file_uploader[0].proto.max_upload_size_mb, 25)
        self.assertFalse(self.store.path.exists())

    def test_upload_switch_failure_recovery_clear_and_remove(self):
        with patch.object(session, "parse_csv", wraps=session.parse_csv) as parse:
            app = self.new_app()
            self.upload(app, W1.read_bytes())
            a = app.session_state[SESSION_KEY].active
            self.assertEqual(app.dataframe[0].value.iloc[0]["order_id"], "o1")
            self.assertEqual((len(a.data.frame), a.data.numeric[0].count), (9, 8))
            app.run()
            self.assertEqual(parse.call_count, 1)

            self.upload(app, b"a,a\n1,2\n")
            self.assertTrue(any("重复表头" in error.value for error in app.error))
            self.assertIs(app.session_state[SESSION_KEY].active, a)
            self.assertTrue(any("仍在使用" in line.value for line in app.text))
            app.run()
            self.assertEqual(parse.call_count, 2)

            self.upload(app, W2.read_bytes())
            b = app.session_state[SESSION_KEY].active
            self.assertEqual(app.dataframe[0].value.iloc[0]["order_id"], "q1")
            self.assertEqual((len(b.data.frame), b.data.numeric[0].count), (6, 5))
            self.assertNotEqual(a.context_id, b.context_id)
            self.assertEqual(parse.call_count, 3)
            widget(app.button, "清空会话").click().run()
            self.assertIs(app.session_state[SESSION_KEY].active.data, b.data)
            self.assertNotEqual(app.session_state[SESSION_KEY].active.context_id, b.context_id)
            self.assertEqual(parse.call_count, 3)
            widget(app.button, "移除当前数据集").click().run()
            self.assertIsNone(app.session_state[SESSION_KEY].active)
            self.assertFalse(app.dataframe)
            self.assertEqual(parse.call_count, 3)

    def test_contract_form_has_no_effect_on_generic_upload_and_is_scoped(self):
        app = self.new_app()
        self.upload(app, b"city,tickets\nA,3\n")
        self.assertEqual(app.dataframe[0].value.iloc[0].tolist(), ["A", "3"])
        self.assertIsNone(app.session_state[SESSION_KEY].active.contract_report)
        self.upload(app, W1.read_bytes())
        widget(app.date_input, "期间开始").set_value(date(2026, 6, 1))
        widget(app.date_input, "期间结束（不含）").set_value(date(2026, 6, 8))
        widget(app.checkbox, "我确认源数据一行一单，金额单位为 CNY 分。").set_value(True)
        widget(app.button, "校验周报合同").click().run()
        self.assertFalse(app.exception)
        report = app.session_state[SESSION_KEY].active.contract_report
        self.assertEqual((report.period_rows, report.paid_rows, report.paid_missing_amount), (8, 6, 1))
        self.upload(app, W2.read_bytes())
        self.assertIsNone(app.session_state[SESSION_KEY].active.contract_report)

    def test_local_tools_and_chart_clear_with_context(self):
        app = self.new_app()
        widget(app.button, "载入 W1 合成示例").click().run()
        self.assertFalse(app.exception)
        widget(app.date_input, "期间开始").set_value(date(2026, 6, 1))
        widget(app.date_input, "期间结束（不含）").set_value(date(2026, 6, 8))
        widget(app.checkbox, "我确认源数据一行一单，金额单位为 CNY 分。").set_value(True)
        widget(app.button, "校验周报合同").click().run()
        widget(app.selectbox, "输出方式").set_value("按渠道").run()
        widget(app.button, "执行本地工具").click().run()
        ctx = app.session_state[SESSION_KEY].active
        total = ctx.tools.get(ctx.latest_tool_evidence)
        self.assertEqual(total.output.value, 26000)
        widget(app.button, "生成结果图表").click().run()
        self.assertFalse(app.exception)
        chart = ctx.tools.get(ctx.latest_chart_evidence)
        self.assertEqual((chart.output.chart.source_evidence, chart.parent_evidence), (total.evidence_id,) * 2)
        self.assertEqual(chart.output.chart.points, ((('web',), 20000), (('store',), 6000)))
        widget(app.button, "清空会话").click().run()
        new_ctx = app.session_state[SESSION_KEY].active
        self.assertEqual(new_ctx.data.identity, ctx.data.identity)
        self.assertIsNone(new_ctx.tools.get(total.evidence_id))

    def test_assistant_rerun_does_not_resubmit_model_calls(self):
        from workspace.agent.demo import DemoProvider
        from workspace import assistant_ui

        provider = DemoProvider()
        with patch.object(assistant_ui, "DemoProvider", return_value=provider), \
             patch.object(assistant_ui, "OpenAICompatibleProvider", side_effect=AssertionError("real SDK in Mock")), \
             patch.object(provider, "complete", wraps=provider.complete) as model:
            app = self.new_app()
            self.upload(app, W1.read_bytes())
            app.chat_input[0].set_value("这份表有多少行").run()
            ctx = app.session_state[SESSION_KEY].active
            if ctx.assistant.job is not None:
                ctx.assistant.job.future.result(timeout=5)
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual((len(ctx.assistant.turns), model.call_count), (1, 2))
            self.assertEqual(ctx.assistant.turns[0][1].answer.facts[0].value, 9)
            app.run()
            self.assertEqual((len(ctx.assistant.turns), model.call_count), (1, 2))
            self.upload(app, W2.read_bytes())
            self.assertFalse(app.session_state[SESSION_KEY].active.assistant.turns)

    def test_workflow_forms_reject_units_accept_alias_and_prepare_download(self):
        from streamlit import download_button
        from tests.test_workflows import prepare
        from workspace.workflow_storage import WorkflowStore

        store = WorkflowStore(self.store)
        version, baseline, _, _ = prepare(store)
        app = self.new_app()

        def fill(unit):
            widget(app.date_input, "重放期间开始").set_value(date(2026, 6, 8))
            widget(app.date_input, "重放期间结束（不含）").set_value(date(2026, 6, 15))
            widget(app.selectbox, "源金额单位").set_value(unit)
            widget(app.selectbox, "源记录粒度").set_value("一行一单")
            widget(app.selectbox, "源日期时区").set_value("Asia/Shanghai")
            widget(app.checkbox, "确认所选字段含义和业务口径符合流程").set_value(True)

        missing = W2.read_bytes().replace(b",amount,", b",unmapped,")
        self.upload(app, missing)
        fill("CNY 分")
        widget(app.button, "执行预检").click().run()
        self.assertTrue(any("预检未通过" in item.value for item in app.error))
        self.assertTrue(any("未映射必需逻辑字段" in str(item.value) for item in app.dataframe))

        alias = W2.read_bytes().replace(b",amount,", b",paid_cents,")
        self.upload(app, alias, "w2_alias.csv")
        self.assertIsNone(widget(app.selectbox, "映射 · 订单金额（CNY 分）").value)
        widget(app.selectbox, "映射 · 订单金额（CNY 分）").set_value("paid_cents")
        fill("CNY 元")
        widget(app.button, "执行预检").click().run()
        self.assertTrue(any("金额单位不兼容" in str(item.value) for item in app.dataframe))
        self.assertFalse(any(item.label == "按已预检设置执行本地重放" for item in app.button))

        widget(app.selectbox, "源金额单位").set_value("CNY 分")
        widget(app.button, "执行预检").click().run()
        self.assertTrue(any("预检通过" in item.value for item in app.success))
        with patch("openai.AsyncOpenAI", side_effect=AssertionError("real SDK during replay")) as sdk, \
             patch("workspace.agent.demo.DemoProvider.complete", side_effect=AssertionError("Mock during replay")) as mock, \
             patch("workspace.workflow_ui.st.download_button", wraps=download_button) as download:
            widget(app.button, "按已预检设置执行本地重放").click().run()
            self.assertFalse(app.exception)
            widget(app.selectbox, "选择基期运行").set_value(baseline.entry.run_id).run()
            self.assertFalse(app.exception)
            label, body = download.call_args.args
            self.assertEqual((label, download.call_args.kwargs["mime"]), ("导出 Markdown 报告", "text/markdown"))
            self.assertIn("期间比较", body)
            self.assertIn("-7.69%", body)
            self.assertIn("本次模型请求 0", body)
            self.assertTrue(app.get("download_button")[0].proto.url.endswith(".md"))
            self.assertFalse(sdk.called or mock.called)
        rows = store.runs(version.workflow_id)
        self.assertEqual([row.origin for row in rows], ["replay", "analysis"])
        self.assertEqual(store.run(rows[0].run_id).payload["input"]["mapping"]["amount"], "paid_cents")

    def test_explicit_retention_ui_and_clear_upload_semantics(self):
        app = self.new_app()
        self.upload(app, W1.read_bytes())
        key = app.session_state[SESSION_KEY].active.data.identity.dataset_id
        self.assertFalse(self.store.path.exists())
        self.assertTrue(widget(app.button, "保留原始 CSV").proto.disabled)
        widget(app.checkbox, "将当前上传文件的原始字节保存在本机").set_value(True).run()
        widget(app.button, "保留原始 CSV").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(self.store.list_retained()), 1)
        app.file_uploader[0].clear().run()
        self.assertEqual(app.session_state[SESSION_KEY].active.data.identity.dataset_id, key)
        widget(app.button, "移除当前数据集").click().run()
        self.assertIsNone(app.session_state[SESSION_KEY].active)
        widget(app.selectbox, "已保留的数据集").set_value(key).run()
        widget(app.button, "载入所选数据集").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state[SESSION_KEY].active.data.identity.dataset_id, key)
        widget(app.checkbox, "确认删除所选的 SQLite 副本").set_value(True).run()
        widget(app.button, "删除所选副本").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.store.list_retained(), [])
        self.assertEqual(app.session_state[SESSION_KEY].active.data.identity.dataset_id, key)


class SecurityBaselineTests(unittest.TestCase):
    def test_private_storage_ignored_and_synthetic_fixtures_visible_to_git(self):
        ignored = (".env", ".env.local", "data/private.csv", "private_data/private.csv", ".venv/pyvenv.cfg",
                   ".workspace/workspace.sqlite3", ".workspace/workspace.sqlite3-journal", ".cache/file", "logs/run.log",
                   ".streamlit/secrets.toml")
        # Verify project rules without developer-specific global ignore or credential configuration.
        git_env = os.environ.copy()
        git_env.update(GIT_CONFIG_COUNT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        repository = ROOT
        if not (repository / ".git").exists():
            repository = Path(self.enterContext(tempfile.TemporaryDirectory()))
            (repository / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
            subprocess.run(["git", "init", "--quiet", str(repository)], check=True, env=git_env)
        for path in ignored:
            result = subprocess.run(["git", "check-ignore", "--quiet", path], cwd=repository, env=git_env)
            self.assertEqual(result.returncode, 0, path)
        for path in ("tests/fixtures/w1_orders.csv", "tests/fixtures/w2_orders.csv", ".env.example"):
            result = subprocess.run(["git", "check-ignore", "--quiet", "--no-index", path], cwd=repository, env=git_env)
            self.assertEqual(result.returncode, 1, path)
        tracked = subprocess.check_output(["git", "ls-files", "--", *ignored], cwd=repository, env=git_env)
        self.assertEqual(tracked, b"")

    def test_app_sources_have_no_dynamic_execution_or_model_network_imports(self):
        forbidden_imports = {"openai", "dotenv", "subprocess", "socket", "requests", "httpx", "urllib", "importlib"}
        for path in (ROOT / "app.py", *sorted((ROOT / "workspace").rglob("*.py"))):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            allowed_sdk = {"openai", "httpx"} if path == ROOT / "workspace" / "agent" / "provider.py" else set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    self.assertTrue(all(item.name.split(".")[0] not in forbidden_imports - allowed_sdk for item in node.names), path)
                elif isinstance(node, ast.ImportFrom) and node.module is not None:
                    if node.module == "urllib.parse":
                        self.assertEqual({item.name for item in node.names}, {"urlsplit"}, path)
                    else:
                        self.assertNotIn(node.module.split(".")[0], forbidden_imports - allowed_sdk, path)
                elif isinstance(node, ast.Call):
                    name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                    self.assertNotIn(name, {"exec", "eval", "__import__", "import_module", "system", "popen"}, path)
