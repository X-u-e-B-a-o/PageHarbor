"""Desktop bridge. Only the bundled interface knows the per-launch capability."""

from __future__ import annotations

import hmac
import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pyperclip
import webview

from .crawl import Job, Options
from .extract import needs_verification
from .library import item_path, recent
from .network import MAX_PAGE, Reply, Skip, normalize

UI = Path(__file__).with_name("ui")
ACTIVE = ("running", "manual", "stopping")

# Called only when the user explicitly imports the currently visible page.
# Do not read browser credentials, local storage, forms, or cookie values.
READ_PAGE = """
(() => {
    const root = document.documentElement.cloneNode(true);
    root.querySelectorAll('script,style,iframe,input,textarea,select,button,object,embed,video,audio,template')
        .forEach(el => el.remove());
    const markup = root.outerHTML;
    return {address:location.href, markup:markup.length <= 5242880 ? markup : ''};
})()
"""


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
        self._resume = threading.Event()
        self._viewer = None
        self._pending = ""
        self._html = None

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
            job = Job(options, self._directory, self._stop, self._report, self._manual)
            result = job.run()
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
        except PermissionError:
            self._error("没有写入权限，请选择其他保存位置。")
        except OSError:
            self._error("无法写入结果，请检查磁盘空间和保存位置。")
        except Exception as e:
            self._error(f"未能生成归档（{type(e).__name__}），请更换网址或保存位置。")

    def _error(self, text):
        with self._lock:
            self._state.update(status="error", message=text)

    def _manual(self, url, reason):
        with self._lock:
            if self._stop.is_set():
                return None
            self._pending = url
            self._html = None
            self._resume.clear()
            self._state.update(status="manual", message=reason, domain=urlsplit(url).netloc)
        self._resume.wait()
        with self._lock:
            html = self._html
            self._pending = ""
            self._html = None
            self._state.update(
                status="running" if not self._stop.is_set() else "stopping", message="正在整理页面"
            )
        return html

    def _open_viewer(self):
        with self._lock:
            if self._state["status"] != "manual":
                return
            url = self._pending
            existing = self._viewer
        if existing is not None:
            existing.show()
            existing.restore()
            return
        viewer = webview.create_window(
            "PageHarbor  ·  " + urlsplit(url).netloc + "  ·  完成后回到主窗口",
            url=url,
            width=910,
            height=700,
            min_size=(480, 420),
            text_select=True,
            js_api=None,
        )

        def closed():
            with self._lock:
                if self._viewer is viewer:
                    self._viewer = None

        viewer.events.closed += closed
        with self._lock:
            active = self._state["status"] == "manual" and self._pending == url
            if active:
                self._viewer = viewer
        if not active:
            viewer.destroy()

    def _continue(self, skip=False):
        with self._lock:
            if self._state["status"] != "manual":
                return
            url, viewer = self._pending, self._viewer
        html = None
        if not skip:
            if not viewer:
                raise Skip("请先打开网页，等正文显示后再继续。")
            if normalize(viewer.get_current_url() or "") != url:
                raise Skip("请返回原来的公开网址，再点击读取。")
            current = viewer.evaluate_js(READ_PAGE)
            if not isinstance(current, dict) or normalize(current.get("address", "")) != url:
                raise Skip("网页尚未就绪，或已离开原地址。")
            html = current.get("markup")
            if not isinstance(html, str) or not html or len(html.encode()) > MAX_PAGE:
                raise Skip("网页为空或过大，请跳过此页。")
            if needs_verification(Reply(url, 200, {}, b""), html):
                raise Skip("仍在显示验证页面。请完成验证，等正文出现后再继续。")
        with self._lock:
            if self._pending != url or self._state["status"] != "manual":
                return
            self._html = html
            self._viewer = None
            self._state.update(status="running", message="正在继续归档")
            self._resume.set()
        if viewer:
            viewer.destroy()

    def _cancel(self):
        with self._lock:
            if self._state["status"] in ACTIVE:
                self._state.update(status="stopping", message="正在停止，保留已保存的内容…")
            self._stop.set()
            self._resume.set()
            viewer = self._viewer
            self._viewer = None
        if viewer:
            viewer.destroy()

    def _act(self, action, data):
        with self._lock:
            active = self._state["status"] in ACTIVE
            if action == "start" and not active:
                options = Options(
                    data.get("url", ""), data.get("pages"), data.get("mode"), data.get("scope")
                )
                self._stop = threading.Event()
                self._resume = threading.Event()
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
        if action in ("read", "folder") and not active and self._folder:
            path = self._folder / "index.html" if action == "read" else self._folder
            if path.is_symlink() or self._folder.is_symlink() or not path.exists():
                raise Skip("归档已移动，请在保存位置查看。")
            reveal(path)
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
