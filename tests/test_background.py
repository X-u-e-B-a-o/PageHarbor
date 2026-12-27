"""Window ownership and focus behavior without any visible browser."""

import unittest
from threading import Event
from unittest.mock import MagicMock, call, patch

from pageharbor.chrome import ChromeUnavailable, ChromeView
from pageharbor.desktop import Desktop
from pageharbor.feed import FeedCursor
from pageharbor.render import OpenInteractive

HOME = "https://www.1688.com/"
OTHER = "https://example.org/"
PAGE = "<main>Public page</main>"


def chrome(headless=True):
    view = MagicMock()
    view.headless = headless
    view.events.closed = Event()
    view.policy.return_value = (200, set())
    return view


class Background(unittest.TestCase):
    def setUp(self):
        self.app = Desktop()
        self.app._state = {"status": "running"}
        self.native = MagicMock()
        self.native.events.closed.is_set.return_value = False
        # Do not create a native view, attach title bars, or launch Playwright.
        self.create = self.enterContext(
            patch("pageharbor.desktop.webview.create_window", return_value=self.native)
        )
        self.enterContext(patch("pageharbor.desktop.sys", platform="test"))
        self.new_chrome = self.enterContext(
            patch("pageharbor.desktop.ChromeView", side_effect=chrome)
        )

    def test_regular_pages_and_scroll_are_always_hidden(self):
        with patch.object(self.app, "_wait", return_value=(OTHER, PAGE)):
            self.app._render(OTHER, "dynamic")
            self.app._render(OTHER + "page-2", "dynamic")
            self.app._advance(OTHER + "page-2", FeedCursor(OTHER + "page-2"))
        self.create.assert_called_once()
        self.assertTrue(self.create.call_args.kwargs["hidden"])
        self.native.load_url.assert_called_once_with(OTHER + "page-2")
        self.native.show.assert_not_called()
        self.native.restore.assert_not_called()
        self.new_chrome.assert_not_called()

    def test_chrome_failure_and_verify_pause_do_not_raise_the_fallback(self):
        self.new_chrome.side_effect = ChromeUnavailable()

        def wait(view, url, feed):
            self.app._render_status("verify", "Waiting")
            self.assertTrue(self.app._snapshot()["background"])
            self.app._continue(skip=True)
            return None

        with patch.object(self.app, "_wait", side_effect=wait):
            self.assertIsNone(self.app._render(HOME, "dynamic"))
        self.assertTrue(self.create.call_args.kwargs["hidden"])
        self.native.show.assert_not_called()
        self.native.restore.assert_not_called()

    def test_chrome_is_headless_until_manual_action_and_is_reused_afterward(self):
        views = []

        def wait(view, url, feed):
            views.append(view)
            if view.headless:
                self.app._open_viewer()  # stale requests during automatic rendering are ignored
                self.assertFalse(self.app._control.open_window.is_set())
                self.app._render_status("verify", "Waiting")
                self.assertTrue(self.app._snapshot()["background"])
                self.assertFalse(self.app._control.open_window.is_set())
                self.app._open_viewer()
                self.assertTrue(self.app._control.open_window.is_set())
                raise OpenInteractive
            return url, PAGE

        with patch.object(self.app, "_wait", side_effect=wait):
            self.assertEqual(self.app._render(HOME, "dynamic"), PAGE)
            self.assertEqual(self.app._advance(HOME, FeedCursor(HOME)), PAGE)
        self.assertEqual(
            self.new_chrome.call_args_list, [call(headless=True), call(headless=False)]
        )
        self.assertIs(views[1], views[2])
        views[0].destroy.assert_called_once()
        views[1].load_url.assert_called_once_with(HOME)
        for view in views:
            view.show.assert_not_called()
        self.create.assert_not_called()

    def test_no_rendering_or_verification_can_promote_itself(self):
        view = chrome()
        self.new_chrome.side_effect = None
        self.new_chrome.return_value = view

        def pause_and_skip(*args):
            self.app._render_status("verify", "Waiting")
            self.assertFalse(self.app._control.open_window.is_set())
            self.app._continue(skip=True)

        with patch.object(self.app, "_wait", side_effect=pause_and_skip):
            self.app._render(HOME, "dynamic")
        self.new_chrome.assert_called_once_with(headless=True)
        self.create.assert_not_called()
        view.show.assert_not_called()

    def test_explicit_preview_is_still_visible(self):
        self.app._pending = OTHER
        self.app._state = {"status": "preview"}
        self.app._open_viewer()
        self.assertFalse(self.create.call_args.kwargs["hidden"])

    def test_default_chrome_invocation_is_headless_and_ignores_focus(self):
        with patch("playwright.sync_api.sync_playwright") as factory:
            view = ChromeView()
            try:
                launch = factory.return_value.start.return_value.chromium.launch
                self.assertIs(launch.call_args.kwargs["headless"], True)
                view.show()
                self.assertFalse(view.focus.is_set())
            finally:
                view.destroy()
