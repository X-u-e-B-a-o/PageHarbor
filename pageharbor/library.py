"""Small, on-demand index of finished archives, with no browsing history database."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .network import Skip, normalize

DIRECTORY = re.compile(r"^[a-zA-Z0-9._-]{1,65}_\d{8}_\d{6}(?:_\d+)?$")


def item_path(base: Path, name: str, document: bool) -> Path:
    if not isinstance(name, str) or not DIRECTORY.fullmatch(name):
        raise Skip("归档名称无效。")
    folder = base / name
    if folder.is_symlink() or not folder.is_dir():
        raise Skip("找不到归档，请检查文件是否已经移动。")
    for filename in ("manifest.json", "index.html", "archive.md"):
        path = folder / filename
        if path.is_symlink() or not path.is_file():
            raise Skip("归档文件不完整，请检查保存位置。")
    return folder / "index.html" if document else folder


def recent(base: Path, limit: int = 30) -> list[dict]:
    if not base.is_dir():
        return []
    candidates = (p for p in base.iterdir() if DIRECTORY.fullmatch(p.name))
    items = []
    for folder in candidates:
        try:
            manifest = item_path(base, folder.name, False) / "manifest.json"
            if manifest.stat().st_size > 8 * 1024 * 1024:
                continue
            data = json.loads(manifest.read_text(encoding="utf-8"))
            pages, images = data["pages"], data["images"]
            if not isinstance(pages, list) or not isinstance(images, list):
                continue
            url = normalize(str(data["source"]))
            host = urlsplit(url).netloc
            when = datetime.fromisoformat(data["created"])
            title = pages[0].get("title", host) if pages else host
            if not isinstance(title, str):
                continue
            items.append(
                {
                    "id": folder.name,
                    "title": " ".join(title.split())[:180] or host,
                    "site": host,
                    "pages": len(pages),
                    "extraBatches": sum(
                        isinstance(entry, dict) and entry.get("kind") == "scroll" for entry in pages
                    ),
                    "images": len(images),
                    "date": when.strftime("%Y-%m-%d %H:%M"),
                }
            )
        except (OSError, AttributeError, ValueError, TypeError, KeyError, Skip, RecursionError):
            continue
    return sorted(items, key=lambda item: (item["date"], item["id"]), reverse=True)[:limit]
