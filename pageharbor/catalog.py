"""Relate an image to its own public link before the page is simplified."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from bs4 import Tag

from .network import MEDIA, Skip, is_auth_url, normalize

OFFER = re.compile(r"^/offer/([1-9]\d{5,18})(?:\.html?)?/?$", re.I)
PRODUCT = re.compile(r"/(?:offers?|products?|goods|items?|dp|sku|shop/products|p)/[^/]+", re.I)
NON_LINK = re.compile(r"\.(?:avif|bmp|gif|jpe?g|png|svg|ico|webp|exe|zip|dmg)$", re.I)
ACTION = re.compile(
    r"(?:^|/)(?:login|logout|signout|signin|cart|checkout|delete|unsubscribe|payment|buy-now)(?:[./?]|$)"
    r"|[?&](?:action=(?:delete|remove|logout|unsubscribe)|add-to-cart=)",
    re.I,
)
TRACKING = re.compile(r"^(?:utm_\w+|spm|traceId|tracelog|fbclid|gclid|_t|scm|trackId)=", re.I)
PRIVATE = re.compile(
    r"^(?:code|token|.*_token|session_?id|password|authorization|ticket|authcode)=", re.I
)
MONEY = re.compile(r"([¥￥$€£])\s*(\d{1,8}(?:,\d{3})*)(?:\s*\.\s*(\d{1,2}))?")
SHOP = re.compile(r"(?:company|seller|vendor|store[-_]?name|shop[-_]?name)", re.I)
CARD = re.compile(r"(?:^|[-_ ])(?:offer|product|goods|item|sku)(?:$|[-_ ]|card|item)", re.I)


def public_link(raw: str, base: str) -> str:
    """A clickable public page, never a script or the larger image itself."""
    if not isinstance(raw, str) or not raw.strip() or raw.strip().startswith("#"):
        return ""
    try:
        url = normalize(raw, base)
    except Skip:
        return ""
    parts = urlsplit(url)
    path = unquote(parts.path)
    if NON_LINK.search(path) or MEDIA.search(path) or ACTION.search(unquote(url)):
        return ""
    args = parts.query.split("&")
    if any(PRIVATE.search(unquote(arg)) for arg in args):
        return ""
    if parts.hostname == "detail.1688.com" and (match := OFFER.fullmatch(path)):
        return offer_url(match[1])
    clean = "&".join(arg for arg in args if not TRACKING.match(arg))
    return parts._replace(query=clean).geturl()


def offer_url(number):
    return f"https://detail.1688.com/offer/{number}.html"


def is_1688(base: str) -> bool:
    host = urlsplit(base).hostname or ""
    return host == "1688.com" or host.endswith(".1688.com")


def shop_link(url: str, label="", classes="") -> bool:
    p = urlsplit(url)
    host = p.hostname or ""
    if host == "detail.1688.com":
        return False
    if (
        is_1688(url)
        and p.path in ("/", "/page/index.htm", "/page/index.html")
        and (host.startswith("shop") or re.search(r"(公司|商行|厂|店|经营部|工作室)$", label))
    ):
        return True
    return bool(SHOP.search(classes) or re.match(r"/(?:stores?|shops?|sellers?|vendors?)/", p.path))


def product_link(url: str) -> bool:
    p = urlsplit(url)
    return bool(
        PRODUCT.search(p.path)
        or re.search(r"(?:^|&)(?:productid|offerid|item_id)=\d+", p.query, re.I)
        or (p.hostname in {"item.taobao.com", "detail.tmall.com"} and p.path == "/item.htm")
        or (p.hostname == "item.jd.com" and re.match(r"/\d+\.html$", p.path))
    )


def price_of(text: str) -> str:
    if not (m := MONEY.search(text)):
        return ""
    cents = m[3].ljust(2, "0") if m[3] else "00"
    return m[1].replace("￥", "¥") + m[2] + "." + cents


def clean_text(value: str, limit=240) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _class(el: Tag) -> str:
    return " ".join(el.get("class", []))


def _badge(image: Tag) -> bool:
    if re.search(r"(?:^|[\s_-])(?:badge|icon|logo)(?:$|[\s_-])", _class(image), re.I):
        return True
    dims = re.search(r"-tps-(\d{1,4})-(\d{1,4})(?:\.|_)", image.get("src", ""))
    width, height = dims.groups() if dims else (image.get("width", ""), image.get("height", ""))
    return bool(
        re.fullmatch(r"\d{1,4}", width)
        and re.fullmatch(r"\d{1,4}", height)
        and max(int(width), int(height)) <= 130
        and min(int(width), int(height)) <= 64
    )


def _separate_images(node: Tag) -> bool:
    possible = node.find_all("img", limit=7)
    return len(possible) >= 7 or sum(not _badge(child) for child in possible) > 1


def product_card(image: Tag) -> Tag | None:
    """Never borrow a price, product number or title from a neighbouring card."""
    node = image.parent
    best = None
    for _ in range(9):
        if not node or node.name in ("html", "body", "main", "[document]"):
            break
        if _separate_images(node):
            break
        content = node.get_text(" ", strip=True)
        if len(content) > 1000:
            break
        if (
            CARD.search(_class(node))
            or node.has_attr("data-offer-id")
            or node.has_attr("data-offerid")
            or "schema.org/Product" in node.get("itemtype", "")
            or MONEY.search(content)
        ):
            best = node
            if MONEY.search(content) and len(content) > 12:
                break
        elif node.name in ("li", "article", "figure"):
            best = node
            break
        elif node.find("a", href=re.compile(r"/(?:offer|products?|dp|p|item)/", re.I)):
            best = node
        node = node.parent
    return best


def _title(card: Tag, fallback: str) -> str:
    for el in card.select(
        '[itemprop="name"], [class*="title" i], h2, h3, h4, p[title], figcaption'
    ):
        label = clean_text(el.get("title") or el.get_text(" ", strip=True))
        if label and not MONEY.search(label):
            return label
    if fallback:
        return fallback
    for label in card.stripped_strings:
        if (
            len(label) >= 8
            and not MONEY.search(label)
            and not re.search(r"(?:回头率|已售|有限公司$)", label)
        ):
            return clean_text(label)
    return ""


def describe_link(raw: str, base: str, kind: str = "anchor") -> dict:
    url = public_link(raw, base)
    if not url:
        return {}
    if shop_link(url):
        return {"seller_url": url}
    info = {
        "target_url": url,
        "link_kind": "product" if product_link(url) else "page",
        "matched_by": kind,
    }
    parts = urlsplit(url)
    if parts.hostname == "detail.1688.com" and (m := OFFER.fullmatch(parts.path)):
        info["product_id"] = m[1]
    return info


def picture_info(image: Tag, base: str, caption: str = "") -> dict:
    result = {}
    direct = image.find_parent("a", href=True)
    if direct:
        result.update(describe_link(direct.get("href", ""), base))
    if _badge(image):
        return result
    if title := clean_text(image.get("data-ph-title", "")):
        result["title"] = title
    card = product_card(image)
    if card:
        body = card.get_text(" ", strip=True)
        label = result.get("title") or _title(card, clean_text(caption))
        if label:
            result["title"] = label
        if price := price_of(body):
            result["price"] = price
        items = set()
        for a in card.find_all("a", href=True, limit=15):
            href = public_link(a["href"], base)
            if not href:
                continue
            text = clean_text(a.get_text(" ", strip=True), 120)
            if shop_link(href, text, _class(a)):
                result["seller_url"] = href
                if text:
                    result["seller"] = text
            elif product_link(href):
                items.add(href)
        if len(items) == 1 and result.get("link_kind") != "product":
            result.update(describe_link(items.pop(), base, "card_link"))
    if not result.get("target_url") or result.get("link_kind") != "product":
        node = image
        for _ in range(9):
            for attr in (
                "data-offer-url",
                "data-product-url",
                "data-href",
                "data-link",
                "data-detail-url",
            ):
                link = describe_link(node.get(attr, ""), base, "card_attribute")
                if link.get("link_kind") == "product":
                    result.update(link)
                    return result
            if is_1688(base):
                for attr in ("data-offer-id", "data-offerid", "offerid", "data-ph-offer-id"):
                    value = node.get(attr, "")
                    if re.fullmatch(r"[1-9]\d{5,18}", value):
                        method = "rendered_offer" if attr == "data-ph-offer-id" else "offer_id"
                        result.update(describe_link(offer_url(value), base, method))
                        return result
            if (
                node is card
                or not node.parent
                or node.parent.name in ("[document]", "html", "body", "main")
            ):
                break
            node = node.parent
            if _separate_images(node):
                break
    return result


CATALOG_HOSTS = {"www.1688.com", "1688.com", "s.1688.com"}
RESERVED = {
    "www",
    "s",
    "detail",
    "work",
    "trade",
    "order",
    "cart",
    "pay",
    "member",
    "account",
    "user",
    "passport",
    "login",
    "buy",
    "sell",
    "my",
    "air",
    "sale",
    "global",
    "pages-fast",
    "help",
    "service",
    "auth",
    "oauth",
    "secure",
    "admin",
    "payment",
    "security",
    "credit",
    "i",
    "m",
    "qr",
    "cashier",
    "register",
    "mind",
    "profile",
    "buyer",
    "seller",
    "wallet",
}


def marketplace(url: str) -> bool:
    return urlsplit(url).hostname in CATALOG_HOSTS


def catalog_target(url: str, label="", classes="") -> str:
    """Validate an individual item or store URL. This is not a general subdomain rule."""
    if not url or is_auth_url(url):
        return ""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or p.username is not None or p.port or p.query:
        return ""
    host = p.hostname or ""
    if host == "detail.1688.com":
        if m := OFFER.fullmatch(p.path):
            return offer_url(m[1])
        return ""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,46}\.1688\.com", host):
        return ""
    if host.split(".")[0] in RESERVED or p.path not in ("/", "/page/index.htm", "/page/index.html"):
        return ""
    if not shop_link(url, label, classes):
        return ""
    return f"https://{host}/"


def catalog_links(root: Tag, base: str) -> list[str]:
    """Only links declared on the original 1688 index can expand a task's scope."""
    if not marketplace(base):
        return []
    offers, shops, denied = {}, {}, set()
    for node in root.select("a[href], [data-ph-offer-id], [data-offer-id], [data-offerid]")[:3000]:
        anchor = node if node.name == "a" else node.find_parent("a", href=True)
        blocked = bool(
            anchor
            and ("nofollow" in str(anchor.get("rel", "")).lower() or anchor.has_attr("download"))
        )
        targets = []
        if node.name == "a":
            url = public_link(node["href"], base)
            if url:
                target = catalog_target(
                    url, clean_text(node.get_text(" ", strip=True)), _class(node)
                )
                if target:
                    targets.append(target)
        for attr in ("data-ph-offer-id", "data-offer-id", "data-offerid"):
            value = node.get(attr, "")
            if re.fullmatch(r"[1-9]\d{5,18}", value):
                targets.append(offer_url(value))
        for target in targets:
            if blocked:
                denied.add(target)
            elif urlsplit(target).hostname == "detail.1688.com":
                offers[target] = None
            else:
                shops[target] = None
    return [u for u in (*offers, *shops) if u not in denied][:500]
