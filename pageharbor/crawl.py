"""Sequential documents with bounded concurrent image transfers. The UI owns the optional human interaction."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from urllib.parse import unquote, urlsplit

from .archive import Archive, Entry
from .catalog import marketplace
from .extract import (
    Document,
    decode,
    extract,
    link_key,
    looks_like_login,
    needs_rendering,
    needs_verification,
    refresh_target,
)
from .feed import FeedCursor
from .network import (
    MAX_IMAGE,
    Cancelled,
    Client,
    Halt,
    Reply,
    RobotsDenied,
    Skip,
    check_transport,
    is_auth_url,
    normalize,
    same_site,
)
from .saved import SavedPage, read_saved

MAX_IMAGES = 500
IMAGE_WORKERS = 8
Reporter = Callable[[dict], None]
Manual = Callable[[str, str], str | SavedPage | None]
Advance = Callable[[str, FeedCursor], str | None]


@dataclass(frozen=True)
class Options:
    url: str
    pages: int = 1
    mode: str = "auto"
    scope: str = "site"
    respect_robots: bool = False

    def __post_init__(self):
        if not isinstance(self.url, str):
            raise Skip("请输入起始网址。")
        object.__setattr__(self, "url", normalize(self.url))
        if type(self.pages) is not int or not 1 <= self.pages <= 100:
            raise Skip("页数应为 1 到 100 之间的整数。")
        if not isinstance(self.respect_robots, bool):
            raise Skip("规则选项无效。")
        if self.mode not in ("auto", "text", "images") or self.scope not in (
            "next",
            "site",
            "feed",
            "catalog",
        ):
            raise Skip("请选择有效的归档方式。")
        if self.scope == "catalog" and not marketplace(self.url):
            raise Skip("商品与店铺模式只适用于 1688 首页或搜索列表。")


@dataclass
class Result:
    folder: Path | None
    status: str
    message: str
    pages: int
    images: int
    notes: list[dict[str, str]]
    extra_batches: int = 0
    catalog_pages: int = 0


def embedded_image(src: str) -> bytes:
    if not re.match(r"^data:image/(?:jpeg|jpg|png|webp|gif|avif|bmp);base64,", src, re.I):
        raise Skip("不支持此内嵌图片格式。")
    try:
        data = base64.b64decode("".join(src.split(",", 1)[1].split()), validate=True)
        if len(data) > MAX_IMAGE:
            raise Skip("内嵌图片过大。")
        return data
    except (ValueError, binascii.Error) as e:
        raise Skip("无法读取内嵌图片。") from e


class Job:
    def __init__(
        self,
        options: Options,
        directory: Path,
        stop: Event | None = None,
        report: Reporter = lambda _: None,
        manual: Manual | None = None,
        client: Client | None = None,
        advance: Advance | None = None,
    ):
        self.options = options
        self.saved: SavedPage | None = None
        self.report = report
        self.manual = manual
        self.advance = advance
        self.cursor: FeedCursor | None = None
        self.catalog: dict[str, None] = {}
        self.end_reason = ""
        self.stop = stop or Event()
        self.archive = Archive(directory, options.url, options.mode)
        self.archive.scope = options.scope
        self.archive.requested_pages = options.pages
        self.client = client or Client(
            self.stop, self.progress, respect_robots=options.respect_robots
        )
        self.cache: dict[str, str] = {}
        self.failed: set[str] = set()
        self.site = ""
        self.attempts = 0
        self.limit_reached = False
        self.content_seen: set[bytes] = set()

    def progress(self, message: str, fraction: float = 0.18):
        self.report(
            {
                "message": message,
                "fraction": fraction,
                "pages": len(self.archive.entries),
                "extraBatches": sum(e.kind == "scroll" for e in self.archive.entries),
                "images": len(self.archive.assets),
                "attempts": self.attempts,
                "skipped": len(self.archive.notes),
                "total": self.options.pages,
            }
        )

    def _manual(self, reply: Reply, reason: str) -> str | SavedPage:
        if not self.manual:
            raise Skip(reason + "，请在桌面窗口手动处理。")
        html = self.manual(reply.url, reason)
        self.client.checkpoint()
        if isinstance(html, SavedPage):
            return html
        if not html:
            raise Skip("未读取浏览器页面，已跳过。")
        # Import only the page the user is looking at. No cookies or tokens are
        # transferred to the HTTP client. Any further URL has its own policy check.
        if needs_verification(Reply(reply.url, 200, {}, b""), html):
            raise Skip("网页仍显示验证提示，未保存验证页。")
        if looks_like_login(html):
            raise Skip("网页仍在登录，未保存登录页面。")
        return html

    def _document(self, reply: Reply) -> Document:
        if is_auth_url(reply.url):
            raise Skip("请使用要保存的网页地址，登录页本身不能归档。")
        if self.saved:
            return self.saved.document
        listing = bool(
            self.advance
            and self.manual
            and self.attempts == 1
            and self.options.pages > 1
            and (
                self.options.scope == "feed"
                or self.options.scope == "site"
                and marketplace(reply.url)
            )
        )
        html = decode(reply)
        if needs_verification(reply, html):
            html = self._manual(reply, "网站需要人工验证")
        elif reply.status in (403, 503):
            raise Skip(f"网站拒绝访问或暂不可用（HTTP {reply.status}）。")
        elif reply.needs_login or (reply.mime != "text/plain" and looks_like_login(html)):
            html = self._manual(reply, "网站要求确认登录")
        else:
            doc = extract(reply, html, self.options.mode)
            # A server-rendered first screen may still append more cards with JavaScript.
            live_list = (
                listing
                and doc.follow
                and (
                    self.options.scope == "feed" or not doc.next_pages and "<script" in html.lower()
                )
            )
            if not live_list and not needs_rendering(doc, html):
                return doc
            html = self._manual(reply, "页面需要浏览器加载")
        if isinstance(html, SavedPage):
            self.saved = html
            return html.document
        doc = extract(reply, html, self.options.mode)
        if listing and doc.follow and (self.options.scope == "feed" or not doc.next_pages):
            cursor = FeedCursor(
                reply.url, generic=self.options.scope == "feed" and not marketplace(reply.url)
            )
            if cursor.initial(html):
                self.cursor = cursor
            else:
                self.end_reason = cursor.reason
        return doc

    def _download(self, src: str) -> tuple[bytes, str]:
        self.client.checkpoint()
        if src.startswith("data:"):
            return embedded_image(src), "data:inline"
        if self.saved:
            raise Skip("仅使用网页文件中已有的图片。")
        reply = self.client.fetch(src, "image")
        return reply.data, reply.url

    @staticmethod
    def _key(src: str) -> str:
        return hashlib.sha256(src.encode()).hexdigest() if src.startswith("data:") else src

    def _illustrate(self, doc: Document, batch: int = 0):
        if not doc.images_allowed and self.options.mode != "text":
            self.archive.note(doc.url, "页面要求不收录图片。")
        label = f"第 {batch} 批" if batch else f"第 {len(self.archive.entries) + 1} 页"
        pictures = doc.pictures
        if not pictures:
            return
        pending = {}
        pool = ThreadPoolExecutor(max_workers=IMAGE_WORKERS, thread_name_prefix="image")

        def queue(src):
            key = self._key(src)
            if key not in pending and key not in self.cache and key not in self.failed:
                pending[key] = pool.submit(self._download, src)
            return key

        def obtain(src):
            key = queue(src)
            if key in self.cache:
                return self.cache[key]
            if key in self.failed:
                raise Skip("已跳过重复的无效地址。")
            try:
                data, url = pending.pop(key).result()
                self.client.checkpoint()
                self.cache[key] = self.archive.store(data, url)
            except Skip:
                self.failed.add(key)
                raise
            return self.cache[key]

        try:
            # Small look-ahead limits memory. Only this thread assigns filenames,
            # updates the archive and mutates the DOM, always in document order.
            ahead = 0
            operation = "正在整理本地图片" if self.saved else "准备并发下载"
            self.progress(f"{operation} · 共 {len(pictures)} 个图片位置", 0.28)
            for i, pic in enumerate(pictures, 1):
                self.client.checkpoint()
                if len(self.archive.assets) >= MAX_IMAGES:
                    if not self.limit_reached:
                        self.archive.note(doc.url, "已到 500 张图片上限，继续处理文字。")
                        self.limit_reached = True
                    break
                while ahead < min(len(pictures), i + IMAGE_WORKERS - 1):
                    queue(pictures[ahead].sources[0])
                    ahead += 1
                for src in pic.sources:
                    try:
                        file = obtain(src)
                    except Skip as e:
                        reason = str(e)
                        continue
                    pic.node.attrs = {"src": file, "alt": pic.caption, "loading": "lazy"}
                    parent = pic.node.find_parent("a")
                    if parent and parent.get("href") in pic.sources:
                        parent["href"] = file
                    break
                else:
                    if reason not in ("已忽略小图标。", "已跳过重复的无效地址。"):
                        self.archive.note(pic.sources[0], reason)
                self.progress(
                    f"{label} · 已处理 {i}/{len(pictures)} 个图片位置 · 已存 {len(self.archive.assets)} 张不同图片",
                    0.28 + 0.70 * i / len(pictures),
                )
                self.client.checkpoint()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def _page(self, reply: Reply, requested: str) -> tuple[list[str], list[str]]:
        if reply.mime.startswith("image/") and 200 <= reply.status < 300:
            if self.options.mode == "text":
                raise Skip("网址直接指向图片，请选择智能归档或仅图片。")
            if len(self.archive.assets) >= MAX_IMAGES:
                raise Halt("已达到图片数量上限。")
            file = self.archive.store(reply.data, reply.url, filter_small=False)
            title = unquote(urlsplit(reply.url).path.rsplit("/", 1)[-1])[:240] or "图片"
            self.archive.entries.append(
                Entry(title, reply.url, "", True, [(file, title)], [requested])
            )
            return [], []
        doc = self._document(reply)
        self._record(doc, requested)
        return doc.next_pages, doc.links

    def _record(self, doc: Document, requested: str, *, batch=0, items=0):
        if not self.saved and not doc.follow:
            self.end_reason = "页面声明了 nofollow，已停止跟随"
        if (
            not self.saved
            and doc.follow
            and marketplace(self.site)
            and marketplace(doc.url)
            and self.options.scope in ("site", "catalog")
        ):
            for target in doc.catalog:
                if len(self.catalog) >= 500:
                    break
                self.catalog[target] = None
        if self.saved and self.saved.missing:
            self.archive.note(
                doc.url, f"文件中有 {self.saved.missing} 个图片位置缺少资源，未联网补取。"
            )
        signature = hashlib.sha256(doc.text.encode())
        for pic in doc.pictures:
            signature.update(pic.sources[0].encode())
        if signature.digest() in self.content_seen:
            raise Skip("与已保存页面内容相同，未重复收录。")
        self.content_seen.add(signature.digest())
        try:
            self._illustrate(doc, batch)
        except Halt:
            if (
                doc.text
                and self.options.mode != "images"
                or any(p.node.get("src") for p in doc.pictures)
            ):
                self.archive.add(doc, requested)
            raise
        try:
            self.archive.add(doc, requested)
            entry = self.archive.entries[-1]
            if batch:
                entry.kind = "scroll"
                entry.batch = batch
                entry.items = items
            elif requested in self.catalog:
                entry.kind = (
                    "product" if urlsplit(requested).hostname == "detail.1688.com" else "shop"
                )
        except Skip as e:
            self.archive.note(doc.url, str(e))

    def _read_batches(self, reply: Reply) -> bool:
        """Return whether automatic mode can continue to other linked pages."""
        cursor, self.cursor = self.cursor, None
        if not cursor or not self.advance or not self.archive.entries:
            return True
        first = self.archive.entries[0]
        first.batch = 1
        first.items = cursor.first_items
        while len(self.archive.entries) < self.options.pages:
            self.client.checkpoint()
            before = len(self.archive.entries)
            self.progress(f"正在检查列表第 {cursor.batch + 1} 批…", 0.02)
            try:
                html = self.advance(cursor.url, cursor)
                self.client.checkpoint()
                if not html:
                    self.end_reason = cursor.reason or "没有发现更多列表内容"
                    return not cursor.interrupted
                if (
                    not isinstance(html, str)
                    or looks_like_login(html)
                    or needs_verification(Reply(cursor.url, 200, {}, b""), html)
                ):
                    raise Skip("网站需要确认，未把登录或验证页计入批次。")
                doc = extract(reply, html, self.options.mode)
                if not doc.follow:
                    self.end_reason = "页面声明了 nofollow，已停止跟随"
                    return False
                self._record(doc, cursor.url, batch=cursor.batch, items=cursor.new_items)
            except Skip as exc:
                self.archive.note(cursor.url, str(exc))
                self.end_reason = str(exc).rstrip("。")
                return False
            if len(self.archive.entries) == before:
                self.end_reason = "没有新增可保存的列表内容"
                return False
        return True

    def _fetch_page(self, url: str) -> Reply:
        # Bind redirects to this specific validated catalog destination. Never
        # make arbitrary subdomains an alias of the user's starting host.
        boundary = url if url in self.catalog else self.site
        reply = self.client.fetch(url, site=boundary)
        visited = {url, reply.url}
        for _ in range(3):
            target = refresh_target(reply)
            if not target:
                return reply
            if target in visited:
                raise Skip("网页反复跳转，已停止。")
            check_transport(reply.url, target)
            visited.add(target)
            self.progress("正在跟随网页声明的同站跳转")
            reply = self.client.fetch(target, site=boundary or reply.url)
            if reply.url != target and reply.url in visited:
                raise Skip("网页反复跳转，已停止。")
            visited.add(reply.url)
        if refresh_target(reply):
            raise Skip("页面自动跳转次数过多。")
        return reply

    def _append_saved(self, paths):
        for index, path in enumerate(paths, 2):
            self.client.checkpoint()
            self.attempts += 1
            self.progress(f"正在整理第 {index} 个网页文件")
            try:
                self.saved = read_saved(path, self.options.mode)
                url = self.saved.document.url
                self._page(Reply(url, 200, {}, b""), url)
            except Skip as exc:
                self.archive.note(self.site, f"第 {index} 个文件未导入。{exc}")

    def run(self, saved: SavedPage | None = None) -> Result:
        self.saved = saved
        queue = deque([self.options.url])
        seen: set[str] = set()
        queued: set[str] = {link_key(self.options.url)}
        message = ""
        status = "done"
        restricted = False
        # A duplicate or a dead link should not count as a saved page.
        extra = min(10, self.options.pages) if self.options.pages > 1 else 0
        budget = self.options.pages + extra
        try:
            while (
                queue and len(self.archive.entries) < self.options.pages and self.attempts < budget
            ):
                self.client.checkpoint()
                url = queue.popleft()
                key = link_key(url)
                if key in seen:
                    continue
                seen.add(key)
                self.attempts += 1
                self.progress(
                    f"正在读取第 {len(self.archive.entries) + 1} 页 · {urlsplit(url).netloc}"
                )
                try:
                    reply = Reply(url, 200, {}, b"") if self.saved else self._fetch_page(url)
                    if not self.site:
                        self.site = reply.url
                    final = link_key(reply.url)
                    if final != key and final in seen:
                        raise Skip("跳转至已处理的页面。")
                    seen.add(final)
                    priority, links = self._page(reply, url)
                    if self.cursor and not self._read_batches(reply):
                        queue.clear()
                        break
                    if self.saved:
                        queue.clear()
                        self._append_saved(self.saved.additional)
                        break
                except Skip as e:
                    restricted = self.attempts == 1 and isinstance(e, RobotsDenied)
                    self.archive.note(url, str(e))
                    if self.saved:
                        break
                    continue
                if self.options.scope in ("site", "catalog") and marketplace(self.site):
                    for target in self.catalog:
                        k = link_key(target)
                        if k not in queued and k not in seen and len(queued) < 1500:
                            queue.append(target)
                            queued.add(k)
                if self.options.scope == "site":
                    for link in links:
                        if len(queued) >= 1500:
                            break
                        lk = link_key(link)
                        if lk not in queued and lk not in seen and same_site(link, self.site):
                            queue.append(link)
                            queued.add(lk)
                if self.options.scope in ("feed", "catalog"):
                    priority = []
                for link in reversed(priority):
                    lk = link_key(link)
                    if lk not in seen and same_site(link, self.site):
                        queue.appendleft(link)
                        queued.add(lk)
                unit = "批" if self.options.scope == "feed" else "项"
                self.progress(f"已保存 {len(self.archive.entries)} {unit}")
        except Cancelled as e:
            status, message = "cancelled", str(e)
        except Halt as e:
            status, message = "partial", str(e)
        except Exception as e:
            status, message = "partial", f"处理遇到异常（{type(e).__name__}），已尝试保留结果。"
        finally:
            self.client.close()
        pages, images = len(self.archive.entries), len(self.archive.assets)
        extra_batches = sum(e.kind == "scroll" for e in self.archive.entries)
        catalog_pages = sum(e.kind in ("product", "shop") for e in self.archive.entries)
        if not pages and not images and status != "cancelled":
            status = "restricted" if restricted else "error"
            if not message:
                message = (
                    self.archive.notes[0]["reason"] if self.archive.notes else "没有可归档的内容。"
                )
        elif not message:
            if self.saved:
                message = f"已从本地文件整理 {pages} 页，未联网补图或翻页。"
                if pages < self.options.pages:
                    status = "partial"
            elif pages < self.options.pages:
                status = "partial"
                default = {
                    "next": "没有找到可继续访问的“下一页”链接",
                    "feed": "滚动后没有发现新的列表内容",
                    "catalog": "没有更多可保存的商品或店铺链接",
                    "site": "没有更多可跟随的站内链接",
                }[self.options.scope]
                reason = "已达到候选链接上限" if queue else (self.end_reason or default)
                unit = "批" if self.options.scope == "feed" else ("项" if extra_batches else "页")
                message = f"已保存 {pages} / {self.options.pages} {unit}。{reason}。"
            else:
                message = f"{urlsplit(self.site or self.options.url).netloc} · 已生成离线网页和 Markdown 文档。"
            if any(entry.url.startswith("http://") for entry in self.archive.entries):
                message += " 含 HTTP 明文页面。"
            if self.archive.notes and (
                pages < self.options.pages or images or self.options.mode != "text"
            ):
                status = "partial"
        if extra_batches or catalog_pages:
            detail = [f"{pages - extra_batches} 个网页"]
            if catalog_pages:
                detail[0] += f"（含 {catalog_pages} 个商品或店铺页）"
            if extra_batches:
                detail.append(f"{extra_batches} 批滚动新增内容")
            message += " " + "，".join(detail) + "。"
        self.progress("正在生成离线文档", 0.99)
        folder = self.archive.finish(message)
        return Result(
            folder, status, message, pages, images, self.archive.notes, extra_batches, catalog_pages
        )
