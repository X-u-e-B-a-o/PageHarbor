"""Opt-in Chrome tests. The context never contacts an actual login site."""

import os
import unittest
from threading import Event
from time import monotonic

from pageharbor.chrome import ChromeView
from pageharbor.render import RenderControl, wait_for_page

TARGET = "https://catalog.example.test/"
SSO = "https://login.store.test/"
OTHER = "https://login.service.test/"


def redirect(dest, ms=650):
    return f"<script>setTimeout(() => location.replace('{dest}'), {ms})</script>"


@unittest.skipUnless(os.getenv("PAGEHARBOR_TEST_CHROME") == "1", "Opt-in isolated Chrome test")
class IsolatedChrome(unittest.TestCase):
    def setUp(self):
        self.viewer = ChromeView()
        self.addCleanup(self.viewer.destroy)
        self.requests = []
        self.content = {}
        self.stages = []
        self.control = RenderControl()

        def serve(route):
            url = route.request.url
            if url not in self.content:
                route.abort()
                return
            self.requests.append(url)
            route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                headers={"X-Robots-Tag": "nofollow"},
                body="<html><body>" + self.content[url] + "</body></html>",
            )

        self.viewer._context.route("**/*", serve)

    def collect(self, target=TARGET):
        self.viewer.load_url(target)
        start = monotonic()

        def pause(key, message):
            self.stages.append(key)
            self.control.retry.set()  # stale click from a previous screen

        class Stop(Event):
            def wait(self, timeout=None):
                if monotonic() - start > 15:
                    raise AssertionError("timed out waiting for a local fixture")
                return super().wait(timeout)

        return wait_for_page(
            self.viewer, target, Stop(), lambda _: None, control=self.control, pause=pause
        )

    def test_new_tab_login_then_return_and_next_page(self):
        returned = TARGET + "?spm=return"
        second = TARGET + "second"
        self.content = {
            TARGET: "<h1>Loading</h1><script>window.open('" + SSO + "')</script>",
            SSO: "<h1>Confirm</h1>" + redirect(OTHER),
            OTHER: "<h1>Verify</h1>" + redirect(SSO + "done"),
            SSO + "done": "<h1>Redirect</h1>" + redirect(returned),
            returned: "<main>Catalog items</main><input value='never-save'>",
            second: "<main>Second listing</main>",
        }
        url, markup = self.collect()
        self.assertEqual(url, returned)
        self.assertIn("Catalog items", markup)
        self.assertNotIn("never-save", markup)
        self.assertIn("login", self.stages)
        self.assertEqual(self.viewer.policy(), (200, {"nofollow"}))
        self.assertEqual(self.requests.count(TARGET), 1)
        self.assertIn("Second listing", self.collect(second)[1])

    def test_identity_overlay_disappears_without_reload(self):
        self.content = {
            TARGET: "<h1>验证身份</h1><label>证件号码</label><input value='never-save'>"
            "<script>setTimeout(()=>document.body.innerHTML='<main>Products</main>',1250)</script>"
        }
        _, markup = self.collect()
        self.assertEqual(self.stages, ["login"])
        self.assertIn("Products", markup)
        self.assertNotIn("never-save", markup)
        self.assertEqual(self.requests, [TARGET])
