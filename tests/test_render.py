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

    def test_challenge_redirect_is_never_read_or_reloaded(self):
        offer = "https://detail.1688.com/offer/12345678901.html"
        check = offer + "/_____tmd_____/punish"
        browser = Browser([check] * 6 + [offer])
        self.assertEqual(self.render(browser, expected=offer), (offer, PAGE))
        self.assertEqual(self.states, ["verify"])
        self.assertNotIn(check, browser.probes)
        self.assertEqual(browser.reads, [offer])
        self.assertEqual(browser.loads, [])
        self.assertFalse(is_target(check, check))

    def test_login_redirect_and_query_resume_without_click(self):
        browser = Browser([LOGIN] * 5 + [DONE])
        self.assertEqual(self.render(browser), (DONE, PAGE))
        self.assertEqual(self.states, ["login"])
        self.assertNotIn(LOGIN, browser.probes)
        self.assertEqual(browser.reads, [DONE])
        self.assertFalse(browser.loads)

    def test_retry_during_auth_never_restarts_login(self):
        browser = Browser([LOGIN] * 60 + [DONE])
        self.assertEqual(
            self.render(browser, on_pause=lambda _: self.control.retry.set()), (DONE, PAGE)
        )
        self.assertEqual(self.states, ["login", "login_loop"])
        self.assertEqual(browser.reads, [DONE])
        self.assertFalse(browser.loads)
        self.assertNotIn(LOGIN, browser.probes)

    def test_two_login_hosts_and_same_site_identity_never_force_return(self):
        first = "https://login.1688.com/confirm"
        other = "https://login.taobao.com/check"
        base = "https://www.1688.com/"
        path = base + "identity/verify"
        browser = Browser([first, other, first, other, path, base])
        self.assertEqual(
            self.render(browser, base, on_pause=lambda _: self.control.retry.set()), (base, PAGE)
        )
        self.assertEqual(self.states, ["login", "login_loop"])
        self.assertEqual(set(browser.probes), {base})
        self.assertEqual(browser.reads, [base])
        self.assertFalse(browser.loads)

    def test_unknown_callback_never_interrupts_identity_confirmation(self):
        browser = Browser([LOGIN] + [HOME + "authorize"] * 12 + [HOME] * 7 + [DONE])
        self.assertEqual(
            self.render(browser, on_pause=lambda _: self.control.retry.set()), (DONE, PAGE)
        )
        self.assertEqual(self.states, ["login", "callback"])
        self.assertFalse(browser.loads)
        self.assertEqual(browser.reads, [DONE])

    def test_loop_can_be_cancelled_without_reading_a_form(self):
        browser = Browser([LOGIN])

        def skip(key):
            if key == "login_loop":
                self.control.skip.set()

        self.assertIsNone(self.render(browser, on_pause=skip))
        self.assertFalse(browser.reads or browser.loads or browser.probes)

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

    def test_ready_after_timeout_does_not_need_a_second_request(self):
        browser = Browser([URL])
        browser.kinds = iter(["loading"] * 7)
        self.assertEqual(
            self.render(browser, on_pause=lambda _: self.control.retry.set(), timeout=2),
            (URL, PAGE),
        )
        self.assertFalse(browser.loads)

    def test_timeout_retry_uses_original_url(self):
        browser = Browser([URL])
        browser.kinds = iter(["loading"] * 10)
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
        for response in (
            "<title>Sign in</title><input type=password>",
            "<punish-component>",
            "<h1>请确认继续用以下账号登录</h1>",
            "<h1>验证身份</h1><label>证件号码</label>",
        ):
            job = Job(Options(HOME), Path("."), manual=lambda *_, body=response: body)
            with self.assertRaises(Skip):
                job._document(Reply(HOME, 200, {}, b'<div id="root"></div><script></script>'))
