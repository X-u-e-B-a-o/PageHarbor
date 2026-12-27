"""Wait for public page content. Never capture account or verification screens."""

from __future__ import annotations

import re
import time
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event
from urllib.parse import parse_qsl, urlsplit

from .catalog import PRIVATE, TRACKING
from .network import MAX_PAGE, Skip, is_auth_url, is_verification_url, normalize, same_site

UI = Path(__file__).with_name("ui")
PROBE = (UI / "probe.js").read_text(encoding="utf-8")
SCROLL_LIST = (UI / "scroll.js").read_text(encoding="utf-8").replace("__PROBE__", PROBE.strip())
OFFER = (UI / "offer.js").read_text(encoding="utf-8").strip()
READ_PAGE = (
    (UI / "snapshot.js")
    .read_text(encoding="utf-8")
    .replace("__PROJECT_OFFER__", OFFER)
    .replace("__PROBE__", PROBE.strip())
)


class NeedsUser(Skip):
    """An interactive client may wait here for the user's action."""


class OpenInteractive(Exception):
    """An explicit click asked the job thread to open a visible browser."""


class RenderControl:
    def __init__(self):
        self.open_window = Event()
        self.retry = Event()
        self.skip = Event()
        self.selecting = Event()
        self.imported: SimpleQueue = SimpleQueue()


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
    if not isinstance(current, dict) or current.get("blocked"):
        raise NeedsUser("页面仍在跳转或需要网站确认。")
    address = normalize(viewer.get_current_url() or "")
    if address != before or normalize(current.get("address", "")) != address:
        raise NeedsUser("页面正在跳转。")
    html = current.get("markup")
    if not isinstance(html, str) or not html or len(html.encode()) > MAX_PAGE:
        raise Skip("网页为空或超过单页大小上限。")
    return address, html


