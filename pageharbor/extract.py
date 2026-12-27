"""Interpret ordinary HTML, without running scripts or copying active markup."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from .catalog import PRIVATE, catalog_links, is_1688, picture_info
from .network import BOT, MEDIA, Reply, Skip, is_auth_url, normalize, same_site

PICTURE = re.compile(r"\.(?:avif|bmp|gif|jpe?g|png|webp)$", re.I)
NOT_PAGE = re.compile(
    r"\.(?:pdf|zip|js|css|map|tar|gz|rar|ico|svg|xml|rss|dmg|exe|json|woff2?|xlsx?|docx?|pptx?|epub|7z)$",
    re.I,
)
NEXT = re.compile(
    r"^(?:next(?:\s+(?:page|chapter|post))?|下一[页頁章节篇张張]|下页|下頁|后页|下一步|后一页|向后|次へ|[>›»→]+)\s*[>›»→…]*$",
    re.I,
)
ACTION = re.compile(
    r"(?:^|/)(?:log[-_]?out|sign[-_]?out|logout\.php|login|register|sign[-_]?in|checkout|cart|delete|unsubscribe|admin)(?:/|$)"
    r"|[?&](?:action=(?:delete|remove|logout|unsubscribe)|add-to-cart=)",
    re.I,
)
CHALLENGE = re.compile(
    r"verify (?:that )?you(?:'re| are) (?:a )?human|checking your browser|are you a robot|"
    r"security (?:verification|check required)|complete (?:a |the )?captcha|"
    r"请完成(?:下方|以下)?(?:安全|人机|滑块)验证|请验证您是人类|正在验证您是否是真人|"
    r'cf-chl-|challenge-platform/|id=["\x27]challenge-form',
    re.I,
)
SAFE_TAGS = set(
    "a p br div span hr strong em b i s u small sub sup blockquote ol ul li pre code "
    "h1 h2 h3 h4 h5 h6 section article figure figcaption img mark kbd time cite ruby rt rp "
    "table thead tbody tfoot tr th td caption dl dt dd details summary".split()
)
MAX_OPTIONS = 500


@dataclass
class Picture:
    node: Tag
    sources: list[str]
    caption: str
    info: dict = field(default_factory=dict)


@dataclass
class Document:
    title: str
    url: str
    body: Tag
    pictures: list[Picture]
    next_pages: list[str]
    links: list[str]
    text: str
    images_allowed: bool
    follow: bool = True
    catalog: tuple[str, ...] = ()


def decode(reply: Reply) -> str:
    charset = re.search(
        r"charset\s*=\s*['\"]?([-\w]+)", reply.headers.get("content-type", ""), re.I
    )
    encodings = [charset[1].lower()] if charset else []
    meta = re.search(rb"charset\s*=\s*['\x22]?([-\w]+)", reply.data[:4096], re.I)
    if meta:
        encodings.append(meta[1].decode("ascii").lower())
    for encoding in [*encodings, "utf-8-sig", "gb18030", "windows-1252"]:
        if len(encoding) > 48 or encoding in {"unicode-escape", "raw-unicode-escape", "utf-7"}:
            continue
        if encoding in ("gb2312", "gbk", "x-gbk"):
            encoding = "gb18030"
        try:
            return reply.data.decode(encoding)
        except (LookupError, UnicodeError, ValueError):
            continue
    return reply.data.decode("utf-8", "replace")


def needs_verification(reply: Reply, html: str) -> bool:
    sample = html[:120000]
    if re.search(r"<punish-component\b|<title[^>]*>\s*验证码拦截", sample, re.I):
        return True
    if reply.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    if re.search(
        r"<title[^>]*>\s*(?:just a moment|安全验证|人机验证|captcha|正在进行安全验证)", sample, re.I
    ):
        return True
    if CHALLENGE.search(sample) and (reply.status != 200 or len(html) < 120000):
        return True
    return bool(reply.status in (403, 503) and re.search("captcha|turnstile|验证", sample, re.I))


def looks_like_login(html: str) -> bool:
    sample = html[:120000]
    if re.search(r"请确认继续用以下账号登录|请输入实名认证时的证件|为确认是你本人操作", sample):
        return True
    if re.search(r"证件验证|验证身份", sample) and re.search(
        r"证件号码|其他验证方式|身份证号码", sample
    ):
        return True
    return bool(
        re.search(
            r"<title[^>]*>\s*(?:用户登录|会员登录|登录(?:\s*[-－|_]|</title>)|sign in\b|log in\b)",
            html[:30000],
            re.I,
        )
        or (
            re.search(r"<input[^>]+\btype\s*=\s*['\"]?password\b", html, re.I)
            and re.search(r"<(?:h1|title)[^>]*>[^<]{0,50}(?:登录|sign in|log in)", html, re.I)
        )
    )


def needs_rendering(doc: Document, html: str) -> bool:
    """Recognize empty app shells, including ones with only a header/navigation."""
    if "<script" not in html.lower():
        return False
    text = doc.text.strip()
    if not text and not doc.pictures:
        return True
    if len(text) > 340 or len(doc.pictures) > 4:
        return False
    if re.search(
        r"enable javascript|需要开启.{0,5}javascript|loading[.…]*$|加载中|请启用.{0,4}javascript",
        text,
        re.I,
    ):
        return True
    if re.search(
        r"""<(?P<tag>div|main|section)\b[^>]*\bid\s*=\s*['"](?:app|root|__next|__nuxt|[\w-]*placeholder)['"][^>]*>\s*</(?P=tag)>""",
        html,
        re.I,
    ):
        return True
    return (
        len(text) < 100
        and not doc.pictures
        and bool(
            re.search(
                r"document\.write(?:ln)?\s*\(|\.innerHTML\s*\+?=|\.appendChild\s*\(", html, re.I
            )
        )
    )


