"""Navigation and authorization boundaries. These tests don't contact a website."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from pageharbor.crawl import Job, Options
from pageharbor.network import Client, Reply, Skip
from pageharbor.render import PROBE, READ_PAGE, RenderControl, is_target, wait_for_page

HOME = "https://www.example.org/"
URL = HOME + "catalog/?page=2"
LOGIN = "https://login.example.net/confirm"
DONE = "https://example.org/catalog?page=2&spm=extra"
PAGE = "<main>public listing</main>"


class Clock:
    def __init__(self):
        self.seconds = 0

    def wait(self, amount):
        self.seconds += amount
        # A programming error must not leave the test in an infinite loop.
        if self.seconds > 80:
            raise AssertionError("Did not finish navigation")
        return False

    def is_set(self):
        return False


class Browser:
    def __init__(self, addresses):
        self.addresses = iter(addresses)
        self.address = None
        self.events = SimpleNamespace(loaded=Event(), closed=Event())
        self.events.loaded.set()
        self.reads = []
        self.loads = []
        self.probes = []
        self.kinds = iter([])
        self.shown = 0

    def get_current_url(self):
        self.address = next(self.addresses, self.address)
        return self.address

    def load_url(self, address):
        self.loads.append(address)
        self.address = address

    def show(self):
        self.shown += 1

    def evaluate_js(self, script):
        if script == PROBE:
            self.probes.append(self.address)
            return dict(
                address=self.address,
                kind=next(self.kinds, "ready"),
                chars=120,
                links=4,
                count=3,
                complete=True,
            )
        if script == READ_PAGE:
            self.reads.append(self.address)
            return {"address": self.address, "markup": PAGE}
        raise AssertionError("Unexpected script")


class Navigation(unittest.TestCase):
    def render(self, browser, expected=URL, on_pause=None, timeout=30):
        clock = Clock()
        self.control = RenderControl()
        self.states = []

        def pause(key, msg):
            self.states.append(key)
            if on_pause:
                on_pause(key)

        with patch("pageharbor.render.time.monotonic", side_effect=lambda: clock.seconds):
            return wait_for_page(
                browser,
                expected,
                clock,
                lambda _: None,
                control=self.control,
                pause=pause,
                timeout=timeout,
            )

    def test_tracking_and_home_aliases_never_admit_another_product(self):
        self.assertTrue(is_target(DONE, URL))
        self.assertTrue(is_target("https://example.org/index.html?ref=return", HOME))
        for address in (
            LOGIN,
            HOME + "login",
            HOME + "orders",
            HOME + "catalog?page=1",
            HOME + "catalog",
            "https://other.org/catalog?page=2",
        ):
            self.assertFalse(is_target(address, URL))
        self.assertFalse(is_target(HOME + "login", HOME + "login"))

    def test_login_redirect_and_query_resume_without_click(self):
        browser = Browser([LOGIN] * 5 + [DONE])
        self.assertEqual(self.render(browser), (DONE, PAGE))
        self.assertEqual(self.states, ["login"])
        self.assertNotIn(LOGIN, browser.probes)
        self.assertEqual(browser.reads, [DONE])
        self.assertFalse(browser.loads)

    def test_login_stuck_returns_in_same_view(self):
        browser = Browser([LOGIN])
        self.assertEqual(
            self.render(browser, on_pause=lambda _: self.control.retry.set()), (URL, PAGE)
        )
        self.assertEqual(browser.loads, [URL])
        self.assertEqual(browser.shown, 1)
        self.assertEqual(browser.reads, [URL])

    def test_login_landing_restores_original_page_only_once(self):
        browser = Browser([LOGIN, HOME])
        self.assertEqual(self.render(browser), (URL, PAGE))
        self.assertEqual(browser.loads, [URL])
        self.assertEqual(browser.reads, [URL])

    def test_verification_recovers_without_reload(self):
        browser = Browser([URL])
        browser.kinds = iter(["verify"] * 4 + ["loading"] * 3)
        self.assertEqual(self.render(browser), (URL, PAGE))
        self.assertEqual(self.states, ["verify"])
        self.assertEqual(browser.reads, [URL])
        self.assertFalse(browser.loads)

    def test_skip_or_close_cannot_import_unrelated_page(self):
        browser = Browser(["https://other.org/"])
        self.assertIsNone(self.render(browser, on_pause=lambda _: self.control.skip.set()))
        self.assertEqual(self.states, ["away"])
        self.assertFalse(browser.probes)
        browser = Browser([URL])
        browser.events.closed.set()
        self.assertIsNone(self.render(browser))
        self.assertFalse(browser.reads)

    def test_timeout_retry_uses_original_url(self):
        browser = Browser([URL])
        browser.kinds = iter(["loading"] * 7)
        self.assertEqual(
            self.render(browser, on_pause=lambda _: self.control.retry.set(), timeout=2),
            (URL, PAGE),
        )
        self.assertEqual(browser.loads, [URL])
        self.assertEqual(browser.reads, [URL])

    def test_dynamic_shell_and_redirect_open_only_the_public_target(self):
        for reply in (
            Reply(URL, 302, {"location": LOGIN + "?code=private"}, b""),
            Reply(URL, 200, {}, b"<title>Sign in</title><form><input type=password></form>"),
            Reply(
                URL, 200, {}, b'<h1>Title</h1><div id="app"></div><script src="bundle.js"></script>'
            ),
            Reply(URL, 200, {}, b'<nav>Next</nav>Header<script>document.write("content")</script>'),
        ):
            client = Client(Event())
            with (
                TemporaryDirectory() as temp,
                patch.object(client, "_get", return_value=reply) as get,
            ):
                requested = []

                def render(url, reason, recorded=requested):
                    recorded.append(url)
                    return PAGE

                result = Job(Options(URL), Path(temp), manual=render, client=client).run()
                self.assertEqual(result.status, "done", result.message)
                self.assertEqual(requested, [URL])
                get.assert_called_once_with(URL, "page")
                doc = (result.folder / "index.html").read_text()
                self.assertIn("public listing", doc)
                self.assertNotIn("private", doc)
                self.assertNotIn("password", doc)

    def test_error_and_login_pages_are_never_imported(self):
        for response in ("<title>Sign in</title><input type=password>", "<punish-component>"):
            job = Job(Options(HOME), Path("."), manual=lambda *_, body=response: body)
            with self.assertRaises(Skip):
                job._document(Reply(HOME, 200, {}, b'<div id="root"></div><script></script>'))
