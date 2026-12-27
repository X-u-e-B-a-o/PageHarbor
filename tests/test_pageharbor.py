"""Offline end-to-end tests with a fake transport, no network or site credentials."""

import base64
import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from bs4 import BeautifulSoup
from PIL import Image

from pageharbor.crawl import Job, Options
from pageharbor.network import Client, Reply, Skip, normalize, resolve

ROOT = "https://example.org/"
CDN = "https://cdn.example.org/"


def page(body, code=200, **headers):
    return code, {"content-type": "text/html; charset=utf-8", **headers}, body.encode()


def png(color):
    data = BytesIO()
    Image.new("RGB", (105, 75), color).save(data, "PNG")
    return 200, {"content-type": "image/png"}, data.getvalue()


class Fixture(Client):
    def __init__(self, routes):
        super().__init__(Event(), respect_robots=True)
        self.routes = routes
        self.visited = []

    def _get(self, url, kind):
        self.visited.append(url)
        if url not in self.routes and url.endswith("/robots.txt"):
            return Reply(url, 404, {}, b"")
        if url not in self.routes:
            raise Skip("No test route")
        return Reply(url, *self.routes[url])


class TestArchive(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dest = Path(temporary.name)

    def crawl(self, routes, pages=1, mode="auto", scope="site", manual=None, report=lambda _: None):
        self.client = Fixture(routes)
        return Job(
            Options(ROOT, pages, mode, scope),
            self.dest,
            client=self.client,
            manual=manual,
            report=report,
        ).run()

    def test_next_before_sidebar_and_local_links(self):
        result = self.crawl(
            {
                ROOT: page("""<head><title>甲</title></head><body><a href="/other">栏目</a>
                <main><h1>甲</h1><p>第一篇</p><a href="/p2#header">下一页</a>
                <a href="/p2?utm_source=foo">二</a><a href="/clip.mp4">视频</a>
                <a rel="nofollow" href="/closed">禁止</a></main>
                <video src="/v.webm"></video><script>alert(1)</script></body>"""),
                ROOT + "p2": page(
                    '<title>乙</title><p onclick="go()">第二篇</p><a href="/">首页</a>'
                ),
            },
            2,
        )
        self.assertEqual((result.status, result.pages), ("done", 2))
        self.assertEqual(self.client.visited, [ROOT + "robots.txt", ROOT, ROOT + "p2"])
        html = (result.folder / "index.html").read_text()
        self.assertIn('href="#page-2"', html)
        self.assertIn("第二篇", html)
        self.assertNotIn("<video", html)
        self.assertNotIn("onclick=", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("/clip.mp4", html)
        self.assertIn("第一篇", (result.folder / "archive.md").read_text())

    def test_direct_next_only(self):
        result = self.crawl(
            {ROOT: page('<main>正文 <a href="/other">相关内容</a></main>')}, 10, scope="next"
        )
        self.assertEqual(result.pages, 1)
        self.assertEqual(len(self.client.visited), 2)

    def test_gallery_resolution_local_and_deduplicated(self):
        pic1, pic2, pic3 = png("pink"), png("blue"), png("green")
        inline = base64.b64encode(pic3[2]).decode()
        body = f"""<h1>画廊</h1><img data-original="/full.jpg" src="/thumbnail.jpg" alt="原图">
        <img data-src="/also.jpg"><img srcset="{CDN}small 250w, {CDN}large 1000w" src="bad">
        <img src="data:image/png;base64,{inline}"><img src="/full.jpg">
        <video poster="/poster.jpg"><source src="/v.mp4"></video>"""
        result = self.crawl(
            {
                ROOT: page(body),
                ROOT + "full.jpg": pic1,
                ROOT + "also.jpg": pic1,
                CDN + "large": pic2,
            }
        )
        self.assertEqual((result.status, result.images), ("done", 3))
        self.assertEqual(
            self.client.visited,
            [
                ROOT + "robots.txt",
                ROOT,
                ROOT + "full.jpg",
                ROOT + "also.jpg",
                CDN + "robots.txt",
                CDN + "large",
            ],
        )
        meta = json.loads((result.folder / "manifest.json").read_text())
        self.assertTrue(meta["pages"][0]["gallery"])
        html = BeautifulSoup((result.folder / "index.html").read_text(), "html.parser")
        self.assertEqual(len(html.select(".grid img")), 3)
        for img in html.find_all("img"):
            self.assertTrue(img["src"].startswith("images/"))
            self.assertTrue((result.folder / img["src"]).is_file())
        self.assertNotIn("data:image/", str(meta))

    def test_only_text_has_no_images_or_scripts(self):
        body = """<main><h1>小记</h1><img src="/x.png"><a href="javascript:void(0)">日记</a>
                <iframe src="/external"></iframe><p><b>字</b></p></main>"""
        result = self.crawl({ROOT: page(body)}, mode="text")
        self.assertEqual(result.images, 0)
        self.assertEqual(self.client.visited, [ROOT + "robots.txt", ROOT])
        html = (result.folder / "index.html").read_text()
        self.assertNotIn("javascript:", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("<iframe", html)

    def test_body_image_with_large_link_and_caption(self):
        result = self.crawl(
            {
                ROOT: page('<main>正文<a href="/full.jpg"><img src="/tiny" alt="花"></a></main>'),
                ROOT + "full.jpg": png("red"),
            }
        )
        self.assertEqual(result.images, 1)
        self.assertNotIn(ROOT + "tiny", self.client.visited)
        self.assertIn("![花](images/", (result.folder / "archive.md").read_text())

    def test_robots_restrictions_on_page_and_cdn(self):
        result = self.crawl(
            {
                ROOT: page(f'<p>文</p><img src="{CDN}x.jpg">'),
                CDN + "robots.txt": (200, {}, b"User-agent: *\nDisallow: /x.jpg\n"),
            }
        )
        self.assertEqual((result.pages, result.images), (1, 0))
        self.assertNotIn(CDN + "x.jpg", self.client.visited)
        self.assertIn("robots.txt", result.notes[0]["reason"])
        for robots in [(200, {}, b"User-agent: *\nDisallow: /"), (503, {}, b"")]:
            result = self.crawl({ROOT + "robots.txt": robots})
            self.assertIsNone(result.folder)
            self.assertNotIn(ROOT, self.client.visited)

    def test_noarchive_and_nofollow(self):
        result = self.crawl(
            {ROOT: page('<meta name="robots" content="NOARCHIVE"><main>不收录</main>')}
        )
        self.assertEqual(result.status, "error")
        self.assertIsNone(result.folder)
        result = self.crawl(
            {ROOT: page('<p>内容</p><a href="p2">下一页</a>', **{"x-robots-tag": "nofollow"})}, 3
        )
        self.assertEqual(result.pages, 1)
        self.assertNotIn(ROOT + "p2", self.client.visited)

    def test_challenge_import_is_explicit_and_does_not_retry(self):
        first = page('第一篇<a href="p2" rel="next">下一页</a>')
        pending = page("<title>Just a moment...</title>Verify you are human", 403)
        calls = []

        def manual(url, reason):
            calls.append((url, reason))
            return "<main>已手动确认的正文</main>"

        result = self.crawl({ROOT: first, ROOT + "p2": pending}, 2, manual=manual)
        self.assertEqual((result.pages, len(calls)), (2, 1))
        self.assertEqual(self.client.visited.count(ROOT + "p2"), 1)
        self.assertIn("已手动确认的正文", (result.folder / "archive.md").read_text())
        self.assertNotIn("Verify you are human", (result.folder / "index.html").read_text())
        result = self.crawl({ROOT: pending}, manual=lambda *_: None)
        self.assertIsNone(result.folder)
        result = self.crawl({ROOT: page("Access denied", 403)}, manual=manual)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(result.folder)

    def test_interrupted_gallery_is_readable(self):
        def report(data):
            if data["images"] == 1:
                self.client.stop.set()

        result = self.crawl(
            {
                ROOT: page('<img src="a"><img src="b"><img src="c">'),
                ROOT + "a": png("grey"),
                ROOT + "b": png("blue"),
            },
            mode="images",
            report=report,
        )
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.pages, 1)
        self.assertTrue((result.folder / "index.html").exists())

    def test_gb18030_and_jump_to_other_host(self):
        markup = '<meta charset="GB2312"><p>中文长文</p><a href="next">下一页</a>'
        result = self.crawl(
            {
                ROOT: (200, {}, markup.encode("gb18030")),
                ROOT + "next": (302, {"location": CDN}, b""),
            },
            2,
        )
        self.assertIn("中文长文", (result.folder / "index.html").read_text())
        self.assertNotIn(CDN, self.client.visited)
        self.assertEqual(result.pages, 1)

    def test_limits_and_private_addresses(self):
        for invalid in [
            "file:///etc/passwd",
            "http://localhost/",
            "http://127.0.0.1/",
            "http://[::1]/",
            "http://169.254.169.254/",
            "https://user:pass@example.org/",
            "http://192.168.1.2/",
        ]:
            with self.assertRaises(Skip):
                normalize(invalid)
        with patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", ("10.0.0.5", 80))]):
            with self.assertRaises(Skip):
                resolve("example.org", 80)
        for n in (0, True, 101, 1.5):
            with self.assertRaises(Skip):
                Options(ROOT, n)
        self.assertEqual(normalize("example.org/这是#顶部"), ROOT + "%E8%BF%99%E6%98%AF")

    def test_rate_limit_no_retry(self):
        result = self.crawl({ROOT: page("slow down", 429)}, 5)
        self.assertIsNone(result.folder)
        self.assertEqual(self.client.visited.count(ROOT), 1)
        self.assertIn("频率", result.message)