def directives(soup: BeautifulSoup, reply: Reply) -> set[str]:
    texts = [reply.headers.get("x-robots-tag", "")]
    for meta in soup.find_all("meta", attrs={"name": True}):
        if meta["name"].lower() in {"robots", BOT.lower()}:
            texts.append(meta.get("content", ""))
    return set(re.findall(r"[a-z]+", " ".join(texts).lower()))


def refresh_target(reply: Reply) -> str:
    """Read a zero-delay HTML refresh on an empty redirect page. Never run scripts."""
    if (
        reply.status != 200
        or reply.mime not in ("text/html", "application/xhtml+xml", "")
        or len(reply.data) > 32768
        or b"refresh" not in reply.data.lower()
    ):
        return ""
    html = decode(reply)
    if needs_verification(reply, html):
        return ""
    soup = BeautifulSoup(html, "html.parser")
    if directives(soup, reply).intersection({"noarchive", "none", "nofollow"}):
        return ""
    meta = soup.find("meta", attrs={"http-equiv": re.compile("^refresh$", re.I)})
    if not meta or soup.find("form") or soup.get_text(strip=True):
        return ""
    match = re.fullmatch(r"\s*0(?:\.0+)?\s*;\s*url\s*=\s*(.+?)\s*", meta.get("content", ""), re.I)
    if not match:
        return ""
    target = candidate(match[1].strip("'\""), reply.url)
    if not target or not same_site(target, reply.url):
        return ""
    return target


def candidate(raw: str, base: str) -> str:
    if not raw or raw.strip().startswith("#"):
        return ""
    try:
        url = normalize(raw, base)
    except Skip:
        return ""
    return "" if MEDIA.search(urlsplit(url).path) else url


def link_key(url: str) -> str:
    p = urlsplit(url)
    args = [a for a in p.query.split("&") if not re.match(r"(?i)(?:utm_\w+|fbclid|gclid)=", a)]
    return p._replace(query="&".join(args), fragment="").geturl()


