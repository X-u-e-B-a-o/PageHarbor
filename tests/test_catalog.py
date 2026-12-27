"""The local file, public image URL and product URL are different resources."""

import csv
import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from PIL import Image

from pageharbor.catalog import picture_info
from pageharbor.crawl import Job, Options
from pageharbor.desktop import Desktop
from pageharbor.extract import extract
from pageharbor.network import Client, Reply, Skip, response_stream

SITE = "https://www.1688.com/"
URL = "https://detail.1688.com/offer/12345678901.html"


def info(body, site=SITE):
    return picture_info(BeautifulSoup(body, "html.parser").img, site)


def image_bytes(color):
    buffer = BytesIO()
    Image.new("RGB", (128, 128), color).save(buffer, "PNG")
    return buffer.getvalue()


class Catalog(unittest.TestCase):
    def test_direct_product_nearby_shop_and_price(self):
        result = info("""<article class=product><a href="//detail.1688.com/offer/12345678901.html?spm=one">
        <img src="a.jpg"></a><h3>秋季新品</h3>
        <div><span>¥</span><span>36</span><span>.8</span></div>
        <a href="https://shop123.1688.com/?traceId=a">示例有限公司</a></article>""")
        self.assertEqual(result["target_url"], URL)
        self.assertEqual(result["product_id"], "12345678901")
        self.assertEqual(result["seller_url"], "https://shop123.1688.com/")
        self.assertEqual(result["seller"], "示例有限公司")
        self.assertEqual(result["title"], "秋季新品")
        self.assertEqual(result["price"], "¥36.80")

    def test_sibling_link_public_id_and_placeholder(self):
        result = info(
            '<li><img src="a"><a href="/products/red">red</a></li>', "https://example.org/"
        )
        self.assertEqual(result["target_url"], "https://example.org/products/red")
        self.assertEqual(result["link_kind"], "product")
        result = info('<div data-offer-id="12345678901"><img src="a"></div>')
        self.assertEqual(result["target_url"], URL)
        img = '<img data-ph-offer-id="12345678901" data-rendered-src="/large.jpg" src="data:image/gif;base64,AAAA">'
        doc = extract(Reply(SITE, 200, {}, b""), img, "auto")
        self.assertEqual(doc.pictures[0].sources[0], SITE + "large.jpg")
        self.assertEqual(doc.pictures[0].info["target_url"], URL)

    def test_no_inference_from_shop_image_number_or_another_item(self):
        for fragment in [
            '<img src="/abc_!!12345678901-0-cib.jpg">',
            '<a href="https://shop12345678901.1688.com"><img src="a"></a>',
            '<a href="big.jpg"><img src="a"></a>',
            '<div><div><img src="x"></div><div><a href="/offer/12345678901.html"><img src="y"></a></div></div>',
            '<li><img src="x"><a href="/offer/12345678901.html">a</a><a href="/offer/12345678902.html">b</a></li>',
            '<div data-seller-id="12345678901"><img src="x"></div>',
        ]:
            self.assertNotIn("target_url", info(fragment), fragment)
        self.assertNotIn(
            "target_url", info('<img data-ph-offer-id="12345678901">', "https://example.org/")
        )

    def test_badge_does_not_break_or_take_the_product_link(self):
        body = """<title>示例鞋业有限公司店铺推荐</title>
        <main><div data-offer-id="12345678901"><img src="/shoe.jpg">
        <span><img src="/a-tps-104-56.png"></span><h2>冬季短靴</h2>
        <div>¥ 36 .8</div></div></main>"""
        doc = extract(Reply("https://shop123.1688.com/", 200, {}, b""), body, "auto")
        self.assertEqual(doc.pictures[0].info["target_url"], URL)
        self.assertEqual(doc.pictures[0].info["seller"], "示例鞋业有限公司")
        self.assertEqual(doc.pictures[0].info["price"], "¥36.80")
        self.assertFalse(doc.pictures[1].info)

    def test_no_unsafe_actions_in_links(self):
        for link in (
            "javascript:alert(1)",
            "file:///tmp/notes",
            "/buy-now",
            "/x?token=abcd",
            "/x?auth%6frization=a",
            "/watch.mp4",
            "/login",
            "https://127.0.0.1/",
        ):
            self.assertNotIn("target_url", info(f'<a href="{link}"><img src="a"></a>'), link)

    def test_reader_handles_distinct_products_for_same_asset(self):
        html = """<main><article class=product><h2>=2+5</h2>
        <a href="/products/one"><img src="/same.png"></a><span>¥12</span></article>
        <article class=product><h2>第二件商品 &amp; &lt;新品&gt;</h2>
        <a href="/products/two"><img src="/same.png"></a><span>¥21</span></article></main>"""
        data = image_bytes("blue")

        def fetch(url, kind="page", site=""):
            return Reply(url, 200, {}, html.encode() if kind == "page" else data)

        with (
            TemporaryDirectory() as folder,
            patch.object(Client, "fetch", side_effect=fetch) as get,
        ):
            result = Job(Options("https://example.org/", mode="images"), Path(folder)).run()
            self.assertEqual((result.images, get.call_count), (1, 2))
            dest = result.folder
            rows = json.loads((dest / "manifest.json").read_text())["image_index"]
            self.assertEqual([x["number"] for x in rows], [1, 1])
            self.assertEqual(rows[0]["file"], rows[1]["file"])
            page = BeautifulSoup((dest / "images.html").read_text(), "html.parser")
            self.assertEqual(len(page.select("#image-0001 img")), 1)
            self.assertIn("第二件商品 & <新品>", page.get_text())
            self.assertIsNone(page.find("script"))
            self.assertEqual(len(page.select('a[href*="/products/"]')), 2)
            with (dest / "images.csv").open(encoding="utf-8-sig") as file:
                table = list(csv.DictReader(file))
            self.assertEqual(table[0]["标题"], "'=2+5")
            self.assertEqual(table[1]["商品或相关链接"], "https://example.org/products/two")
            for name in ("archive.md", "index.html", "images.html"):
                output = (dest / name).read_text()
                for item in ("one", "two"):
                    self.assertIn("https://example.org/products/" + item, output)

    def test_new_index_button_opens_only_its_own_file(self):
        with TemporaryDirectory() as folder, patch("pageharbor.desktop.reveal") as reveal:
            d = Desktop()
            d._folder = Path(folder)
            index = d._folder / "images.html"
            with self.assertRaises(Skip):
                d._act("imageIndex", {})
            index.write_text("test")
            d._act("imageIndex", {"path": "arbitrary"})
            reveal.assert_called_once_with(index)

    def test_rejected_image_returns_its_connection_slot(self):
        pool = Mock()
        response = pool.urlopen.return_value
        with self.assertRaises(Skip), response_stream(pool, "GET", "/huge.png"):
            raise Skip("Oversize")
        response.close.assert_called_once()
        response.release_conn.assert_called_once()

    def test_concurrent_results_still_use_dom_order(self):
        second_done = Event()
        first_started = Event()
        calls = []
        lock = Lock()
        data1, data2 = image_bytes("red"), image_bytes("blue")

        def fetch(url, kind="page", site=""):
            if kind == "page":
                return Reply(url, 200, {}, b'<img src="/one"><img src="/two"><img src="/one">')
            with lock:
                calls.append(url)
            if url.endswith("/one"):
                first_started.set()
                if not second_done.wait(3):
                    raise AssertionError("serialized downloads")
                return Reply(url, 200, {}, data1)
            if not first_started.wait(3):
                raise AssertionError("first worker not started")
            second_done.set()
            return Reply(url, 200, {}, data2)

        with TemporaryDirectory() as folder, patch.object(Client, "fetch", side_effect=fetch):
            result = Job(Options(SITE, mode="images"), Path(folder)).run()
            self.assertEqual(result.images, 2, result.message)
            self.assertEqual(len(calls), 2)
            files = sorted((result.folder / "images").iterdir())
            self.assertEqual([f.read_bytes() for f in files], [data1, data2])
            self.assertEqual([f.name[:4] for f in files], ["0001", "0002"])
