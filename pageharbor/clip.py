"""User-initiated visible-page collection. No network calls or link discovery here."""

from __future__ import annotations

import re
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from .archive import Archive, Entry
from .catalog import clean_text, describe_link, is_1688, offer_url
from .crawl import MAX_IMAGES, Options, Result, embedded_image
from .extract import link_key, needs_verification
from .network import MAX_TRANSFER, Reply, Skip, check_link, is_auth_url, normalize

REASONS = {
    "wait": "请等网页加载完成，再点击保存。",
    "login": "此页正在请求登录，请只保存可公开访问的页面。",
    "archive": "页面声明不允许归档，未保存。",
    "verify": "请先在预览中手动完成验证，等页面内容显示后再保存。",
}


class PreviewBook:
    """Each explicit addition updates one readable archive, even before Finish."""

    def __init__(self, options: Options, directory: Path):
        self.options = options
        self.directory = directory
        self.archive: Archive | None = None
        self.result: Result | None = None
        self.characters = 0

    def add(self, current: str, snapshot: dict, expected: str = "") -> Result:
        options = self.options
        if not isinstance(snapshot, dict):
            raise Skip("没有读到页面，请等待预览完成。")
        if snapshot.get("denied"):
            raise Skip(REASONS.get(str(snapshot["denied"]), "无法保存此页。"))
        url = normalize(current)
        if normalize(str(snapshot.get("address", ""))) != url:
            raise Skip("网页地址已变化，请等页面加载完成后再保存。")
        if is_auth_url(url):
            raise Skip(REASONS["login"])
        check_link(url, expected or options.url)
        if self.archive and len(self.archive.entries) >= options.pages:
            raise Skip("已经达到设定页数。")
        if self.archive and any(
            link_key(entry.url) == link_key(url) for entry in self.archive.entries
        ):
            raise Skip("这页已加入文档。请点击链接或输入另一个网址，再加入下一页。")
        title = " ".join(str(snapshot.get("title", "")).split())[:240] or urlsplit(url).netloc
        text = str(snapshot.get("text", "")).strip()[:1500000]
        if needs_verification(
            Reply(url, 200, {}, b""), f"<title>{escape(title)}</title>" + text[:8000]
        ):
            raise Skip(REASONS["verify"])
        if not text and options.mode == "text":
            raise Skip("当前页没有可见正文，请等待加载后再保存。")
        archive = self.archive or Archive(self.directory, url, options.mode)
        remaining = MAX_TRANSFER - sum(item["bytes"] for item in archive.assets.values())
        if self.characters + len(text) > 16_000_000:
            raise Skip("本次文档已超过文字上限，请先完成并另建一份。")
        images = {}
        references = []
        unavailable = bool(snapshot.get("skipped"))
        if options.mode != "text" and isinstance(snapshot.get("images"), list):
            budget = 12 * 1024 * 1024
            for item in snapshot["images"][:80]:
                if not isinstance(item, dict):
                    continue
                data = item.get("data")
                if not isinstance(data, str) or not data.startswith("data:image/png;base64,"):
                    continue
                budget -= len(data)
                if budget < 0 or remaining < len(data) or len(archive.assets) >= MAX_IMAGES:
                    unavailable = True
                    break
                try:
                    file = archive.store(embedded_image(data), "data:preview")
                except Skip:
                    unavailable = True
                    continue
                remaining -= len(data)
                caption = clean_text(item.get("caption", ""), 220)
                images.setdefault(file, caption)
                info = describe_link(item.get("href", ""), url)
                offer_title = clean_text(item.get("title", ""))
                offer = str(item.get("offerId", ""))
                if is_1688(url) and re.fullmatch(r"[1-9]\d{7,18}", offer) and offer_title:
                    info.update(describe_link(offer_url(offer), url, "rendered_offer"))
                    info["title"] = offer_title
                references.append({**info, "file": file, "caption": caption})
        if (options.mode == "images" or not text) and not images:
            raise Skip("此页没有浏览器允许保存的图片。可返回后选择“仅正文”。")
        if unavailable:
            archive.note(url, "部分图片超过预览限额或浏览器未允许读取，未额外下载。")
        body = ""
        if options.mode != "images":
            paragraphs = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
            body = "".join(
                "<p>" + escape(p).replace("\n", "<br>") + "</p>" for p in paragraphs if p.strip()
            )
        archive.entries.append(
            Entry(title, url, body, bool(images), list(images.items()), references=references)
        )
        pages = len(archive.entries)
        message = (
            f"已将 {pages} 页整理为同一份离线文档。" if pages > 1 else "已保存预览中的当前页面。"
        )
        try:
            folder = archive.finish(message)
        except OSError:
            archive.entries.pop()
            raise
        self.archive = archive
        self.characters += len(text)
        self.result = Result(
            folder,
            "partial" if archive.notes else "done",
            message,
            pages,
            len(archive.assets),
            list(archive.notes),
        )
        return self.result
