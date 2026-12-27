"""A bounded, sequential crawl. The UI owns the optional human interaction."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from urllib.parse import unquote, urlsplit

from .archive import Archive, Entry
from .extract import Document, decode, extract, link_key, needs_verification, refresh_target
from .network import (
    MAX_IMAGE,
    Cancelled,
    Client,
    Halt,
    Reply,
    RobotsDenied,
    Skip,
    check_transport,
    normalize,
    same_site,
)

MAX_IMAGES = 500
Reporter = Callable[[dict], None]
Manual = Callable[[str, str], str | None]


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
        if self.mode not in ("auto", "text", "images") or self.scope not in ("next", "site"):
            raise Skip("请选择有效的归档方式。")


@dataclass
class Result:
    folder: Path | None
    status: str
    message: str
    pages: int
    images: int
    notes: list[dict[str, str]]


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
    ):
        self.options = options
        self.report = report
        self.manual = manual
        self.stop = stop or Event()
        self.archive = Archive(directory, options.url, options.mode)
        self.client = client or Client(
            self.stop, self.progress, respect_robots=options.respect_robots
        )
        self.cache: dict[str, str] = {}
        self.failed: set[str] = set()
        self.site = ""
        self.attempts = 0
        self.limit_reached = False
        self.content_seen: set[bytes] = set()

    def progress(self, message: str):
        self.report(
            {
                "message": message,
                "pages": len(self.archive.entries),
                "images": len(self.archive.assets),
                "attempts": self.attempts,
                "skipped": len(self.archive.notes),
                "total": self.options.pages,
            }
        )

    def _manual(self, reply: Reply, reason: str) -> str:
        if not self.manual:
            raise Skip(reason + "，请在桌面窗口手动处理。")
        html = self.manual(reply.url, reason)
        self.client.checkpoint()
        if not html:
            raise Skip("未读取浏览器页面，已跳过。")
        # Import only the page the user is looking at. No cookies or tokens are
        # transferred to the HTTP client. Any further URL has its own policy check.
        if needs_verification(Reply(reply.url, 200, {}, b""), html):
            raise Skip("网页仍显示验证提示，未保存验证页。")
        return html

    def _document(self, reply: Reply) -> Document:
        html = decode(reply)
        if needs_verification(reply, html):
            html = self._manual(reply, "网站需要人工验证")
        elif reply.status in (403, 503):
            raise Skip(f"网站拒绝访问或暂不可用（HTTP {reply.status}）。")
        doc = extract(reply, html, self.options.mode)
        if (
            (
                not doc.text
                or (
                    len(doc.text) < 160
                    and re.search(
                        r"enable javascript|需要开启.{0,5}javascript|loading\.*$|加载中",
                        doc.text,
                        re.I,
                    )
                )
            )
            and not doc.pictures
            and "<script" in html.lower()
        ):
            html = self._manual(reply, "页面需要浏览器加载")
            doc = extract(reply, html, self.options.mode)
        return doc

    def _picture(self, src: str) -> str:
        key = hashlib.sha256(src.encode()).hexdigest() if src.startswith("data:") else src
        if key in self.cache:
            return self.cache[key]
        if key in self.failed:
            raise Skip("已跳过重复的无效地址。")
        try:
            if src.startswith("data:"):
                data, url = embedded_image(src), src
            else:
                reply = self.client.fetch(src, "image")
                data, url = reply.data, reply.url
            file = self.archive.store(data, url)
        except Skip:
            self.failed.add(key)
            raise
        self.cache[key] = file
        return file

    def _illustrate(self, doc: Document):
        if not doc.images_allowed and self.options.mode != "text":
            self.archive.note(doc.url, "页面要求不收录图片。")
        for i, pic in enumerate(doc.pictures, 1):
            self.client.checkpoint()
            if len(self.archive.assets) >= MAX_IMAGES:
                if not self.limit_reached:
                    self.archive.note(doc.url, "已到 500 张图片上限，继续处理文字。")
                    self.limit_reached = True
                break
            self.progress(
                f"正在保存第 {len(self.archive.entries) + 1} 页图片 · {i} / {len(doc.pictures)}"
            )
            for src in pic.sources:
                try:
                    file = self._picture(src)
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
        signature = hashlib.sha256(doc.text.encode())
        for pic in doc.pictures:
            signature.update(pic.sources[0].encode())
        if signature.digest() in self.content_seen:
            raise Skip("与已保存页面内容相同，未重复收录。")
        self.content_seen.add(signature.digest())
        try:
            self._illustrate(doc)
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
        except Skip as e:
            self.archive.note(reply.url, str(e))
        return doc.next_pages, doc.links

    def _fetch_page(self, url: str) -> Reply:
        reply = self.client.fetch(url, site=self.site)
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
            reply = self.client.fetch(target, site=self.site or reply.url)
            if reply.url != target and reply.url in visited:
                raise Skip("网页反复跳转，已停止。")
            visited.add(reply.url)
        if refresh_target(reply):
            raise Skip("页面自动跳转次数过多。")
        return reply

    def run(self) -> Result:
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
                    reply = self._fetch_page(url)
                    if not self.site:
                        self.site = reply.url
                    final = link_key(reply.url)
                    if final != key and final in seen:
                        raise Skip("跳转至已处理的页面。")
                    seen.add(final)
                    priority, links = self._page(reply, url)
                except Skip as e:
                    restricted = self.attempts == 1 and isinstance(e, RobotsDenied)
                    self.archive.note(url, str(e))
                    continue
                if self.options.scope == "site":
                    for link in links:
                        if len(queued) >= 1500:
                            break
                        lk = link_key(link)
                        if lk not in queued and lk not in seen and same_site(link, self.site):
                            queue.append(link)
                            queued.add(lk)
                for link in reversed(priority):
                    lk = link_key(link)
                    if lk not in seen and same_site(link, self.site):
                        queue.appendleft(link)
                        queued.add(lk)
                self.progress(f"已保存 {len(self.archive.entries)} 页")
        except Cancelled as e:
            status, message = "cancelled", str(e)
        except Halt as e:
            status, message = "partial", str(e)
        except Exception as e:
            status, message = "partial", f"处理遇到异常（{type(e).__name__}），已尝试保留结果。"
        pages, images = len(self.archive.entries), len(self.archive.assets)
        if not pages and not images and status != "cancelled":
            status = "restricted" if restricted else "error"
            if not message:
                message = (
                    self.archive.notes[0]["reason"] if self.archive.notes else "没有可归档的内容。"
                )
        elif not message:
            if pages < self.options.pages:
                reason = "已达到候选链接上限" if queue else "没有更多可跟随的链接"
                message = f"{reason}，已保存 {pages} / {self.options.pages} 页。"
            else:
                message = f"{urlsplit(self.site or self.options.url).netloc} · 已生成离线网页和 Markdown 文档。"
            if any(entry.url.startswith("http://") for entry in self.archive.entries):
                message += " 含 HTTP 明文页面。"
            if self.archive.notes and (
                pages < self.options.pages or images or self.options.mode != "text"
            ):
                status = "partial"
        self.progress("正在生成离线文档")
        folder = self.archive.finish(message)
        return Result(folder, status, message, pages, images, self.archive.notes)
