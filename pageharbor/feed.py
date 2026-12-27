"""Recognize new items in a live list without treating cosmetic changes as pages."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .catalog import MONEY, is_1688, picture_info, product_card, public_link
from .extract import directives, get_sources, link_key
from .network import MAX_PAGE, Reply, Skip

ITEMS = (
    "article, [role=article], [role=listitem], li, .feed-item, .list-item, .quote, .post-item, "
    ".product-card, .offer-item, .goods-item, [data-offer-id], [data-product-id]"
)


def _plain(value):
    return re.sub(r"\s+", "", value or "").casefold()[:240]


def _product_keys(img, base):
    info = picture_info(img, base, img.get("alt", ""))
    keys = set()
    if item := info.get("product_id"):
        keys.add("product:" + item)
    title = _plain(info.get("title") or img.get("alt"))
    shop = urlsplit(info.get("seller_url", "")).hostname or _plain(info.get("seller"))
    if len(title) >= 5:
        keys.add(f"title:{shop}:{title}")
    for url in get_sources(img, base):
        if not url.startswith("http"):
            continue
        path = urlsplit(url).path
        if re.search(r"placeholder|transparent|loading\.|/blank\.|/spacer\.", path, re.I):
            continue
        if is_1688(base):
            # The same public product image can have several thumbnail sizes.
            match = re.search(r"/(O1CN[a-zA-Z0-9]+_!!\d+)", path)
            if match:
                keys.add("photo:" + match[1])
                break
        if not keys:
            keys.add("image:" + urlsplit(url).netloc + path)
        break
    return keys


def _remember(keys: set[str], known: set[str]) -> bool:
    """Different offers may share a photo. Match by ID once one is available."""
    item = next((key for key in keys if key.startswith("product:")), None)
    if item:
        fresh = item not in known and not any("pending:" + key in known for key in keys)
        known.difference_update("pending:" + key for key in keys)
    else:
        fresh = known.isdisjoint(keys)
        if fresh and not any(
            key.startswith(("quote:", "link:", "article:", "item:")) for key in keys
        ):
            known.update("pending:" + key for key in keys)
    known.update(keys)
    return fresh


def _records(soup, base, generic):
    for node in soup.select("header,nav,footer,aside,form,[hidden],[aria-hidden=true],dialog"):
        node.decompose()
    emitted = set()
    for image in soup.find_all("img", limit=1200):
        node = product_card(image)
        if node is None or id(node) in emitted:
            continue
        if "main-img" not in image.get("class", []) and node.select_one("img.main-img"):
            continue
        text = node.get_text(" ", strip=True)
        if not (
            MONEY.search(text)
            or node.has_attr("data-offer-id")
            or image.has_attr("data-ph-offer-id")
        ):
            continue
        keys = _product_keys(image, base)
        if keys:
            emitted.add(id(node))
            yield keys, node
    if not generic:
        return
    # A list may be virtualized: identical item counts do not imply identical records.
    for node in soup.select(ITEMS)[:750]:
        if id(node) in emitted or node.select_one(
            "article, [role=article], .feed-item, .list-item, .product-card, .offer-item"
        ):
            continue
        if any(id(parent) in emitted for parent in node.parents):
            continue
        text = _plain(node.get_text(" ", strip=True))
        first = node.find("a", href=True)
        link = public_link(first["href"], base) if first else ""
        if "quote" in node.get("class", []) and (content := node.select_one(".text, blockquote")):
            key = "quote:" + _plain(content.get_text(" ", strip=True))
        elif link and link_key(link) != link_key(base):
            key = "link:" + link_key(link)
        elif item := node.get("data-product-id") or node.get("data-offer-id"):
            key = "item:" + str(item)[:128]
        elif len(text) >= 12 and node.name == "article":
            key = "article:" + text
        else:
            continue
        emitted.add(id(node))
        yield {key}, node


@dataclass
class FeedCursor:
    """One cursor per requested URL. Only the live DOM can supply another batch."""

    url: str
    generic: bool = False
    keys: set[str] = field(default_factory=set)
    batch: int = 1
    title: str = ""
    reason: str = ""
    new_items: int = 0
    first_items: int = 0
    interrupted: bool = False
    rules: set[str] = field(default_factory=set)
    pending: list[str] = field(default_factory=list)

    @property
    def growth(self) -> int:
        # Large shop grids often finish painting a few cards after first load.
        # A small change merits one more step, not immediately a whole batch.
        return 1 if self.generic else max(1, min(6, self.first_items // 6))

    def initial(self, markup: str) -> bool:
        soup = BeautifulSoup(markup, "html.parser")
        self.rules = directives(soup, Reply(self.url, 200, {}, b""))
        if self.rules.intersection({"noarchive", "none", "nofollow"}):
            self.reason = "页面要求不继续跟随"
            return False
        self.title = soup.title.get_text(" ", strip=True)[:170] if soup.title else ""
        total = 0
        for keys, _ in _records(soup, self.url, self.generic):
            if _remember(keys, self.keys):
                total += 1
        self.first_items = total
        if total < (1 if self.generic else 2):
            self.reason = "没有识别到可滚动的列表"
            return False
        return True

    def delta(self, markup: str, *, collect_more=False) -> str | None:
        soup = BeautifulSoup(markup, "html.parser")
        self.rules.update(directives(soup, Reply(self.url, 200, {}, b"")))
        if self.rules.intersection({"noarchive", "none", "nofollow"}):
            raise Skip("页面要求停止跟随或归档，已停止滚动。")
        added = self.pending.copy()
        known = self.keys.copy()
        for keys, node in _records(soup, self.url, self.generic):
            if _remember(keys, known):
                added.append(str(node))
        if not added or (collect_more and len(added) < self.growth):
            # Keep these rows even if a virtualized grid drops them on the next scroll.
            self.pending = added
            self.keys = known
            return None
        title = self.title or urlsplit(self.url).netloc
        robots = "noimageindex" if "noimageindex" in self.rules else ""
        html = (
            f'<html><head><meta name="robots" content="{robots}">'
            f"<title>{escape(title)} · 第 {self.batch + 1} 批</title></head>"
            f"<body><main>{''.join(added)}</main></body></html>"
        )
        if len(html.encode()) > MAX_PAGE:
            raise Skip("新增内容超过单页大小上限，已保留此前内容。")
        self.keys = known
        self.pending.clear()
        self.batch += 1
        self.new_items = len(added)
        return html
