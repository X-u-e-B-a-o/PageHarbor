"""Import a user-selected browser save without executing the page or fetching URLs."""

from __future__ import annotations

import base64
import os
import plistlib
import re
import stat
from contextlib import suppress
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

from .archive import image_info
from .catalog import PRIVATE, public_link
from .extract import (
    Document,
    candidate,
    decode,
    extract,
    looks_like_login,
    needs_verification,
)
from .network import MAX_IMAGE, MIB, Reply, Skip, is_auth_url, normalize
from .render import is_target

LIMIT = 64 * MIB
HTML_LIMIT = 16 * MIB
SOURCE = re.compile(r"<!--\s*saved from url=\(\d+\)(https?://.+?)\s*-->", re.I)
RASTER = re.compile(r"\.(?:jpe?g|gif|png|webp|bmp|avif)$", re.I)


@dataclass
class SavedPage:
    document: Document
    missing: int
    additional: tuple[Path, ...] = ()


def _read(path, size, folder=None):
    """Do not follow links or accept devices, pipes or directories as a resource."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if folder is None:
        if path.is_symlink() or not path.is_file():
            raise Skip("请选择普通网页文件。")
        fd = os.open(path, flags)
    elif os.open in os.supports_dir_fd:
        directory = os.open(folder, flags | os.O_DIRECTORY)
        try:
            fd = os.open(path.name, flags, dir_fd=directory)
        finally:
            os.close(directory)
    else:
        if folder.is_symlink() or path.is_symlink() or not path.is_file():
            raise Skip("无法读取图片。")
        if (
            path.resolve().parent != folder.resolve()
            or folder.resolve().parent != folder.parent.resolve()
        ):
            raise Skip("图片位置无效。")
        fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > size:
            raise Skip("只支持普通文件，网页文件最大 64 MB，正文最大 16 MB。")
        data = f.read(size + 1)
        if len(data) > size:
            raise Skip("文件大小超过限制。")
        return data


def _unpack(path):
    ext = path.suffix.lower()
    parts = {}
    if ext in (".html", ".htm"):
        data = _read(path, HTML_LIMIT)
        head = data[:16384].decode("utf-8", "replace")
        match = SOURCE.search(head)
        address = match[1] if match else ""
        return address, data, parts
    if ext == ".webarchive":
        archive = plistlib.loads(_read(path, LIMIT))
        main = archive["WebMainResource"]
        if main.get("WebResourceMIMEType", "text/html") not in (
            "text/html",
            "application/xhtml+xml",
        ):
            raise Skip("请选择包含网页正文的归档。")
        for item in archive.get("WebSubresources", [])[:3000]:
            if str(item.get("WebResourceMIMEType", "")).lower().startswith("image/"):
                parts[item["WebResourceURL"]] = item["WebResourceData"]
        return main["WebResourceURL"], main["WebResourceData"], parts
    if ext in (".mht", ".mhtml"):
        archive = BytesParser(policy=policy.default).parsebytes(_read(path, LIMIT))
        main = None
        for i, item in enumerate(archive.walk()):
            if i > 3000:
                break
            location = item.get("Content-Location")
            if item.get_content_type() == "text/html" and main is None:
                main = item
            elif location and item.get_content_maintype() == "image":
                parts[str(location)] = item.get_payload(decode=True)
        if main is None:
            raise Skip("这个网页文件没有正文。")
        src = main.get("Content-Location") or archive.get("Snapshot-Content-Location", "")
        return str(src), main.get_payload(decode=True), parts
    raise Skip("请选择 HTML、MHTML 或 Safari 网页归档。")


def _asset(path, src):
    # Accept a direct child of the companion folder produced by Save Page As.
    # Never open an absolute path, file URL or arbitrary sibling supplied by HTML.
    ref = urlsplit(src)
    if ref.scheme or ref.netloc:
        return None
    rel = unquote(ref.path).removeprefix("./")
    if any(c in rel for c in ("\\", ":", "\0")) or rel.count("/") != 1:
        return None
    folder, name = rel.split("/")
    if folder not in (path.stem + "_files", path.stem + ".files", path.stem + "_文件"):
        return None
    if not RASTER.search(name) or name.startswith("."):
        return None
    return path.parent / folder / name


def _clean_source(raw):
    parts = urlsplit(normalize(raw))
    if is_auth_url(parts.geturl()):
        raise Skip("请先保存实际的目标内容，不能导入登录或验证页。")
    args = "&".join(s for s in parts.query.split("&") if not PRIVATE.match(unquote(s)))
    return public_link(parts._replace(query=args).geturl(), "")


def read_saved(path: Path, mode: str, expected="") -> SavedPage:
    """Read one top-level document and only the images contained in its save."""
    try:
        return _read_saved(path, mode, expected)
    except Skip:
        raise
    except Exception as exc:
        raise Skip("无法读取网页文件。请重新用浏览器保存完整网页后再试。") from exc


def _read_saved(path, mode, expected):
    origin, data, parts = _unpack(path)
    if not isinstance(data, bytes) or not data or len(data) > HTML_LIMIT:
        raise Skip("网页内容为空或超过 16 MB。")
    reply = Reply("", 200, {"content-type": "text/html"}, data)
    html = decode(reply)
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.select("script,style,template,noscript,object,embed,iframe,video,audio"):
        el.decompose()
    if not origin and (link := soup.select_one('link[rel="canonical"][href]')):
        origin = link.get("href")
    if not origin or not (address := _clean_source(origin)):
        raise Skip("文件中没有可确认的原网址。请用浏览器保存完整网页或网页归档。")
    if expected and not is_target(address, expected):
        raise Skip("所选文件与本次目标网址不一致，请选择对应页面。")
    reply.url = address
    text = soup.get_text(" ", strip=True)[:8000]
    if (
        looks_like_login(text)
        or looks_like_login(html)
        or needs_verification(reply, html)
        or soup.select_one('input[type=password],input[autocomplete="one-time-code"]')
    ):
        raise Skip("该文件仍是登录或核验页。请等实际内容出现后重新保存。")
    for el in soup.select("input,select,textarea,button,[contenteditable=true],canvas"):
        el.decompose()
    for link in soup.select("a[href]"):
        href = str(link["href"])
        if href.lower().startswith("file:") or any(
            PRIVATE.match(unquote(s)) for s in urlsplit(href).query.split("&")
        ):
            del link["href"]
    # Resolve resources against the same base as the document parser.
    base = candidate(soup.base.get("href", ""), address) if soup.base else ""
    base = base or address
    files = {}
    if path.suffix.lower() in (".htm", ".html") and mode != "text":
        for image in soup.select("img[src]")[:500]:
            src = image["src"]
            if asset := _asset(path, src):
                files[candidate(src, base)] = asset
    resources = {candidate(k, base): v for k, v in parts.items() if isinstance(k, str)}
    doc = extract(reply, str(soup), mode)
    doc.links.clear()
    doc.next_pages.clear()
    budget = LIMIT
    available = {}
    kept = []
    missing = 0
    for pic in doc.pictures:
        for src in pic.sources:
            if src.startswith("data:image/"):
                pic.sources = [src]
                break
            if src not in available:
                available[src] = ""
                with suppress(Skip, OSError, ValueError):
                    if src in files:
                        file = files[src]
                        content = _read(file, min(MAX_IMAGE, budget), file.parent)
                    else:
                        content = resources.get(src)
                    if not isinstance(content, bytes) or not 0 < len(content) <= min(
                        MAX_IMAGE, budget
                    ):
                        continue
                    budget -= len(content)
                    fmt = image_info(content)[0]
                    encoded = base64.b64encode(content).decode("ascii")
                    available[src] = f"data:image/{fmt};base64,{encoded}"
            if available[src]:
                pic.sources = [available[src]]
                break
        else:
            pic.node.decompose()
            missing += 1
            continue
        kept.append(pic)
    doc.pictures = kept
    if not doc.pictures and (mode == "images" or not doc.text):
        raise Skip("文件中没有所选内容。请保存完整网页，并保留同名图片文件夹。")
    return SavedPage(doc, missing)
