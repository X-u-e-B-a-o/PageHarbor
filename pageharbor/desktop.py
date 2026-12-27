"""Desktop bridge. Only the bundled interface knows the per-launch capability."""

from __future__ import annotations

import argparse
import hmac
import os
import re
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pyperclip
import webview

from . import __version__
from .catalog import is_1688
from .chrome import ChromeUnavailable, ChromeView
from .clip import PreviewBook
from .crawl import Job, Options
from .library import item_path, recent
from .network import Skip, check_link, is_auth_url, normalize, resolve, same_site
from .render import OFFER, PROBE, OpenInteractive, RenderControl, wait_for_page
from .saved import SavedPage, read_saved

UI = Path(__file__).with_name("ui")
ACTIVE = ("running", "rendering", "manual", "stopping", "preview")


def interface(key: str) -> str:
    def read(file: str):
        return (UI / file).read_text(encoding="utf-8")

    return (
        read("index.html")
        .replace("/*APP_STYLE*/", read("app.css"))
        .replace("<!--BRAND-->", read("mark.svg"))
        .replace("/*APP_CODE*/", read("app.js").replace("__CAPABILITY__", key))
    )


def reveal(path: Path):
    if sys.platform == "win32":
        os.startfile(str(path))
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def user_folder():
    downloads = Path.home() / "Downloads"
    return (downloads if downloads.is_dir() else Path.home()) / "PageHarbor"