def wait_for_page(
    viewer, expected, stop, progress, timeout=30, *, control=None, pause=None, feed=None
):
    """Wait through login and challenges, then import only the requested page."""
    control = control or RenderControl()
    start = time.monotonic()
    last = first_content = stable_since = waiting = None
    auth_since = None
    auth_hops = 0
    previous_host = ""
    auth_seen = False
    scrolled_at = last_step = baseline = None
    last_check = 0.0
    retried_scroll = False
    tick = getattr(viewer, "tick", None)

    def pending(kind, message):
        nonlocal waiting, first_content, last
        if pause is None:
            raise NeedsUser(message)
        if waiting != kind:
            pause(kind, message)
        waiting, first_content, last = kind, None, None

    def login(host, now):
        nonlocal auth_since, previous_host, auth_hops, auth_seen
        auth_seen = True
        if auth_since is None:
            auth_since = now
        if host != previous_host:
            auth_hops += 1
        previous_host = host
        if auth_hops >= 3 or now - auth_since >= 25:
            pending("login_loop", "网站仍停在登录或身份核验页，尚未返回目标内容。")
        else:
            pending("login", "正在等待网站确认。目标页出现后会自动继续。")

    while not stop.wait(0.45 if waiting else 0.32):
        if control.skip.is_set():
            if feed:
                feed.interrupted = True
                feed.reason = "已停止滚动"
            return None
        try:
            return control.imported.get_nowait()
        except Empty:
            pass
        if tick:
            tick()
        if control.selecting.is_set():
            continue
        if control.open_window.is_set() and waiting and getattr(viewer, "headless", False):
            raise OpenInteractive
        if viewer.events.closed.is_set():
            if feed:
                feed.interrupted = True
                feed.reason = "浏览窗口已关闭"
            return None
        now = time.monotonic()
        retry = control.retry.is_set()
        control.retry.clear()
        if feed and not waiting and now - start >= 16:
            feed.reason = "等待下一批内容超时"
            return None
        if not waiting and first_content is None and now - start >= timeout:
            if auth_seen:
                pending("callback", "正在等待网站返回可读取的目标内容。")
            else:
                pending("timeout", "网页加载较慢，仍在等待内容。")
        if not viewer.events.loaded.is_set():
            continue
        try:
            raw = viewer.get_current_url()
            if not raw or raw == "about:blank":
                continue
            if not raw.startswith(("https://", "http://")):
                pending("away", "当前窗口没有显示目标网页，请检查浏览器。")
                continue
            address = normalize(raw)
            host = urlsplit(address).hostname
            if is_verification_url(address):
                auth_seen = True
                pending("verify", "网站要求验证。返回原目标后自动继续，不会保存验证页。")
                continue
            if is_auth_url(address):
                login(host, now)
                continue
            previous_host = ""
            if not is_target(address, expected):
                # A same-site callback can itself be part of identity verification.
                # Never navigate away automatically or replay an earlier click.
                if retry and waiting == "away" and not auth_seen:
                    viewer.load_url(expected)
                    first_content = last = waiting = None
                    start = now
                    progress("正在重新打开目标页…")
                    continue
                if auth_seen:
                    pending("callback", "网站已跳转，正在等待目标页。")
                else:
                    pending("away", "当前页与目标网址不同，未保存此页。")
                continue
            state = viewer.evaluate_js(PROBE)
        except Skip:
            raise
        except Exception:
            # A navigation can invalidate the document during evaluation.
            last = first_content = None
            continue
        if not isinstance(state, dict):
            last = first_content = None
            continue
        kind = state.get("kind")
        if kind == "verify":
            auth_seen = True
            pending("verify", "等待网站完成验证，目标内容出现后自动继续。")
            continue
        if kind == "login":
            login(host, now)
            continue
        if kind == "loading" and retry and waiting == "timeout" and not auth_seen:
            viewer.load_url(expected)
            first_content = last = waiting = None
            start = now
            progress("正在重新载入网页…")
            continue
        if kind != "ready":
            last = first_content = None
            continue
        if normalize(state.get("address", "")) != address:
            continue
        if waiting:
            if feed:
                scrolled_at = last_step = baseline = None
                retried_scroll = False
            waiting = None
            start = now
            progress("已回到目标页面，正在检查内容…")
        if feed and scrolled_at is None:
            if baseline is None:
                baseline = state
                progress(f"逐屏滚动，正在查找第 {feed.batch + 1} 批新增内容…")
            if state.get("items", 0) - baseline.get("items", 0) >= feed.growth or (
                not baseline.get("items") and state["chars"] > baseline["chars"] + 120
            ):
                scrolled_at = now
            elif last_step is None or now - last_step >= 0.46:
                step = viewer.evaluate_js(SCROLL_LIST)
                if not isinstance(step, dict) or step.get("kind") != "ready":
                    continue
                last_step = now
                if step.get("end") or now - start > 9:
                    scrolled_at = now
            last = first_content = None
            continue
        signature = (
            address,
            state["count"],
            state["links"],
            state["chars"] // 32,
            state.get("loaded", 0),
            state.get("items", 0),
        )
        if signature != last:
            stable_since = now
            last = signature
            if not feed:
                progress(f"浏览器加载中 · {state['chars']} 字 · {state['count']} 张候选图")
        if first_content is None:
            first_content = now
        if feed:
            if now - last_check < 1.2:
                continue
            settled = now - stable_since >= 1.0 and now - scrolled_at >= 1.8
        else:
            settled = now - stable_since >= 1.6 and now - first_content >= 2.6
        if (
            settled and (state.get("complete") or now - first_content > 5)
        ) or now - first_content >= 12:
            if stop.is_set() or control.skip.is_set():
                if feed:
                    feed.interrupted = True
                    feed.reason = "已停止滚动"
                return None
            try:
                actual, html = snapshot(viewer, expected)
            except NeedsUser:
                last = first_content = None
                continue
            if actual == address:
                if feed:
                    last_check = now
                    more = not retried_scroll and now - start < 10
                    added = feed.delta(html, collect_more=more)
                    if added:
                        progress(f"第 {feed.batch} 批新增 {feed.new_items} 条，正在整理…")
                        return actual, added
                    if feed.pending and more:
                        progress("刚出现少量条目，正在等待本批加载完成…")
                        retried_scroll = True
                        baseline = state
                        scrolled_at = last_step = last = first_content = None
                        continue
                    if now - scrolled_at >= 7.0:
                        feed.reason = "滚动后没有发现新条目"
                        return None
                    if now - scrolled_at >= 3 and not retried_scroll:
                        retried_scroll = True
                        viewer.evaluate_js(SCROLL_LIST)
                        last = first_content = None
                    continue
                return actual, html
            first_content = last = None
    return None
