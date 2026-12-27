"""Local, script-free reading copy and original raster files."""

from __future__ import annotations

import hashlib
import json
import re
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter
from PIL import Image

from .extract import Document, link_key
from .image_index import card_grid, csv_text, full_index, index_body, related, rows_for
from .network import Skip

EXTENSIONS = {
    "JPEG": "jpg",
    "PNG": "png",
    "GIF": "gif",
    "WEBP": "webp",
    "AVIF": "avif",
    "BMP": "bmp",
}
STYLE = Path(__file__).with_name("ui") / "reader.css"


def atomic(path: Path, data: bytes | str) -> None:
    pending = path.with_name(path.name + ".part")
    try:
        if isinstance(data, str):
            pending.write_text(data, encoding="utf-8")
        else:
            pending.write_bytes(data)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def image_info(data: bytes) -> tuple[str, int, int]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=list(EXTENSIONS)) as image:
                ext = EXTENSIONS[image.format]
                w, h = image.size
                if min(w, h) < 3 or w * h > 64_000_000:
                    raise Skip("图片尺寸不适合保存。")
                image.verify()
                return ext, w, h
    except (
        OSError,
        KeyError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        EOFError,
    ) as e:
        raise Skip("格式不支持或图片无法读取。") from e


@dataclass
class Entry:
    title: str
    url: str
    body: str
    gallery: bool
    images: list[tuple[str, str]]
    aliases: list[str] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)
    kind: str = "page"
    batch: int = 0
    items: int = 0

    @property
    def display_title(self):
        if not self.batch or not self.items:
            return self.title
        suffix = f" · 第 {self.batch} 批"
        name = self.title.removesuffix(suffix)
        count = f"{self.items} 条" if self.batch == 1 else f"新增 {self.items} 条"
        return f"第 {self.batch} 批 · {count} · {name}"


class SafeMarkdown(MarkdownConverter):
    def convert_img(self, el, text, parent_tags):
        alt = md_text(el.get("alt", ""))
        return f"![{alt}]({el['src']})" if el.get("src") else alt

    def process_text(self, el, parent_tags=None):
        text = super().process_text(el, parent_tags)
        if not (parent_tags or set()).intersection({"pre", "code"}):
            text = text.replace("<", "&lt;").replace(">", "&gt;")
        return text


def md_text(value: str) -> str:
    return re.sub(r"([\\\[\]*_!])", r"\\\1", escape(" ".join(value.split()), quote=False))