class Desktop:
    def __init__(self):
        self._key = secrets.token_hex(24)
        self._window = None
        self._directory = user_folder()
        self._history: set[str] = set()
        self._folder: Path | None = None
        self._lock = threading.RLock()
        self._state = {"status": "idle"}
        self._stop = threading.Event()
        self._control = RenderControl()
        self._viewer = None
        self._builtin_visible = False
        self._chrome: ChromeView | None = None
        self._chrome_fallback = False
        self._pending = ""
        self._clip: PreviewBook | None = None
        self._directives: dict[str, tuple[int, set[str]]] = {}

    def _snapshot(self):
        with self._lock:
            return {
                **self._state,
                "directory": str(self._directory),
                "hasOutput": self._folder is not None,
                "location": str(self._folder) if self._folder else "",
                "viewer": self._viewer is not None or self._chrome is not None,
                "browser": "chrome" if self._chrome is not None else "builtin",
                "fallback": self._chrome_fallback,
                "background": self._chrome.headless if self._chrome else not self._builtin_visible,
                "opening": self._control.open_window.is_set(),
            }

    def _report(self, progress):
        with self._lock:
            if self._state["status"] == "running":
                self._state.update(progress)

    def _work(self, options, saved=None):
        try:
            job = Job(
                options,
                self._directory,
                self._stop,
                self._report,
                self._render,
                advance=self._advance,
            )
            try:
                result = job.run(saved)
            finally:
                with self._lock:
                    viewer, self._viewer = self._viewer, None
                    chrome, self._chrome = self._chrome, None
                    self._directives.clear()
                if chrome:
                    chrome.destroy()
                if viewer:
                    viewer.destroy()
            self._finish(result)
        except PermissionError:
            self._error("没有写入权限，请选择其他保存位置。")
        except OSError:
            self._error("无法写入结果，请检查磁盘空间和保存位置。")
        except Exception as e:
            self._error(f"未能生成归档（{type(e).__name__}），请更换网址或保存位置。")

    def _finish(self, result):
        with self._lock:
            self._folder = result.folder
            self._state.update(
                status=result.status,
                message=result.message,
                pages=result.pages,
                images=result.images,
                extraBatches=result.extra_batches,
                catalogPages=result.catalog_pages,
                skipped=len(result.notes),
                notes=[
                    {"site": urlsplit(n["source"]).netloc or "内嵌图片", "reason": n["reason"]}
                    for n in result.notes[:30]
                ],
            )

    def _error(self, text):
        with self._lock:
            self._state.update(status="error", message=text)

    def _render_status(self, kind, message):
        with self._lock:
            if self._stop.is_set() or self._state["status"] not in ("manual", "rendering"):
                return
            self._state.update(
                status="manual" if kind else "rendering", reason=kind, message=message
            )
            if update := getattr(self._viewer, "_preview_progress", None):
                update(self._snapshot())

    def _advance(self, url, cursor):
        return self._render(url, "滚动加载", feed=cursor)

    def _wait(self, viewer, url, feed):
        return wait_for_page(
            viewer,
            url,
            self._stop,
            lambda message: self._render_status("", message),
            control=self._control,
            pause=self._render_status,
            feed=feed,
        )

    def _render(self, url, reason, *, feed=None):
        with self._lock:
            if self._stop.is_set():
                return None
            self._pending = url
            self._control = RenderControl()
            external = is_1688(url) and not self._chrome_fallback
            self._state.update(
                status="rendering",
                reason="",
                message=f"正在加载第 {feed.batch + 1} 批…" if feed else "正在后台加载网页…",
                scrolling=feed is not None,
                nextBatch=(feed.batch + 1) if feed else None,
                domain=urlsplit(url).netloc,
            )
            viewer = self._viewer
            chrome = self._chrome
        try:
            if feed and (not (chrome or viewer) or (chrome or viewer).events.closed.is_set()):
                feed.interrupted = True
                feed.reason = "浏览窗口已关闭"
                return None
            if external and not feed and (not chrome or chrome.events.closed.is_set()):
                if chrome:
                    chrome.destroy()
                try:
                    chrome = ChromeView(headless=True)
                except ChromeUnavailable:
                    chrome = None
                    self._chrome_fallback = True
                    self._render_status("", "正在使用内置浏览器后台加载…")
                with self._lock:
                    self._chrome = chrome
            if self._stop.is_set() or self._control.skip.is_set():
                if feed:
                    feed.interrupted = True
                    feed.reason = "已停止滚动"
                return None
            viewer = chrome or viewer
            if not feed:
                if viewer:
                    # Keep the task's own browser and never raise it between pages.
                    viewer.load_url(url)
                else:
                    self._open_viewer(background=True)
                    with self._lock:
                        viewer = self._viewer
            if viewer is None:
                return None
            try:
                data = self._wait(viewer, url, feed)
            except OpenInteractive:
                # Headless Chrome cannot reveal a window. A deliberate button press
                # starts a fresh interactive session from the original public URL.
                # Never copy login tokens or replay a challenge or callback URL.
                with self._lock:
                    if (
                        not chrome
                        or not chrome.headless
                        or self._state["status"] != "manual"
                        or not self._control.open_window.is_set()
                    ):
                        return None
                    self._control.open_window.clear()
                    self._chrome = None
                    self._state.update(status="rendering", reason="", message="正在打开独立浏览器…")
                chrome.destroy()
                if self._stop.is_set() or self._control.skip.is_set():
                    return None
                try:
                    viewer = chrome = ChromeView(headless=False)
                except ChromeUnavailable as exc:
                    raise Skip("未能打开独立浏览器。可以在首页导入已保存的目标网页。") from exc
                with self._lock:
                    self._chrome = chrome
                if self._stop.is_set() or self._control.skip.is_set():
                    return None
                viewer.load_url(url)
                data = self._wait(viewer, url, feed)
            if not data:
                return None
            address, html = data
            with self._lock:
                code, rules = self._directives.get(address, (200, set()))
            if chrome:
                code, rules = chrome.policy()
            if isinstance(html, SavedPage):
                if rules.intersection({"none", "noarchive"}):
                    raise Skip("页面声明不允许归档，未保存。")
                if "noimageindex" in rules:
                    for picture in html.document.pictures:
                        picture.node.decompose()
                    html.document.pictures.clear()
                    html.document.images_allowed = False
                return html
            if code >= 400:
                raise Skip(f"浏览器返回 HTTP {code}，未保存错误页。")
            if rules.intersection({"none", "noarchive"}):
                raise Skip("页面声明不允许归档，未保存。")
            for directive in rules.intersection({"noimageindex", "nofollow"}):
                html = f'<meta name="robots" content="{directive}">' + html
            return html
        except Skip:
            raise
        except Exception as exc:
            raise Skip("浏览器加载未完成，请重新打开目标页。") from exc
        finally:
            with self._lock:
                self._pending = ""
                self._state.update(
                    status="stopping" if self._stop.is_set() else "running",
                    message="正在整理网页",
                    scrolling=False,
                    nextBatch=None,
                    reason="",
                )
                hide = viewer and self._viewer is viewer and self._builtin_visible
                self._builtin_visible = False
            if hide:
                viewer.hide()

    @staticmethod
    def _public_page(url):
        check_link(url)
        target = urlsplit(url)
        resolve(target.hostname, 443 if target.scheme == "https" else 80)

    def _preview(self, data):
        options = Options(data.get("url", ""), data.get("pages", 1), data.get("mode"), "next")
        self._public_page(options.url)
        domain = urlsplit(options.url).netloc
        with self._lock:
            if self._state["status"] in ACTIVE:
                return
            self._state = {
                "status": "preview",
                "domain": domain,
                "mode": options.mode,
                "total": options.pages,
                "pages": 0,
                "images": 0,
                "message": f"请确认 {domain} 的内容，再点“保存当前页”。"
                if options.pages == 1
                else f"预览 {domain}，确认后点“加入第 1 页”。",
            }
            self._clip = PreviewBook(options, self._directory)
            self._pending = options.url
            self._directives.clear()
            self._folder = None
        self._open_viewer()

    def _navigate(self, data):
        with self._lock:
            book = self._clip
            if not book or self._state["status"] != "preview":
                return
        url = Options(data.get("url", "")).url
        self._public_page(url)
        with self._lock:
            if self._clip is not book:
                return
            self._pending = url
            self._state.update(domain=urlsplit(url).netloc)
            viewer = self._viewer
        if viewer:
            viewer.load_url(url)
            viewer.restore()
            viewer.show()
        else:
            self._open_viewer()

    def _save_preview(self):
        with self._lock:
            book, viewer, expected = self._clip, self._viewer, self._pending
            if self._state["status"] != "preview" or not book:
                return
        if not viewer:
            raise Skip("请先打开预览窗口，等页面显示后再保存。")
        current = viewer.get_current_url()
        if not current:
            raise Skip("网页正在加载，请稍后再试。")
        address = normalize(current)
        check_link(address)
        if is_auth_url(address):
            raise Skip("当前仍是登录或核验页，请等待网站返回目标内容。")
        if not same_site(address, expected):
            raise Skip("域名已变化。如需保存，请核对新网址并在地址栏点“前往”。")
        with self._lock:
            status, directives = self._directives.get(address, (200, set()))
        if status >= 400:
            raise Skip(f"网站返回 HTTP {status}，没有保存错误页面。")
        if directives.intersection({"none", "noarchive"}):
            raise Skip("页面声明不允许归档，未保存。")
        mode = "text" if "noimageindex" in directives else book.options.mode
        script = (UI / "clip.js").read_text(encoding="utf-8")
        snapshot = viewer.evaluate_js(
            script.replace("__IMAGE_MODE__", mode)
            .replace("__PROJECT_OFFER__", OFFER)
            .replace("__PROBE__", PROBE.strip())
        )
        with self._lock:
            if self._viewer is not viewer or book is not self._clip or self._pending != expected:
                raise Skip("预览已变化，请重新确认。")
            try:
                result = book.add(address, snapshot, expected)
            except OSError as exc:
                raise Skip("无法写入文档，请检查保存位置和可用空间。") from exc
            if result.pages < book.options.pages:
                self._state.update(
                    pages=result.pages,
                    images=result.images,
                    message=f"第 {result.pages} 页已写入。点击网页链接或输入另一个网址，继续添加。",
                )
                self._pending = address
                self._state["domain"] = urlsplit(address).netloc
                if progress := getattr(viewer, "_preview_progress", None):
                    progress(self._snapshot())
                return
            self._finish(result)
            self._viewer = self._clip = None
            self._pending = ""
            self._directives.clear()
        viewer.destroy()

    def _open_viewer(self, *, background=False):
        with self._lock:
            state = self._state["status"]
            if background and state != "rendering":
                return
            if not background and state not in ("manual", "preview"):
                return
            url = self._pending
            if self._chrome is not None:
                if not background and self._chrome.headless:
                    self._control.open_window.set()
                elif not background:
                    self._chrome.show()
                return
            if is_1688(url) and not self._chrome_fallback and state != "preview":
                return
            existing = self._viewer
            self._builtin_visible = not background
        if existing is not None:
            if not background:
                existing.show()
                existing.restore()
            return
        preview = state == "preview"
        action = "预览" if preview else "载入完成后自动继续"
        viewer = webview.create_window(
            f"PageHarbor  ·  {urlsplit(url).netloc}  ·  {action}",
            url=url,
            width=980 if preview else 1080,
            height=610 if preview else 700,
            min_size=(620, 390),
            hidden=background,
            text_select=True,
            js_api=None,
        )

        def closed():
            with self._lock:
                if self._viewer is viewer:
                    self._viewer = None
                    self._builtin_visible = False

        def response_received(response):
            try:
                address = normalize(str(response.url))
            except Skip:
                return
            # Keep navigation policy only for the requested site. No login state is read.
            if not same_site(address, url) or is_auth_url(address):
                return
            rule = next(
                (str(v) for k, v in response.headers.items() if str(k).lower() == "x-robots-tag"),
                "",
            )
            with self._lock:
                if self._viewer is viewer:
                    self._directives[address] = (
                        response.status_code,
                        set(re.findall("[a-z]+", rule.lower())),
                    )

        viewer.events.closed += closed
        viewer.events.response_received += response_received
        with self._lock:
            active = self._state["status"] == state and self._pending == url
            if active:
                self._viewer = viewer
        if not active:
            viewer.destroy()
        elif sys.platform == "darwin":
            from .mac_preview import attach

            def respond(action, data):
                with self._lock:
                    if self._viewer is not viewer:
                        return {}
                return self.dispatch(self._key, action, data)

            attach(viewer, url, self._snapshot(), respond)

    def _continue(self, skip=False):
        with self._lock:
            if self._state["status"] not in ("manual", "rendering"):
                return
            if skip:
                self._control.skip.set()
            elif self._state.get("reason") in ("away", "timeout"):
                self._control.retry.set()

    def _cancel(self):
        with self._lock:
            if self._state["status"] == "preview":
                if self._clip and self._clip.result:
                    self._finish(self._clip.result)
                else:
                    self._state = {"status": "idle"}
                self._directives.clear()
                self._clip = None
                self._pending = ""
            elif self._state["status"] in ACTIVE:
                self._state.update(status="stopping", message="正在停止，保留已保存的内容…")
            self._stop.set()
            self._control.skip.set()
            viewer = self._viewer
            self._viewer = None
        if viewer:
            viewer.destroy()

    def _import_file(self, data):
        with self._lock:
            status = self._state["status"]
            if status not in ("idle", "manual"):
                return
            if self._state.get("scrolling"):
                raise Skip("请在首页导入已保存的网页，避免重复保存这一批内容。")
            during = status == "manual"
            expected = self._pending if during else ""
            mode = self._state["mode"] if during else data.get("mode", "auto")
            if mode not in ("auto", "text", "images"):
                raise Skip("请选择有效的保存方式。")
            control = self._control
            if control.selecting.is_set():
                return
            control.selecting.set()
        try:
            choice = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                allow_multiple=not during,
                file_types=("网页文件 (*.html;*.htm;*.webarchive;*.mhtml;*.mht)",),
            )
            if not choice:
                return
            if len(choice) > (1 if during else 100):
                raise Skip("等待中可导入当前页，首页最多可同时导入 100 个文件。")
            saved = read_saved(Path(choice[0]), mode, expected)
            saved.additional = tuple(Path(name) for name in choice[1:])
            with self._lock:
                if self._control is not control or self._state["status"] != status:
                    raise Skip("当前任务已变化，未导入文件。")
                if during:
                    if not expected or self._pending != expected:
                        raise Skip("目标页已变化，未导入文件。")
                    control.imported.put((expected, saved))
                else:
                    self._start(Options(saved.document.url, len(choice), mode, "next"), saved)
        finally:
            control.selecting.clear()

    def _start(self, options, saved=None):
        self._stop = threading.Event()
        self._chrome_fallback = False
        self._builtin_visible = False
        self._control = RenderControl()
        self._state = {
            "status": "running",
            "pages": 0,
            "images": 0,
            "total": options.pages,
            "mode": options.mode,
            "scope": options.scope,
            "attempts": 0,
            "skipped": 0,
            "message": "正在整理网页文件…" if saved else "正在准备归档…",
        }
        self._folder = None
        threading.Thread(target=self._work, args=(options, saved), daemon=True).start()

    def _act(self, action, data):
        if action == "import_file":
            self._import_file(data)
            return
        with self._lock:
            active = self._state["status"] in ACTIVE
            if action == "start" and not active:
                options = Options(
                    data.get("url", ""),
                    data.get("pages"),
                    data.get("mode"),
                    data.get("scope"),
                    data.get("respectRobots", False),
                )
                self._start(options)
                return
            if action == "reset" and not active:
                self._state = {"status": "idle"}
                self._folder = None
                return
        if action == "choose" and not active:
            initial = self._directory if self._directory.is_dir() else self._directory.parent
            choice = self._window.create_file_dialog(
                webview.FileDialog.FOLDER, directory=str(initial)
            )
            if choice:
                with self._lock:
                    if self._state["status"] not in ACTIVE:
                        self._directory = Path(choice[0]).resolve()
                        self._history.clear()
        if action in ("historyRead", "historyFolder"):
            name = data.get("id")
            with self._lock:
                if not isinstance(name, str) or name not in self._history:
                    raise Skip("请刷新最近归档后重试。")
                target = item_path(self._directory, name, action == "historyRead")
            reveal(target)
        if action in ("read", "folder", "imageIndex") and not active and self._folder:
            name = {"read": "index.html", "imageIndex": "images.html"}.get(action)
            path = self._folder / name if name else self._folder
            if path.is_symlink() or self._folder.is_symlink() or not path.exists():
                raise Skip("归档已移动，请在保存位置查看。")
            reveal(path)
        if action == "preview" and not active:
            self._preview(data)
        if action == "navigate":
            self._navigate(data)
        if action == "save_preview":
            self._save_preview()
        if action == "open_viewer":
            self._open_viewer()
        if action in ("resume", "skip"):
            self._continue(action == "skip")
        if action == "stop" and active:
            self._cancel()

    def dispatch(self, token, action, data):
        if not isinstance(token, str) or not hmac.compare_digest(token, self._key):
            return {"error": "无效的本地请求。"}
        try:
            if action == "paste":
                # The app never monitors the clipboard. Only return a URL on a button press.
                try:
                    raw = pyperclip.paste().strip()
                    if not raw or any(ch.isspace() for ch in raw):
                        raise Skip("invalid")
                    normalize(raw)
                except Exception as e:
                    raise Skip("剪贴板里没有可用的网址，请直接粘贴到网址栏。") from e
                return {**self._snapshot(), "url": raw}
            if action == "history":
                with self._lock:
                    directory = self._directory
                items = recent(directory)
                with self._lock:
                    if self._directory != directory:
                        raise Skip("保存位置已更改，请重新打开最近归档。")
                    self._history = {item["id"] for item in items}
                return {**self._snapshot(), "items": items}
            if action != "state":
                self._act(action, data)
            return self._snapshot()
        except Skip as e:
            return {**self._snapshot(), "error": str(e)}
        except Exception:
            return {**self._snapshot(), "error": "操作未完成，请确认窗口和文件仍然可用。"}


def preset(argv):
    """Optionally fill the form. Launch arguments never trigger requests."""
    parser = argparse.ArgumentParser(prog="PageHarbor", allow_abbrev=False)
    parser.add_argument("--url", help="预填起始网址")
    parser.add_argument("--pages", type=int, default=1, help="预填页数或批数")
    parser.add_argument("--scope", default="site", choices=("site", "next", "feed", "catalog"))
    args, _ = parser.parse_known_args(argv)
    if not args.url:
        return {}
    try:
        options = Options(args.url, args.pages, scope=args.scope)
    except Skip as exc:
        return {"error": str(exc)}
    return {"prefill": {"url": options.url, "pages": options.pages, "scope": options.scope}}


def main():
    desktop = Desktop()
    desktop._state.update(preset(sys.argv[1:]))
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["ALLOW_DOWNLOADS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    desktop._window = webview.create_window(
        f"PageHarbor {__version__}",
        html=interface(desktop._key),
        js_api=desktop,
        width=768,
        height=574,
        min_size=(620, 492),
        background_color="#FFFFFF",
        text_select=True,
    )
    desktop._window.events.closed += desktop._cancel
    webview.start(private_mode=True, debug=False)
