"""Regression checks for release screens and offline archive fallbacks."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from workspace import storage
from workspace.evaluation.records import FORMAL_ARCHIVES, load

ROOT = Path(__file__).resolve().parents[1]


class ReleaseExperienceTests(unittest.TestCase):
    def test_archive_fallback_preserves_separate_formal_scores(self):
        with TemporaryDirectory() as folder, patch("workspace.evaluation.records.HISTORY", Path(folder)):
            first, second = (load(run) for run in FORMAL_ARCHIVES)
        for report in (first, second):
            self.assertEqual(len(report["tasks"]), 40)
            self.assertEqual(report["summary"]["E"]["pass_rate"], {"numerator": 7, "denominator": 10})
        self.assertNotEqual(first["manifest"]["fingerprint"], second["manifest"]["fingerprint"])
        self.assertEqual([row["summary"]["E"]["first_answer_rate"]["numerator"] for row in (first, second)], [6, 7])

    def test_home_sample_and_live_mode_without_key_construct_no_client(self):
        with TemporaryDirectory() as folder, patch.object(storage, "default_store",
                 return_value=storage.WorkspaceStore(Path(folder) / "workspace.sqlite3")), \
                 patch.dict("os.environ", {"AGENT_REAL_ENABLED": "1", "AGENT_API_KEY": ""}), \
                 patch("workspace.assistant_ui.OpenAICompatibleProvider") as client:
            app = AppTest.from_file(str(ROOT / "app.py")).run()
            quick_start = next(w for w in app.button if w.label == "快速载入 W1 合成样例")
            quick_start.click().run()
            self.assertEqual(app.dataframe[0].value.iloc[0]["order_id"], "o1")
            modes = next(w for w in app.radio if w.label == "模型模式")
            modes.set_value("真实 Provider · 合成演示").run()
            self.assertFalse(app.exception)
            self.assertTrue(any("API Key" in item.value for item in app.error))
            self.assertFalse(client.called)
            self.assertFalse(any(w.label == "执行联网抽测" for w in app.button))
