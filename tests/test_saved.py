"""Saved pages are parsed as data, not executed as documents or sent to a server."""

from __future__ import annotations

import json
import plistlib
import unittest
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from PIL import Image

from pageharbor.crawl import Job, Options
from pageharbor.desktop import Desktop
from pageharbor.network import Client, Reply, Skip
from pageharbor.render import wait_for_page
from pageharbor.saved import read_saved

SITE = "https://www.1688.com/"
OFFER = "https://detail.1688.com/offer/12345678901.html"
IMAGE = "https://images.example.org/a.png"


def card(asset):
    return f"""<html><head><meta charset="utf-8"><title>相册</title></head>
    <body><main><article class="product"><a href="{OFFER}?spm=tracking">
    <img alt="示例鞋" src="{asset}"></a><h3>测试商品</h3><p>¥38.00</p></article>
    <input value="private-field"><script>const test="private-script"</script>
    <a href="/jump?token=private-link">More</a>
    <a rel="next" href="/?page=2">下一页</a></main></body></html>"""


class SavedFiles(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "产品.html"
        self.folder = self.root / "产品_files"
        self.folder.mkdir()
        image = BytesIO()
        Image.new("RGB", (100, 100), (15, 84, 196)).save(image, "PNG")
        self.png = image.getvalue()
        self.header = "<!DOCTYPE html><!-- saved from url=(0021)" + SITE + " -->"
        self.file.write_text(self.header + card("./产品_files/a.png"), encoding="utf-8")
        (self.folder / "a.png").write_bytes(self.png)

    def check_save(self, path):
        loaded = read_saved(path, "auto", SITE)
        self.assertEqual(loaded.document.url, SITE)
        self.assertEqual(loaded.missing, 0)
        self.assertFalse(loaded.document.links or loaded.document.next_pages)
        with patch.object(Client, "fetch", side_effect=AssertionError("network request")) as fetch:
            result = Job(Options(SITE), self.root).run(loaded)
            fetch.assert_not_called()
        self.assertEqual(result.status, "done", result.message)
        self.assertEqual((result.pages, result.images), (1, 1))
        for file in ("index.html", "manifest.json", "images.html"):
            self.assertNotIn("private-", (result.folder / file).read_text())
        entry = json.loads((result.folder / "manifest.json").read_text())["image_index"][0]
        self.assertEqual(entry["target_url"], OFFER)
        self.assertEqual((result.folder / entry["file"]).read_bytes(), self.png)

    def test_chrome_complete_page(self):
        self.check_save(self.file)

    def test_webarchive_with_only_saved_image(self):
        path = self.root / "goods.webarchive"
        value = {
            "WebMainResource": {"WebResourceData": card(IMAGE).encode(), "WebResourceURL": SITE},
            "WebSubresources": [
                {
                    "WebResourceURL": IMAGE,
                    "WebResourceData": self.png,
                    "WebResourceMIMEType": "image/png",
                }
            ],
        }
        path.write_bytes(plistlib.dumps(value, fmt=plistlib.FMT_BINARY))
        self.check_save(path)

    def test_mhtml(self):
        path = self.root / "goods.mhtml"
        message = EmailMessage()
        message.make_related()
        for url, payload, main, sub in [
            (SITE, card(IMAGE).encode(), "text", "html"),
            (IMAGE, self.png, "image", "png"),
        ]:
            item = EmailMessage()
            item.set_content(payload, maintype=main, subtype=sub)
            item["Content-Location"] = url
            message.attach(item)
        path.write_bytes(message.as_bytes())
        self.check_save(path)

    def test_wrong_source_or_pending_auth_page_is_rejected(self):
        with self.assertRaises(Skip):
            read_saved(self.file, "auto", SITE + "category/")
        for html in (
            self.header + "<main>验证身份 证件号码</main>",
            self.header + "<h1>请确认继续用以下账号登录</h1>",
            self.header + "<form><input type=password></form>",
            self.header + "<meta name=robots content=noarchive><p>Example</p>",
            self.header.replace(SITE, "https://login.taobao.com/") + "<main>example</main>",
            "<html><title>No source</title><main>Example</main></html>",
        ):
            self.file.write_text(html, encoding="utf-8")
            with self.assertRaises(Skip):
                read_saved(self.file, "auto", SITE)

    def test_no_local_file_escape_or_network_fallback(self):
        outside = self.root / "outside.png"
        outside.write_bytes(self.png)
        (self.folder / "link.png").symlink_to(outside)
        for image in (
            "./产品_files/link.png",
            "../outside.png",
            "产品_files/%2e%2e%2foutside.png",
            outside.as_uri(),
            "https://elsewhere.example.org/photo.png",
        ):
            self.file.write_text(self.header + card(image), encoding="utf-8")
            self.assertFalse(read_saved(self.file, "auto").document.pictures)
        (self.folder / "link.png").unlink()
        old = self.folder.rename(self.root / "backup")
        self.folder.symlink_to(old, target_is_directory=True)
        self.file.write_text(self.header + card("./产品_files/a.png"), encoding="utf-8")
        self.assertFalse(read_saved(self.file, "auto").document.pictures)

    def test_import_while_waiting_ends_online_work(self):
        desktop = Desktop()
        desktop._window = Mock()
        desktop._window.create_file_dialog.return_value = (str(self.file),)
        desktop._pending = SITE
        desktop._state = {"status": "manual", "mode": "auto", "reason": "login"}
        desktop._act("import_file", {})
        viewer = Mock()
        viewer.get_current_url.side_effect = AssertionError("must not inspect the login window")
        url, saved = wait_for_page(viewer, SITE, Event(), lambda _: None, control=desktop._control)
        self.assertEqual(url, SITE)
        viewer.get_current_url.assert_not_called()
        reply = Reply(SITE, 302, {}, b"", needs_login=True)
        with patch.object(Client, "fetch", return_value=reply) as fetch:
            job = Job(Options(SITE, 2), self.root, manual=lambda *_: saved)
            result = job.run()
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual((result.pages, result.images), (1, 1))
        self.assertEqual(result.status, "partial")

    def test_multi_select_archives_two_files_without_network(self):
        second = self.root / "two.html"
        second.write_text(
            self.header.replace(SITE, SITE + "?page=2") + "<main>第二页</main>", encoding="utf-8"
        )
        desktop = Desktop()
        desktop._window = Mock()
        desktop._window.create_file_dialog.return_value = (str(self.file), str(second))
        with patch.object(desktop, "_start") as begin:
            desktop._act("import_file", {"mode": "auto"})
        options, saved = begin.call_args.args
        self.assertEqual(options.pages, 2)
        with patch.object(Client, "fetch", side_effect=AssertionError("no network")) as fetch:
            result = Job(options, self.root).run(saved)
            fetch.assert_not_called()
        self.assertEqual((result.status, result.pages, result.images), ("done", 2, 1))
        self.assertIn("第二页", (result.folder / "index.html").read_text())

    def test_preview_action_will_not_replay_login(self):
        desktop = Desktop()
        desktop._viewer = Mock()
        desktop._viewer.get_current_url.return_value = "https://login.1688.com/"
        desktop._pending = SITE
        desktop._clip = Mock()
        desktop._state = {"status": "preview"}
        with self.assertRaises(Skip):
            desktop._save_preview()
        desktop._viewer.load_url.assert_not_called()
        desktop._viewer.evaluate_js.assert_not_called()
