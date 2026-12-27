"""One stable number per local image, one index row per distinct use."""

from __future__ import annotations

import csv
from html import escape
from io import StringIO
from itertools import groupby
from pathlib import PurePosixPath
from urllib.parse import quote_plus

from .catalog import is_1688

COLUMNS = {
    "number": "图片编号",
    "title": "标题",
    "price": "页面价格",
    "seller": "店铺",
    "product_id": "商品编号",
    "target_url": "商品或相关链接",
    "link_kind": "链接类型",
    "seller_url": "店铺网址",
    "file": "本地图片",
    "caption": "图片说明",
    "page": "来源页码",
    "page_url": "来源网页",
    "source": "图片原址",
    "matched_by": "匹配方式",
    "batch": "列表批次",
}
FIELDS = (
    "title",
    "price",
    "seller",
    "seller_url",
    "product_id",
    "target_url",
    "matched_by",
    "link_kind",
)


def number(file):
    return int(PurePosixPath(file).name.split("-", 1)[0])


def rows_for(entry, page):
    """Keep file order even when two URLs have the same bytes."""
    by_file = {}
    for ref in entry.references:
        by_file.setdefault(ref["file"], []).append(ref)
    rows = []
    used = set()
    for file, caption in entry.images:
        for ref in by_file.get(file, [{}]):
            row = {k: ref.get(k, "") for k in FIELDS}
            row.update(
                number=number(file),
                file=file,
                caption=ref.get("caption") or caption,
                page=page,
                page_url=entry.url,
                batch=entry.batch or "",
            )
            key = (file, row["target_url"], row["title"], row["seller_url"], row["price"])
            if key in used:
                continue
            used.add(key)
            rows.append(row)
    return rows


def full_index(entries, assets):
    by_file = {item["file"]: item for item in assets}
    rows = []
    seen = set()
    for page, entry in enumerate(entries, 1):
        for row in rows_for(entry, page):
            row["source"] = by_file[row["file"]]["source"]
            rows.append(row)
            seen.add(row["file"])
    # A cancelled job can have a few finished files even without a complete page.
    for file, asset in by_file.items():
        if file not in seen:
            rows.append(
                {
                    **dict.fromkeys(COLUMNS, ""),
                    "number": number(file),
                    "source": asset["source"],
                    "file": file,
                }
            )
    return sorted(rows, key=lambda row: row["number"])


def csv_text(rows):
    def cell(value):
        # Don't let captions, page titles etc. become spreadsheet formulas.
        s = str(value).replace("\x00", "")
        return (
            "'" + s
            if s.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
            or s.startswith(("\t", "\r", "\n"))
            else s
        )

    data = StringIO(newline="")
    writer = csv.writer(data)
    writer.writerow(COLUMNS.values())
    for row in rows:
        writer.writerow([cell(row[key]) for key in COLUMNS])
    return "\ufeff" + data.getvalue()


def related(row):
    if row["target_url"]:
        yield "商品详情" if row["link_kind"] == "product" else "关联网页", row["target_url"]
    if row["seller_url"]:
        yield "进入店铺", row["seller_url"]
    if not row["target_url"] and row["title"] and row["price"] and is_1688(row["page_url"]):
        yield (
            "按标题搜索",
            "https://s.1688.com/selloffer/offer_search.htm?keywords=" + quote_plus(row["title"]),
        )


def card_grid(rows, page=0):
    cards = []
    for n, group in groupby(rows, key=lambda row: row["number"]):
        uses = list(group)
        first = uses[0]
        file = escape(first["file"])
        label = f"图片 {n:02d}"
        anchor = f"image-{n:04d}"
        here = f"p{page}-{anchor}" if page else anchor
        title = escape(first["title"] or first["caption"] or label)
        href = f"images.html#{anchor}" if page else f"#{anchor}"
        details = []
        for row in uses:
            desc = escape(row["title"] or row["caption"])
            seller = escape(row["seller"])
            price = escape(row["price"])
            is_product = row["link_kind"] == "product"
            extra = ""
            if price or seller:
                extra = f'<div class="meta"><strong>{price}</strong><span>{seller}</span></div>'
            links = []
            for name, url in related(row):
                links.append(
                    f'<a rel="noopener noreferrer" target="_blank" href="{escape(url)}">{name} ↗</a>'
                )
            if row["page"] and (not page or not links):
                location = f"第 {row['batch']} 批" if row.get("batch") else f"第 {row['page']} 页"
                links.append(
                    f'<a class="muted" href="index.html#page-{row["page"]}">来源{location}</a>'
                    if not page
                    else f'<a rel="noopener noreferrer" target="_blank" href="{escape(row["page_url"])}">来源网页 ↗</a>'
                )
            heading = f'<div class="caption">{desc}</div>' if desc and desc != label else ""
            if is_product and row["product_id"]:
                extra += f'<div class="sku">商品号 {escape(row["product_id"])}</div>'
            elif price and not is_product and page:
                extra += '<div class="sku">未识别到商品直链</div>'
            details.append(
                f'<div class="use">{heading}{extra}<div class="links">{"".join(links)}</div></div>'
            )
        loading = "eager" if len(cards) < 8 else "lazy"
        cards.append(
            f'<figure id="{here}"><a href="{file}" title="查看本地原图">'
            f'<img loading="{loading}" src="{file}" alt="{title}"></a>'
            f'<figcaption><div class="label"><a href="{href}">{label}</a>'
            f'<a class="muted" href="{file}">本地大图</a></div>{"".join(details)}</figcaption></figure>'
        )
    return '<div class="grid">' + "".join(cards) + "</div>"


def index_body(rows, site):
    numbers = list(dict.fromkeys(r["number"] for r in rows))
    linked = len({r["number"] for r in rows if r["link_kind"] == "product"})
    count = f"{len(numbers)} 张图片"
    if linked:
        count += f" · {linked} 张有关联商品"
    jumps = "".join(
        f'<a href="#image-{n:04d}" aria-label="定位图片 {n}">{n:02d}</a>' for n in numbers
    )
    return (
        f'<div class="brand"><a href="index.html">PageHarbor</a> <b>／</b> 图片索引</div>'
        f'<h1>{site}</h1><p class="summary">{count} · 点图片查看本地文件，带 ↗ 的链接需要联网。</p>'
        '<div class="tools"><a href="index.html">返回离线文档</a><a href="images.csv" download>下载 CSV 表格 ↓</a></div>'
        f'<details class="jump"><summary>按编号定位图片</summary><div>{jumps}</div></details>'
        + card_grid(rows)
    )
