"""Desktop bridge. Only the bundled interface knows the per-launch capability."""

from __future__ import annotations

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

from .clip import PreviewBook
from .crawl import Job, Options
from .library import item_path, recent
from .network import Skip, check_link, is_auth_url, normalize, resolve, same_site
from .render import OFFER, RenderControl, wait_for_page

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
                "viewer": self._viewer is not None,
            }

    def _report(self, progress):
        with self._lock:
            if self._state["status"] == "running":
                self._state.update(progress)

    def _work(self, options):
        try:
            job = Job(options, self._directory, self._stop, self._report, self._render)
            try:
                result = job.run()
            finally:
                with self._lock:
                    viewer, self._viewer = self._viewer, None
                    self._directives.clear()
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

    def _render(self, url, reason):
        with self._lock:
            if self._stop.is_set():
                return None
            self._pending = url
            self._control = RenderControl()
            self._state.update(
                status="rendering",
                reason="",
                message="正在打开内置浏览器…",
                domain=urlsplit(url).netloc,
            )
            viewer = self._viewer
        try:
            if viewer is not None:
                # Do not create a second private window when moving to the next page.
                viewer.load_url(url)
                viewer.show()
                self._render_status("", "正在载入下一页…")
            else:
                self._open_viewer()
                with self._lock:
                    viewer = self._viewer
            if viewer is None:
                return None
            data = wait_for_page(
                viewer,
                url,
                self._stop,
                lambda message: self._render_status("", message),
                control=self._control,
                pause=self._render_status,
            )
            if not data:
                return None
            address, html = data
            with self._lock:
                code, rules = self._directives.get(address, (200, set()))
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
                    reason="",
                )
                hide = viewer and self._viewer is viewer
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
            viewer.load_url(expected)
            raise Skip("已在同一窗口返回目标页，等内容显示后即可保存。")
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
            script.replace("__IMAGE_MODE__", mode).replace("__PROJECT_OFFER__", OFFER)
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

    def _open_viewer(self):
        with self._lock:
            state = self._state["status"]
            if state not in ("rendering", "manual", "preview"):
                return
            url = self._pending
            existing = self._viewer
        if existing is not None:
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
            text_select=True,
            js_api=None,
        )

        def closed():
            with self._lock:
                if self._viewer is viewer:
                    self._viewer = None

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
            else:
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

    def _act(self, action, data):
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
                self._stop = threading.Event()
                self._control = RenderControl()
                self._state = {
                    "status": "running",
                    "pages": 0,
                    "images": 0,
                    "total": options.pages,
                    "message": "正在准备归档…",
                    "attempts": 0,
                    "skipped": 0,
                }
                self._folder = None
                threading.Thread(target=self._work, args=(options,), daemon=True).start()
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


def main():
    desktop = Desktop()
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["ALLOW_DOWNLOADS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    desktop._window = webview.create_window(
        "PageHarbor",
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
