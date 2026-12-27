"""Offline regression tests for single-page export and rate limits."""

import base64
import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import MagicMock, patch

from PIL import Image

from pageharbor.clip import PreviewBook
from pageharbor.crawl import Job, Options
from pageharbor.desktop import Desktop
from pageharbor.network import Cancelled, Client, Reply, Skip, retry_after

ROOT = "https://example.org/"
WWW = "https://www.example.org/"


class TestPreview(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)
        self.page = {
            "address": WWW,
            "title": "示例",
            "text": "第一行\n第二行 <script>示例</script>",
        }

    def test_restriction_stops_before_document(self):
        client = Client(Event(), respect_robots=True)
        denied = Reply(ROOT + "robots.txt", 200, {}, b"User-agent: *\nDisallow: /\n")
        with patch.object(client, "_get", return_value=denied) as get:
            result = Job(Options(ROOT, 4), self.dest, client=client).run()
            self.assertEqual(result.status, "restricted")
            self.assertIsNone(result.folder)
            get.assert_called_once_with(ROOT + "robots.txt", "robots")

    def test_explicit_confirmation_never_fetches(self):
        desktop = Desktop()
        desktop._directory = self.dest
        viewer = MagicMock()
        viewer.get_current_url.return_value = WWW
        viewer.evaluate_js.return_value = self.page
        with (
            patch("pageharbor.desktop.resolve", return_value=["93.184.216.34"]),
            patch("pageharbor.desktop.webview.create_window", return_value=viewer) as create,
            patch("pageharbor.desktop.sys.platform", "linux"),
            patch.object(Client, "_get", side_effect=AssertionError("HTTP request")),
        ):
            data = {"url": ROOT, "mode": "text", "pages": 1}
            state = desktop.dispatch(desktop._key, "preview", data)
            self.assertEqual(state["status"], "preview")
            viewer.evaluate_js.assert_not_called()
            self.assertIsNone(create.call_args.kwargs["js_api"])
            self.assertFalse(list(self.dest.iterdir()))
            state = desktop.dispatch(desktop._key, "save_preview", {})
            self.assertEqual(state["status"], "done")
            self.assertEqual(state["pages"], 1)
            viewer.destroy.assert_called_once()
            path = Path(state["location"])
            html = (path / "index.html").read_text(encoding="utf-8")
            self.assertIn("第一行", html)
            self.assertNotIn("<script>", html)
            self.assertIn("第二行", (path / "archive.md").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((path / "manifest.json").read_text())["source"], WWW)

    def test_multi_page_keeps_first_page_and_updates_one_folder(self):
        d = Desktop()
        d._directory = self.dest
        viewer = MagicMock()
        viewer.get_current_url.return_value = WWW
        viewer.evaluate_js.return_value = self.page
        with (
            patch("pageharbor.desktop.resolve"),
            patch("pageharbor.desktop.webview.create_window", return_value=viewer),
            patch("pageharbor.desktop.sys.platform", "linux"),
        ):
            d.dispatch(d._key, "preview", {"url": ROOT, "pages": 2, "mode": "text"})
            first = d.dispatch(d._key, "save_preview", {})
            self.assertEqual((first["status"], first["pages"], first["total"]), ("preview", 1, 2))
            self.assertTrue(next(self.dest.glob("*/index.html")).is_file())
            self.assertIn("已加入", d.dispatch(d._key, "save_preview", {})["error"])
            viewer.destroy.assert_not_called()
            next_url = "https://second.example.org/new"
            d.dispatch(d._key, "navigate", {"url": next_url})
            viewer.load_url.assert_called_once_with(next_url)
            viewer.get_current_url.return_value = next_url
            viewer.evaluate_js.return_value = {
                "address": next_url,
                "title": "另一个网页",
                "text": "第二篇",
            }
            last = d.dispatch(d._key, "save_preview", {})
            self.assertEqual((last["status"], last["pages"]), ("done", 2))
            viewer.destroy.assert_called_once()
            self.assertEqual(len(list(self.dest.iterdir())), 1)
            text = (Path(last["location"]) / "archive.md").read_text(encoding="utf-8")
            self.assertIn("第一行", text)
            self.assertIn("第二篇", text)

    def test_direct_mode_refresh_and_duplicate_do_not_consume_a_page(self):
        calls = []
        second = WWW + "story"
        routes = {
            ROOT: '<noscript><meta http-equiv="refresh" content="0;url=https://www.example.org/"></noscript>',
            WWW: '<p>第一篇</p><a href="repeat">重复</a><a href="story">文章</a>',
            second: "<p>第二篇</p>",
        }
        routes[WWW + "repeat"] = routes[WWW]

        def get(url, kind):
            calls.append(url)
            return Reply(url, 200, {"content-type": "text/html"}, routes[url].encode())

        with patch.object(Client, "_get", side_effect=get):
            result = Job(Options(ROOT, 2, "text"), self.dest).run()
        self.assertEqual((result.pages, result.status), (2, "done"))
        self.assertEqual(calls, [ROOT, WWW, WWW + "repeat", second])
        self.assertEqual(len(result.notes), 1)

    def test_downgrade_never_forwards_a_query_or_a_path(self):
        from pageharbor.network import check_transport

        check_transport(ROOT, "http://example.org/")
        for target in (
            "http://example.org/?name=x",
            "http://other.org/",
            "http://example.org/private",
        ):
            with self.assertRaises(Skip):
                check_transport(ROOT, target)
        with self.assertRaises(Skip):
            check_transport(ROOT + "?s=x", "http://example.org/")

    def test_preview_cancel_and_reopen(self):
        d = Desktop()
        d._directory = self.dest
        with (
            patch("pageharbor.desktop.resolve"),
            patch("pageharbor.desktop.webview.create_window") as create,
            patch("pageharbor.desktop.sys.platform", "linux"),
        ):
            d.dispatch(d._key, "preview", {"url": ROOT, "mode": "auto"})
            self.assertEqual(d.dispatch(d._key, "stop", {})["status"], "idle")
            create.return_value.evaluate_js.assert_not_called()
            create.return_value.destroy.assert_called_once()
            self.assertFalse(list(self.dest.iterdir()))

    def test_wrong_site_or_unready_page_is_not_saved(self):
        for address, page in [
            (WWW, {**self.page, "address": "https://other.org/"}),
            ("https://other.org/", {**self.page, "address": "https://other.org/"}),
            (WWW, {"denied": "archive"}),
            (WWW, {"denied": "login"}),
            (WWW, {"denied": "verify"}),
            (WWW, {**self.page, "title": "人机验证"}),
            (WWW, {**self.page, "text": ""}),
        ]:
            with self.assertRaises(Skip):
                PreviewBook(Options(ROOT, mode="text"), self.dest).add(address, page)
        self.assertFalse(list(self.dest.iterdir()))

    def test_preview_gallery_only_uses_rendered_data(self):
        buffer = BytesIO()
        Image.new("RGB", (160, 80), "blue").save(buffer, "PNG")
        img = {"data": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()}
        page = {**self.page, "images": [img, img, {"data": "https://other.org/deny.jpg"}]}
        result = PreviewBook(Options(ROOT, mode="images"), self.dest).add(WWW, page)
        self.assertEqual(result.images, 1)
        self.assertEqual(len(list((result.folder / "images").iterdir())), 1)
        self.assertNotIn("第一行", (result.folder / "archive.md").read_text(encoding="utf-8"))


