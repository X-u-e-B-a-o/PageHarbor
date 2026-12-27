"""Multi-page limits are goals, not a reason to relabel the first screen."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from bs4 import BeautifulSoup

from pageharbor.catalog import catalog_links
from pageharbor.crawl import Job, Options
from pageharbor.feed import FeedCursor
from pageharbor.network import Client, Reply, Skip

HOME = "https://www.1688.com/"
OFFER = "https://detail.1688.com/offer/12345678901.html"
SHOP = "https://shop123.1688.com/"


class LocalSite(Client):
    def __init__(self, routes):
        super().__init__(Event())
        self.routes = routes
        self.visited = []

    def _get(self, url, kind):
        self.visited.append(url)
        page = self.routes[url]
        if isinstance(page, Reply):
            return page
        return Reply(url, 200, {"content-type": "text/html; charset=utf-8"}, page.encode())


def listing(ids):
    content = "".join(
        f'<div class="product-card" data-offer-id="{n}"><img src="/item-{n}.jpg">'
        f'<h3>示例商品 {n}</h3><span>¥12.8</span><a href="{SHOP}">示例用品公司</a></div>'
        for n in ids
    )
    return "<title>示例列表</title><main>" + content + "</main>"


class Pagination(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = Path(self.temp.name)

    def run_site(self, routes, scope="site", pages=3, **kwargs):
        self.client = LocalSite(routes)
        job = Job(Options(HOME, pages, "text", scope), self.out, client=self.client, **kwargs)
        result = job.run()
        self.manifest = json.loads((result.folder / "manifest.json").read_text())
        return result

    def test_no_link_is_partial_even_without_http_failures(self):
        r = self.run_site({HOME: "<main>Home only</main>"})
        self.assertEqual((r.status, r.pages, len(r.notes)), ("partial", 1, 0))
        self.assertIn("1 / 3", r.message)
        self.assertEqual(self.manifest["requested_pages"], 3)

    def test_store_and_product_are_traversed_only_when_selected(self):
        home = f'<main>列表<a href="http://shop123.1688.com/?tracelog=t">示例公司</a><a href="{OFFER}?spm=x">商品</a></main>'
        routes = {HOME: home, OFFER: "<main>Detail</main>", SHOP: "<main>Shop</main>"}
        r = self.run_site(routes)
        self.assertEqual((r.status, r.pages, r.catalog_pages), ("done", 3, 2))
        self.assertEqual(self.client.visited, [HOME, OFFER, SHOP])
        self.assertEqual([p["kind"] for p in self.manifest["pages"]], ["page", "product", "shop"])
        for scope in ("feed", "next"):
            result = self.run_site(routes, scope)
            self.assertEqual((result.status, result.pages), ("partial", 1))
            self.assertEqual(self.client.visited, [HOME])

    def test_follow_only_public_catalog_urls(self):
        soup = BeautifulSoup(
            """<main>
          <a href="https://payment.1688.com/">示例商店</a>
          <a href="https://shop123.1688.com/logout">示例商店</a>
          <a href="https://other.example.org/">示例公司</a>
          <a href="https://shop123.1688.com.invalid/">示例商店</a>
          <a href="https://shop123.1688.com/?token=abc">示例商店</a>
          <a href="https://login.1688.com/">示例商店</a>
          <a href="https://shop123.1688.com/" rel=nofollow>示例商店</a>
          <a href="https://detail.1688.com/offer/23456789012.html" rel=nofollow>
           <img data-ph-offer-id="23456789012" src="a.png"></a>
          <img data-ph-offer-id="12345678901" src="b.png">
        </main>""",
            "html.parser",
        )
        self.assertEqual(catalog_links(soup, HOME), [OFFER])
        self.assertEqual(catalog_links(soup, "https://another.example.org/"), [])

    def test_store_redirect_cannot_widen_scope(self):
        r = self.run_site(
            {
                HOME: f'<p>列表</p><a href="{SHOP}">店铺</a>',
                SHOP: Reply(SHOP, 302, {"location": "https://other.1688.com/"}, b""),
            }
        )
        self.assertEqual((r.status, r.pages), ("partial", 1))
        self.assertEqual(self.client.visited, [HOME, SHOP])

    def test_nofollow_page_does_not_advance(self):
        r = self.run_site(
            {HOME: '<meta name="robots" content="nofollow">' + listing([12345678901])}
        )
        self.assertEqual(self.client.visited, [HOME])
        self.assertIn("nofollow", r.message)

    def test_three_batches_have_only_new_records(self):
        a, b, c, d = 12345678901, 12345678902, 12345678903, 12345678904
        chunks = iter([listing([a, b, c]), listing([c, d])])
        r = self.run_site(
            {HOME: '<script src="/app.js"></script><div id="root"></div>'},
            manual=lambda *_: listing([a, b]),
            advance=lambda _, cursor: cursor.delta(next(chunks)),
        )
        self.assertEqual((r.status, r.pages, r.extra_batches), ("done", 3, 2))
        self.assertEqual(self.client.visited, [HOME])
        self.assertEqual(self.manifest["web_pages"], 1)
        self.assertEqual([p["batch"] for p in self.manifest["pages"]], [1, 2, 3])
        self.assertEqual([p["new_items"] for p in self.manifest["pages"]], [2, 1, 1])
        html = (r.folder / "index.html").read_text()
        for n in (a, b, c, d):
            self.assertEqual(html.count(f"示例商品 {n}"), 1)

    def test_no_new_card_is_not_a_page_and_feed_stays_on_site(self):
        base = listing([12345678901, 12345678902])
        result = self.run_site(
            {HOME: base},
            scope="feed",
            manual=lambda *_: base,
            advance=lambda _, cursor: cursor.delta("<p>updated ad</p>" + base),
        )
        self.assertEqual((result.status, result.pages, result.extra_batches), ("partial", 1, 0))
        self.assertEqual(self.client.visited, [HOME])

    def test_denied_new_batch_remains_unrecorded(self):
        cursor = FeedCursor(HOME)
        self.assertTrue(cursor.initial(listing([12345678901, 12345678902])))
        with self.assertRaises(Skip):
            cursor.delta("<meta name=robots content=noarchive>" + listing([12345678903]))
        self.assertEqual(cursor.batch, 1)

    def test_explicit_next_precedes_stores(self):
        url = HOME + "index?page=2"
        r = self.run_site(
            {
                HOME: f'<main>主页<a href="{SHOP}">店铺</a><a href="{url}">下一页</a></main>',
                url: "<main>next</main>",
            },
            pages=2,
        )
        self.assertEqual((r.pages, r.status), (2, "done"))
        self.assertEqual(self.client.visited, [HOME, url])

    def test_distinct_offers_may_share_a_title_and_a_photo(self):
        def item(sku):
            return (
                f'<article data-offer-id="{sku}"><img src="same.jpg">'
                "<h3>同名的商品标题</h3><span>¥12.8</span></article>"
            )

        a, b, c = (item(x) for x in [12345678901, 12345678902, 12345678903])
        cursor = FeedCursor(HOME)
        self.assertTrue(cursor.initial(a + b))
        self.assertEqual(cursor.first_items, 2)
        self.assertIsNone(cursor.delta(b + a))
        content = cursor.delta(c + b + a)
        self.assertIn("12345678903", content)
        self.assertEqual(cursor.new_items, 1)
        self.assertNotIn("12345678902", content)

    def test_interrupted_scroll_never_starts_a_linked_product(self):
        def stop(_, cursor):
            cursor.interrupted = True
            cursor.reason = "已停止滚动"
            return None

        base = listing([12345678901, 12345678902])
        r = self.run_site(
            {HOME: "<script src='/app.js'></script><div id='root'></div>"},
            manual=lambda *_: base,
            advance=stop,
        )
        self.assertEqual(self.client.visited, [HOME])
        self.assertEqual((r.status, r.pages), ("partial", 1))
        self.assertIn("已停止滚动", r.message)

    def test_only_a_genuine_new_list_item_counts(self):
        cursor = FeedCursor("https://example.org/", generic=True)
        initial = "<article>First news article title</article>"
        self.assertTrue(cursor.initial(initial))
        self.assertIsNone(cursor.delta(initial + "<nav><li><a href='/new'>Menu</a></li></nav>"))
        added = cursor.delta("<article>Second news article title</article>")
        self.assertIn("Second news", added)
        self.assertNotIn("First news", added)
        self.assertEqual(cursor.batch, 2)

    def test_nofollow_during_scroll_stops_link_fallback(self):
        base = listing([12345678901, 12345678902])
        r = self.run_site(
            {HOME: "<script src='/app.js'></script><div id='root'></div>"},
            manual=lambda *_: base,
            advance=lambda _, cursor: cursor.delta("<meta name=robots content=nofollow>" + base),
        )
        self.assertEqual(self.client.visited, [HOME])
        self.assertEqual((r.status, r.pages), ("partial", 1))

    def test_late_cards_join_next_load_but_last_short_batch_is_kept(self):
        start = 12345678900
        cursor = FeedCursor(HOME)
        self.assertTrue(cursor.initial(listing(range(start, start + 24))))
        single = listing([start + 24])
        self.assertIsNone(cursor.delta(single, collect_more=True))
        self.assertEqual(cursor.batch, 1)
        batch = cursor.delta(listing(range(start + 25, start + 30)), collect_more=True)
        self.assertEqual((cursor.new_items, cursor.batch), (6, 2))
        self.assertIn(f"示例商品 {start + 24}", batch)
        last = listing([start + 30])
        self.assertIsNone(cursor.delta(last, collect_more=True))
        self.assertIsNotNone(cursor.delta(last))
        self.assertEqual((cursor.new_items, cursor.batch), (1, 3))
