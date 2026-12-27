"""Wait for public page content. Never capture account or verification screens."""

from __future__ import annotations

import re
import time
from pathlib import Path
from threading import Event
from urllib.parse import parse_qsl, urlsplit

from .catalog import PRIVATE, TRACKING
from .network import MAX_PAGE, Skip, is_auth_url, normalize, same_site

UI = Path(__file__).with_name("ui")
PROBE = (UI / "probe.js").read_text(encoding="utf-8")
OFFER = (UI / "offer.js").read_text(encoding="utf-8").strip()
READ_PAGE = (UI / "snapshot.js").read_text(encoding="utf-8").replace("__PROJECT_OFFER__", OFFER)


class NeedsUser(Skip):
    """An interactive client may wait here for the user's action."""


class RenderControl:
    def __init__(self):
        self.retry = Event()
        self.skip = Event()


def is_target(address: str, expected: str) -> bool:
    """Compare the site and public path, never require identical tracking parameters."""
    if is_auth_url(address) or not same_site(address, expected):
        return False

    def path(value):
        return re.sub(
            r"/(?:index|default)\.html?$", "", urlsplit(value).path.rstrip("/"), flags=re.I
        )

    if path(address) != path(expected):
        return False
    # Additional login/tracking parameters should not prevent a return to a
    # product or search, but page=2 and page=1 are different documents.
    params = parse_qsl(urlsplit(address).query, keep_blank_values=True)
    for key, value in parse_qsl(urlsplit(expected).query, keep_blank_values=True):
        if TRACKING.match(key + "=") or PRIVATE.match(key + "="):
            continue
        if (key, value) not in params:
            return False
    return True


def snapshot(viewer, expected):
    before = normalize(viewer.get_current_url() or "")
    if not is_target(before, expected):
        raise NeedsUser("请先回到目标页面。")
    current = viewer.evaluate_js(READ_PAGE)
    if not isinstance(current, dict):
        raise Skip("网页尚未就绪，未保存空白页。")
    address = normalize(viewer.get_current_url() or "")
    if address != before or normalize(current.get("address", "")) != address:
        raise NeedsUser("页面正在跳转。")
    html = current.get("markup")
    if not isinstance(html, str) or not html or len(html.encode()) > MAX_PAGE:
        raise Skip("网页为空或超过单页大小上限。")
    return address, html


def wait_for_page(viewer, expected, stop, progress, timeout=30, *, control=None, pause=None):
    """Wait through login and challenges, then import only the requested page."""
    control = control or RenderControl()
    start = time.monotonic()
    last = first_content = stable_since = waiting = None
    returned_once = False
    landing_since = None

    def pending(kind, message):
        nonlocal waiting, first_content, last
        if pause is None:
            raise NeedsUser(message)
        if waiting != kind:
            pause(kind, message)
        waiting, first_content, last = kind, None, None

    while not stop.wait(0.5 if waiting else 0.32):
        if control.skip.is_set() or viewer.events.closed.is_set():
            return None
        now = time.monotonic()
        if control.retry.is_set():
            control.retry.clear()
            if waiting in ("login", "away", "timeout"):
                viewer.load_url(expected)
                viewer.show()
                first_content = last = waiting = None
                start = now
                progress("已在当前窗口重新打开目标页，等待内容显示…")
                continue
            if waiting == "verify":
                waiting = None
                start = now
                progress("正在确认验证后的页面…")
        if not waiting and first_content is None and now - start >= timeout:
            pending("timeout", "网页加载较慢。可继续等待，或重新打开目标页。")
        if not viewer.events.loaded.is_set():
            continue
        try:
            raw = viewer.get_current_url()
            if not raw or raw == "about:blank":
                continue
            address = normalize(raw)
            if is_auth_url(address):
                pending("login", "等待你在网站确认登录，返回后自动继续。")
                continue
            if not is_target(address, expected):
                # A successful sign-in sometimes lands on the site's homepage.
                # Do not archive that page or loop if the server redirects again.
                if waiting == "login" and not returned_once and same_site(address, expected):
                    if landing_since is None:
                        landing_since = now
                    elif now - landing_since >= 1.5:
                        returned_once = True
                        viewer.load_url(expected)
                        first_content = last = waiting = None
                        start = now
                        progress("已回到目标网站，正在恢复原页面…")
                    continue
                pending("away", "当前页不在目标网址。请返回目标页，已加入的内容会保留。")
                continue
            landing_since = None
            state = viewer.evaluate_js(PROBE)
        except Skip:
            raise
        except Exception:
            # A navigation can invalidate the document during evaluation.
            last = None
            continue
        if not isinstance(state, dict):
            continue
        kind = state.get("kind")
        if kind == "verify":
            pending("verify", "等待你在网站完成人机验证，正文出现后自动继续。")
            continue
        if kind == "login":
            pending("login", "等待你在网站确认登录，返回后自动继续。")
            continue
        if kind != "ready":
            last = first_content = None
            continue
        if normalize(state.get("address", "")) != address:
            continue
        if waiting:
            waiting = None
            start = now
            progress("已回到目标页面，正在检查内容…")
        signature = (
            address,
            state["count"],
            state["links"],
            state["chars"] // 32,
            state.get("loaded", 0),
        )
        if signature != last:
            stable_since = now
            last = signature
            progress(f"浏览器加载中 · {state['chars']} 字 · {state['count']} 张候选图")
        if first_content is None:
            first_content = now
        settled = now - stable_since >= 1.6 and now - first_content >= 2.6
        if (
            settled and (state.get("complete") or now - first_content > 5)
        ) or now - first_content >= 12:
            if stop.is_set() or control.skip.is_set():
                return None
            try:
                actual, html = snapshot(viewer, expected)
            except NeedsUser:
                last = first_content = None
                continue
            if actual == address:
                return actual, html
            first_content = last = None
    return None
