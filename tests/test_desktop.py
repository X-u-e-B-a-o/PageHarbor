"""Check desktop-only actions without opening a window or reading a real clipboard."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pageharbor.desktop import Desktop, preset
from pageharbor.library import item_path, recent
from pageharbor.network import Skip


class TestDesktop(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.desktop = Desktop()
        self.desktop._directory = self.dir

    def dispatch(self, action, **data):
        return self.desktop.dispatch(self.desktop._key, action, data)

    def test_launch_preset_only_fills_the_form(self):
        args = ["--url", "https://1688.com/", "--pages", "3", "--scope", "feed"]
        self.desktop._state.update(preset(args))
        state = self.dispatch("state")
        self.assertEqual(state["status"], "idle")
        self.assertEqual(state["prefill"], dict(url="https://1688.com/", pages=3, scope="feed"))
        self.assertEqual(preset([]), {})
        self.assertIn("error", preset(["--url", "file:///example.html"]))
        self.assertNotIn("prefill", self.dispatch("reset"))

    def test_history_uses_current_folder_not_arbitrary_paths(self):
        folder = self.dir / "example.org_20261201_091200"
        folder.mkdir()
        (folder / "manifest.json").write_text(
            json.dumps(
                {
                    "source": "https://example.org/?not-displayed=1",
                    "created": "2026-12-01T09:12:00+08:00",
                    "pages": [{"title": "阅读资料"}],
                    "images": [{}, {}],
                }
            ),
            encoding="utf-8",
        )
        (folder / "archive.md").write_text("Offline")
        (folder / "index.html").write_text("<title>Reading</title>")
        items = self.dispatch("history")["items"]
        self.assertEqual([i["title"] for i in items], ["阅读资料"])
        self.assertEqual(items[0]["images"], 2)
        self.assertNotIn("not-displayed", str(items))
        with patch("pageharbor.desktop.reveal") as reveal:
            self.dispatch("historyRead", id=folder.name)
            reveal.assert_called_once_with(folder / "index.html")
            self.assertIn("error", self.dispatch("historyRead", id="../unrelated"))
        with self.assertRaises(Skip):
            item_path(self.dir, "../../other", True)
        (folder / "archive.md").unlink()
        self.assertFalse(recent(self.dir))

    def test_clipboard_only_read_on_explicit_paste(self):
        with patch(
            "pageharbor.desktop.pyperclip.paste", return_value="https://example.org/"
        ) as paste:
            self.dispatch("state")
            self.dispatch("history")
            self.desktop.dispatch("invalid", "paste", {})
            paste.assert_not_called()
            self.assertEqual(self.dispatch("paste")["url"], "https://example.org/")
            paste.assert_called_once()
        with patch("pageharbor.desktop.pyperclip.paste", return_value="not a URL"):
            self.assertNotIn("url", self.dispatch("paste"))