def discover(soup: BeautifulSoup, url: str, base: str) -> tuple[list[str], list[str]]:
    priority: dict[str, str] = {}
    ordinary: dict[str, str] = {}
    for tag in soup.find_all(("link", "a"), href=True, limit=6000):
        rel = {str(r).lower() for r in tag.get("rel", [])}
        if "nofollow" in rel or "download" in tag.attrs:
            continue
        if tag.name == "link" and "next" not in rel:
            continue
        href = candidate(tag["href"], base)
        if not href or not same_site(href, url) or link_key(href) == link_key(url):
            continue
        path = unquote(urlsplit(href).path)
        if (
            PICTURE.search(path)
            or NOT_PAGE.search(path)
            or ACTION.search(unquote(href))
            or is_auth_url(href)
            or any(PRIVATE.match(unquote(arg)) for arg in urlsplit(href).query.split("&"))
        ):
            continue
        label = tag.get_text(" ", strip=True)[:80]
        labels = (label, tag.get("aria-label", "").strip(), tag.get("title", "").strip())
        classes = set(tag.get("class", [])) | set(tag.parent.get("class", []) if tag.parent else [])
        if "next" in rel or "next" in classes or any(NEXT.fullmatch(t) for t in labels):
            priority.setdefault(link_key(href), href)
        elif "prev" not in rel and len(ordinary) < MAX_OPTIONS:
            ordinary.setdefault(link_key(href), href)

    def relevance(href: str) -> int:
        path = unquote(urlsplit(href).path).lower()
        if path == urlsplit(url).path and urlsplit(href).query != urlsplit(url).query:
            return 3
        if re.search(r"/(?:download|app|my|user|account|privacy|legal|about|help)(?:/|$)", path):
            return 2
        if re.search(r"/(?:articles?|news|posts?|a)/|/\d{4}[-/]\d{1,2}|/\d{5,}\.s?html?$", path):
            return 0
        return 1

    others = [v for k, v in ordinary.items() if k not in priority]
    return list(priority.values())[:20], sorted(others, key=relevance)


def srcset(value: str) -> list[str]:
    choices = []
    if "data:" in value.lower():
        return []
    for entry in value.split(",")[:48]:
        parts = entry.strip().split()
        if not parts or parts[0].startswith("data:"):
            continue
        size = parts[1] if len(parts) > 1 else "1x"
        try:
            score = float(size[:-1]) * (1000 if size.endswith("x") else 1)
        except ValueError:
            continue
        choices.append((score, parts[0]))
    return [value for _, value in sorted(choices, reverse=True)]


def get_sources(img: Tag, base: str) -> list[str]:
    choices: list[str] = []
    parent = img.find_parent("a", href=True)
    if parent and PICTURE.search(urlsplit(candidate(parent["href"], base)).path):
        choices.append(parent["href"])
    for name in (
        "data-original",
        "data-full",
        "data-large",
        "data-zoom-image",
        "data-src-original",
    ):
        if img.get(name):
            choices.append(img[name])
    container = img.find_parent("picture")
    for node in [*(container.find_all("source") if container else []), img]:
        for name in ("data-srcset", "srcset"):
            if node.get(name):
                choices.extend(srcset(node[name])[:2])
    for name in (
        "data-src",
        "data-lazy-src",
        "data-url",
        "data-actualsrc",
        "data-rendered-src",
        "src",
    ):
        if img.get(name):
            choices.append(img[name])
    urls, embedded = [], []
    for selection in choices:
        if selection.lower().startswith("data:image/"):
            embedded.append(selection)
        else:
            url = candidate(selection, base)
            if (
                url
                and not urlsplit(url).path.lower().endswith((".svg", ".ico"))
                and url not in urls
            ):
                urls.append(url)
    return (urls + embedded)[:3]


def add_backgrounds(soup: BeautifulSoup, root: Tag) -> None:
    for tag in root.select("[data-bg], [data-background], [style*='background']")[:MAX_OPTIONS]:
        if tag.name == "img" or tag.find("img"):
            continue
        src = tag.get("data-bg") or tag.get("data-background")
        if not src:
            match = re.search(
                r"""background(?:-image)?\s*:[^;]*?url\(\s*["']?([^'")]+)""",
                tag.get("style", ""),
                re.I,
            )
            if not match:
                continue
            src = match[1]
        tag.append(soup.new_tag("img", src=src, alt=tag.get("aria-label", "")))