class Archive:
    def __init__(self, base: Path, start: str, mode: str):
        self.stamp = datetime.now().astimezone().replace(microsecond=0)
        prefix = re.sub(r"[^a-zA-Z0-9._-]+", "-", urlsplit(start).netloc)[:65]
        name = f"{prefix}_{self.stamp:%Y%m%d_%H%M%S}"
        self.folder = base / name
        self.mode = mode
        self.start = start
        self.entries: list[Entry] = []
        self.assets: dict[str, dict] = {}
        self.notes: list[dict[str, str]] = []
        self.created = False
        self.scope = "preview"
        self.requested_pages: int | None = None

    def prepare(self):
        if self.created:
            return
        path = self.folder
        for n in range(1, 1001):
            try:
                path.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                path = self.folder.with_name(self.folder.name + f"_{n}")
            else:
                self.folder = path
                self.created = True
                return
        raise OSError("无法新建独立的归档目录。")

    def store(self, data: bytes, url: str, filter_small: bool = True) -> str:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in self.assets:
            extension, w, h = image_info(data)
            if filter_small and self.mode == "auto" and max(w, h) < 64:
                raise Skip("已忽略小图标。")
            self.prepare()
            file = f"images/{len(self.assets) + 1:04d}-{digest[:8]}.{extension}"
            (self.folder / "images").mkdir(exist_ok=True)
            atomic(self.folder / file, data)
            self.assets[digest] = {
                "file": file,
                "source": url if not url.startswith("data:") else "inline",
                "width": w,
                "height": h,
                "bytes": len(data),
                "sha256": digest,
            }
        return self.assets[digest]["file"]

    def note(self, url: str, reason: str):
        self.notes.append(
            {"source": url if not url.startswith("data:") else "inline", "reason": reason}
        )

    def add(self, doc: Document, requested: str):
        files: dict[str, str] = {}
        references = []
        for picture in doc.pictures:
            src = picture.node.get("src")
            if src:
                files.setdefault(src, picture.caption)
                references.append({**picture.info, "file": src, "caption": picture.caption})
            else:
                picture.node.decompose()
        gallery = (
            self.mode == "images"
            or (len(files) >= 3 and len(doc.text) < 160 * len(files))
            or any(r.get("link_kind") == "product" for r in references)
            and len(doc.text) < 300 * len(files)
        )
        if gallery:
            for tag in doc.body.find_all("img"):
                tag.decompose()
        if self.mode == "images" and not files:
            raise Skip("此页没有可保存的图片。")
        if not doc.text and not files:
            raise Skip("没有提取到可保存的正文或图片。")
        first = doc.body.find("h1")
        if first and first.get_text(" ", strip=True) == doc.title and not first.find("img"):
            first.decompose()
        body = "" if self.mode == "images" else doc.body.decode_contents()
        self.entries.append(
            Entry(doc.title, doc.url, body, gallery, list(files.items()), [requested], references)
        )

    def _page(self, entry: Entry, n: int, refs: dict[str, int]) -> tuple[str, str]:
        soup = BeautifulSoup(entry.body, "html.parser")
        for link in soup.find_all("a", href=True):
            target = refs.get(link_key(link["href"]))
            if target:
                link["href"] = f"#page-{target}"
        body = str(soup)
        rows = rows_for(entry, n)
        if entry.gallery:
            body = card_grid(rows, n) + (
                f'<details class="original"><summary>阅读原页文字和链接</summary>{body}</details>'
                if body
                else ""
            )
        heading = escape(entry.display_title)
        page = (
            f'<article class="page" id="page-{n}"><header><span>{n:02d} &nbsp;/&nbsp; '
            f'{len(self.entries):02d}</span><a href="#top">返回目录 ↑</a></header>'
            f'<h2>{heading}</h2><a class="source" rel="noopener noreferrer" '
            f'href="{escape(entry.url)}">{escape(entry.url)}</a>'
            f'<div class="body">{body}</div></article>'
        )
        md = f"\n## {n:02d} · {md_text(entry.display_title)}\n\n[来源](<{entry.url}>)\n\n"
        if rows:
            if not entry.gallery:
                md += "[图片索引](images.html)\n\n"
            for row in rows:
                if not entry.gallery and not row["target_url"] and not row["seller_url"]:
                    continue
                title = md_text(row["title"] or row["caption"])
                name = f"图片 {row['number']:02d}"
                if entry.gallery:
                    md += f"![{title or name}]({row['file']})\n\n"
                actions = [f"[{name}](images.html#image-{row['number']:04d})"]
                actions.extend(md_text(row[k]) for k in ("title", "price", "seller") if row[k])
                actions.extend(f"[{label}](<{target}>)" for label, target in related(row))
                md += " · ".join(actions) + "\n\n"
        for link in soup.find_all("a", href=True):
            if link["href"].startswith("#page-"):
                link["href"] = self.entries[int(link["href"][6:]) - 1].url
        try:
            md += (
                SafeMarkdown(
                    heading_style="ATX",
                    bullets="-",
                    escape_misc=True,
                )
                .convert_soup(soup)
                .strip()
            )
        except (RecursionError, ValueError, TypeError, IndexError):
            md += md_text(soup.get_text(" ", strip=True))
            if not entry.gallery:
                md += "\n\n" + "\n\n".join(
                    f"![{md_text(alt)}]({file})" for file, alt in entry.images
                )
        return page, md + "\n"

    def finish(self, message: str) -> Path | None:
        if not self.entries and not self.assets:
            return None
        self.prepare()
        site = escape(urlsplit(self.start).netloc)
        refs = {}
        for i, entry in enumerate(self.entries, 1):
            for url in [entry.url, *entry.aliases]:
                refs.setdefault(link_key(url), i)
        batches = sum(e.kind == "scroll" for e in self.entries)
        numbers = f"{len(self.entries) - batches} 页"
        if batches:
            numbers += f" + {batches} 批滚动新增"
        summary = f"{numbers} · {len(self.assets)} 张图片 · {self.stamp:%Y-%m-%d %H:%M}"
        toc, articles = [], []
        md = [f"# {site}\n\n{summary}\n"]
        pages = []
        for n, entry in enumerate(self.entries, 1):
            toc.append(f'<a href="#page-{n}"><span>{n:02d}</span>{escape(entry.display_title)}</a>')
            html, markdown = self._page(entry, n, refs)
            articles.append(html)
            md.append(markdown)
            pages.append(
                {
                    "title": entry.title,
                    "url": entry.url,
                    "anchor": f"page-{n}",
                    "images": [file for file, _ in entry.images],
                    "gallery": entry.gallery,
                    "kind": entry.kind,
                    "batch": entry.batch or None,
                    "new_items": entry.items or None,
                }
            )
        rows = full_index(self.entries, list(self.assets.values()))
        tools = (
            (
                '<div class="tools"><a href="images.html">图片索引 →</a>'
                '<a href="images.csv" download>下载 CSV 表格 ↓</a></div>'
            )
            if rows
            else ""
        )

        def document(title, content):
            return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>{site} · {title}</title>
<style>{STYLE.read_text(encoding="utf-8")}</style></head>
<body><main id="top">{content}
<footer>PageHarbor &nbsp; · &nbsp; 本地归档 &nbsp; <a href="#top">返回顶部 ↑</a></footer>
</main></body></html>"""

        if rows:
            atomic(self.folder / "images.csv", csv_text(rows))
            atomic(self.folder / "images.html", document("图片索引", index_body(rows, site)))
            md.insert(1, "[按编号查看图片](images.html) · [图片明细 CSV](images.csv)\n")
        content = (
            f'<div class="brand">PageHarbor <b>／</b> 离线文档</div>'
            f'<h1>{site}</h1><p class="summary">{summary}</p>{tools}'
            f"<nav>{''.join(toc)}</nav>{''.join(articles)}"
        )
        atomic(self.folder / "index.html", document("离线文档", content))
        atomic(self.folder / "archive.md", "\n".join(md))
        metadata = {
            "source": self.start,
            "created": self.stamp.isoformat(),
            "mode": self.mode,
            "scope": self.scope,
            "requested_pages": self.requested_pages,
            "web_pages": len(self.entries) - batches,
            "additional_batches": batches,
            "result": message,
            "pages": pages,
            "images": list(self.assets.values()),
            "image_index": rows,
            "notes": self.notes,
        }
        atomic(
            self.folder / "manifest.json", json.dumps(metadata, ensure_ascii=False, indent=2) + "\n"
        )
        return self.folder
