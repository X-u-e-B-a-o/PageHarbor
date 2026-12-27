"""A private browser. Automatic rendering is headless and never requests focus."""

from __future__ import annotations

import re
from contextlib import suppress
from threading import Event
from types import SimpleNamespace

from .network import Skip, is_auth_url, normalize
from .render import is_target


class ChromeUnavailable(Exception):
    """The installed Chrome channel or the browser driver could not start."""


class ChromeView:
    """A new, non-persistent context for exactly one job, with no desktop bridge."""

    def __init__(self, *, headless: bool = True):
        self.headless = headless
        self.events = SimpleNamespace(loaded=Event(), closed=Event())
        self.focus = Event()
        self._driver = self._browser = self._context = None
        self._target = ""
        self._selected = None
        self._main = None
        self._visited = []
        self._policies = {}
        try:
            from playwright.sync_api import sync_playwright

            self._driver = sync_playwright().start()
            self._browser = self._driver.chromium.launch(
                channel="chrome", headless=headless, chromium_sandbox=True, timeout=12000
            )
            self._browser.on("disconnected", lambda _: self.events.closed.set())
            size = (
                {"viewport": {"width": 1360, "height": 900}} if headless else {"no_viewport": True}
            )
            self._context = self._browser.new_context(**size, accept_downloads=False)
            self._context.on("page", self._track)
            self._context.on("response", self._response)
            self._main = self._context.new_page()
            self._selected = self._main
        except Exception as exc:
            self.destroy()
            raise ChromeUnavailable() from exc

    def _track(self, page):
        def navigated(frame):
            if frame != page.main_frame:
                return
            if page in self._visited:
                self._visited.remove(page)
            self._visited.append(page)

        def closed(*_):
            if page in self._visited:
                self._visited.remove(page)
            self._policies.pop(page, None)

        page.on("framenavigated", navigated)
        page.on("close", closed)
        navigated(page.main_frame)

    def _response(self, response):
        try:
            if not response.request.is_navigation_request():
                return
            frame = response.frame
            if frame != frame.page.main_frame or not self._target:
                return
            address = normalize(response.url)
            if not is_target(address, self._target):
                return
            value = response.headers.get("x-robots-tag", "")
            self._policies[frame.page] = (response.status, set(re.findall("[a-z]+", value.lower())))
        except Exception:
            # Detached frames can disappear during a redirect.
            return

    def policy(self):
        return self._policies.get(self._selected, (200, set()))

    def load_url(self, url):
        from playwright.sync_api import Error, TimeoutError

        if self.events.closed.is_set():
            raise Skip("独立浏览器已关闭。")
        self._target = url
        self._policies.clear()
        self._visited.clear()
        page = self._selected
        if not page or page.is_closed():
            page = self._context.new_page()
        self._main = self._selected = page
        self._visited.append(page)
        try:
            page.goto(url, wait_until="commit", timeout=12000)
        except TimeoutError:
            # The page may still commit. Keep observing it without a second GET.
            return
        except Error as exc:
            if not self._context.pages or not self._browser.is_connected():
                self.events.closed.set()
            elif "ERR_ABORTED" not in str(exc) and not page.is_closed():
                raise Skip("Chrome 无法打开目标页，请检查网络或网址。") from exc

    def tick(self):
        """Pump the driver while the job waits. Follow a returning tab or its popup."""
        if not self._browser.is_connected() or not self._context.pages:
            self.events.closed.set()
            return
        try:
            self._context.pages[-1].wait_for_timeout(5)
        except Exception:
            if not self._browser.is_connected():
                self.events.closed.set()
            return
        tabs = [p for p in self._visited if not p.is_closed()]
        if not tabs:
            if not self._context.pages:
                self.events.closed.set()
            return
        self._selected = self._main if self._main in tabs else tabs[-1]
        # Whichever tab most recently navigated to a login host or the exact
        # target takes priority. A background advert must never be snapshotted.
        for page in reversed(tabs):
            try:
                url = normalize(page.url)
                if is_auth_url(url) or is_target(url, self._target):
                    self._selected = page
                    break
            except Skip:
                continue
        self.events.loaded.set()
        if not self.headless and self.focus.is_set():
            self.focus.clear()
            with suppress(Exception):
                self._selected.bring_to_front()

    def show(self):
        # The desktop UI may call this from another thread.
        if not self.headless:
            self.focus.set()

    def get_current_url(self):
        if self._selected and not self._selected.is_closed():
            return self._selected.url
        return None

    def evaluate_js(self, script):
        page = self._selected
        url = self.get_current_url()
        if not url or not is_target(normalize(url), self._target):
            return None
        # A navigation may commit between reading page.url and running JS.
        return page.evaluate(
            "(before) => { if (location.href !== before) return null; return " + script + "\n}",
            url,
        )

    def destroy(self):
        self.events.closed.set()
        for obj, method in (
            (self._context, "close"),
            (self._browser, "close"),
            (self._driver, "stop"),
        ):
            if obj is not None:
                with suppress(Exception):
                    getattr(obj, method)()
        self._context = self._browser = self._driver = None
        self._visited.clear()
        self._policies.clear()