def sanitize(root: Tag, base: str) -> None:
    """Rebuild attributes from a short allow-list. Never reuse an original image URL."""
    for child in list(root.descendants):
        if isinstance(child, Comment):
            child.extract()
        elif isinstance(child, Tag):
            attrs = {}
            if child.name not in SAFE_TAGS:
                child.name = "div"
            if child.name == "a":
                href = candidate(child.get("href", ""), base)
                if href:
                    attrs = {"href": href, "rel": "noopener noreferrer"}
            elif child.name in ("th", "td"):
                for key in ("rowspan", "colspan"):
                    value = child.get(key, "")
                    if re.fullmatch(r"[1-9]\d?", value):
                        attrs[key] = value
            child.attrs = attrs
        elif type(child) is not NavigableString:
            child.replace_with(NavigableString(str(child)))


def extract(reply: Reply, html: str, mode: str) -> Document:
    if reply.mime == "text/plain":
        html = "<main><pre>" + escape(html) + "</pre></main>"
    soup = BeautifulSoup(html, "html.parser")
    rules = directives(soup, reply)
    if rules.intersection({"noarchive", "none"}):
        raise Skip("页面声明不允许归档，已跳过。")
    base = candidate(soup.base.get("href", ""), reply.url) if soup.base else ""
    base = base or reply.url
    title = soup.title or soup.find("h1")
    name = title.get_text(" ", strip=True) if title else ""
    name = name[:240] or urlsplit(reply.url).netloc
    # Some publishing systems wrap a full article in a single form. Keep its
    # static text while removing control values, sign-in forms and scripts.
    for form in soup.find_all("form"):
        if form.find("input", type=lambda t: t and t.lower() == "password"):
            form.decompose()
        else:
            form.unwrap()
    for element in soup.select(
        "script,style,svg,video,audio,iframe,object,embed,button,input,select,textarea,"
        "canvas,template,dialog,[hidden],[aria-hidden=true],.advertisement,.cookie-banner"
    ):
        element.decompose()
    next_pages, links = ([], []) if "nofollow" in rules else discover(soup, reply.url, base)
    for element in soup.select(
        "head,nav,aside,footer,[role='navigation'],[role='banner'],body > header"
    ):
        element.decompose()
    root = soup.select_one("main, [role='main']") or soup.body or soup
    articles = root.find_all("article", limit=2)
    if len(articles) == 1 and len(articles[0].get_text(strip=True)) > 0.55 * len(
        root.get_text(strip=True)
    ):
        root = articles[0]
    if (
        mode == "auto"
        and not root.find("img")
        and soup.body
        and len(soup.body.find_all("img", limit=3)) >= 3
    ):
        root = soup.body
    if root.name not in ("body", "[document]") and mode == "images" and soup.body:
        root = soup.body
    follow = "nofollow" not in rules
    catalog = tuple(catalog_links(root, reply.url)) if follow else ()
    add_backgrounds(soup, root)
    # Support directory indexes where an image is a link without a thumbnail.
    if mode != "text":
        for anchor in root.find_all("a", href=True, limit=2000):
            if anchor.find("img"):
                continue
            target = candidate(anchor["href"], base)
            if target and PICTURE.search(urlsplit(target).path):
                anchor.append(soup.new_tag("img", src=target, alt=anchor.get_text(" ", strip=True)))
    allowed = "noimageindex" not in rules
    pictures = []
    shop = None
    if is_1688(reply.url):
        shop = re.match(r"^(.{2,64}?(?:公司|商行|经营部|厂|店))店铺(?:推荐|首页|商品)", name)
    for image in root.find_all("img"):
        sources = (
            get_sources(image, base)
            if allowed and mode != "text" and len(pictures) < MAX_OPTIONS
            else []
        )
        if not sources:
            image.decompose()
            continue
        desc = image.get("alt") or image.get("title") or ""
        caption = " ".join(desc.split())[:250]
        info = picture_info(image, base, caption)
        if shop and (info.get("price") or info.get("link_kind") == "product"):
            info.setdefault("seller", shop[1])
            info.setdefault(
                "seller_url", urlsplit(reply.url)._replace(path="/", query="", fragment="").geturl()
            )
        pictures.append(Picture(image, sources, caption, info))
    sanitize(root, base)
    return Document(
        name,
        reply.url,
        root,
        pictures,
        next_pages,
        links,
        root.get_text(" ", strip=True),
        allowed,
        follow,
        catalog,
    )