class TestRateLimit(unittest.TestCase):
    def test_retry_after_seconds_and_http_date(self):
        self.assertEqual(retry_after(" 12 "), 12)
        with patch("pageharbor.network.time.time", return_value=0):
            self.assertEqual(retry_after("Thu, 01 Jan 1970 00:00:05 GMT"), 5)
        for bad in ["", "-2", "1.5", "tomorrow", "5" * 100]:
            self.assertIsNone(retry_after(bad))

    def test_one_retry_only_when_server_requests_short_delay(self):
        for header, count in [("3", 2), ("", 1), ("120", 1)]:
            c = Client(Event())
            limited = Reply(ROOT, 429, {"retry-after": header}, b"")
            with (
                patch.object(c, "_get", return_value=limited) as get,
                patch.object(c.stop, "wait", return_value=False) as wait,
            ):
                self.assertEqual(c._request(ROOT, "page").status, 429)
                self.assertEqual(get.call_count, count)
                if count == 2:
                    wait.assert_called_once_with(3)
                else:
                    wait.assert_not_called()

    def test_stop_during_wait(self):
        c = Client(Event())
        limited = Reply(ROOT, 429, {"retry-after": "9"}, b"")
        with patch.object(c, "_get", return_value=limited) as get:
            c.stop.set()
            with self.assertRaises(Cancelled):
                c._request(ROOT, "page")
            get.assert_called_once()
