"""Native preview controls outside the untrusted document on macOS."""

from __future__ import annotations

import threading
from urllib.parse import urlsplit

import AppKit as A
from PyObjCTools import AppHelper


def title_for(state):
    if state["status"] == "rendering":
        return "自动加载中…"
    if state["status"] == "manual":
        return {"away": "返回目标页", "timeout": "重新载入", "verify": "等待验证"}.get(
            state.get("reason"), "等待网站确认"
        )
    if state["total"] == 1:
        return "保存当前页"
    return f"加入第 {state['pages'] + 1} 页"


def update(bar, state):
    if state.get("status") not in ("manual", "rendering", "preview"):
        return
    bar.add_button.setEnabled_(
        state["status"] == "preview"
        or (state["status"] == "manual" and state.get("reason") in ("away", "timeout"))
    )
    bar.add_button.setTitle_(title_for(state))
    if bar.multi:
        bar.finish_button.setEnabled_(state["pages"] > 0)
        bar.go_button.setEnabled_(True)
        bar.address.setEnabled_(True)
        bar.counter.setStringValue_(f"已加入 {state['pages']} / {state['total']} 页")


def run_action(bar, action, data):
    if not bar.add_button.isEnabled():
        return
    bar.add_button.setEnabled_(False)
    if bar.multi:
        bar.finish_button.setEnabled_(False)
        bar.go_button.setEnabled_(False)
        bar.address.setEnabled_(False)
    if action in ("save_preview", "resume"):
        bar.add_button.setTitle_("正在处理…" if action == "resume" else "正在保存…")

    def done(state):
        if not state:
            return
        update(bar, state)
        if message := state.get("error"):
            window = bar.view().window()
            if window and window.isVisible():
                alert = A.NSAlert.alloc().init()
                alert.setMessageText_("请检查当前页面")
                alert.setInformativeText_(message)
                alert.addButtonWithTitle_("好")
                alert.beginSheetModalForWindow_completionHandler_(window, None)

    def work():
        state = bar.respond(action, data)
        if state and state.get("status") in ("manual", "rendering", "preview"):
            AppHelper.callAfter(done, state)

    # WebKit uses the main queue to evaluate JS, so wait for it on another thread.
    threading.Thread(target=work, daemon=True).start()


class PageHarborSaveAccessory(A.NSTitlebarAccessoryViewController):
    def savePage_(self, sender):
        run_action(self, "save_preview" if self.preview else "resume", {})

    def openPage_(self, sender):
        run_action(self, "navigate", {"url": str(self.address.stringValue())})

    def finishBook_(self, sender):
        if self.finish_button.isEnabled():
            run_action(self, "stop", {})


def attach(viewer, url, state, respond):
    """Only human actions on native controls can invoke the local callbacks."""

    def install():
        window = viewer.native
        if not window:
            return
        bar = PageHarborSaveAccessory.alloc().init()
        bar.respond = respond
        bar.preview = state["status"] == "preview"
        bar.multi = bar.preview and state.get("total", 1) > 1
        bar.setLayoutAttribute_(
            A.NSLayoutAttributeBottom if bar.multi else A.NSLayoutAttributeRight
        )
        width = window.frame().size.width if bar.multi else 133
        height = 44 if bar.multi else 28
        view = A.NSView.alloc().initWithFrame_(A.NSMakeRect(0, 0, width, height))

        def button(label, selector, x, w):
            b = A.NSButton.buttonWithTitle_target_action_(label, bar, selector)
            b.setBezelStyle_(A.NSBezelStyleRounded)
            b.setControlSize_(A.NSControlSizeRegular if bar.multi else A.NSControlSizeSmall)
            b.setFrame_(A.NSMakeRect(x, 7 if bar.multi else 1, w, 30 if bar.multi else 26))
            b.setAutoresizingMask_(A.NSViewMinXMargin)
            view.addSubview_(b)
            return b

        bar.add_button = button(title_for(state), "savePage:", width - 132, 123)
        if bar.preview:
            bar.add_button.setKeyEquivalent_("s")
        bar.add_button.setToolTip_(
            "保存当前可见页面  ⌘S"
            if bar.preview
            else "验证过程中不会重新载入，目标内容出现后自动继续"
        )
        if bar.multi:
            view.setAutoresizingMask_(A.NSViewWidthSizable)
            counter = A.NSTextField.labelWithString_("")
            counter.setFrame_(A.NSMakeRect(16, 12, 128, 20))
            counter.setFont_(A.NSFont.systemFontOfSize_(13))
            view.addSubview_(counter)
            bar.counter = counter
            address = A.NSTextField.alloc().initWithFrame_(A.NSMakeRect(146, 10, width - 433, 25))
            address.setBezeled_(True)
            address.setBezelStyle_(A.NSTextFieldRoundedBezel)
            address.setUsesSingleLineMode_(True)
            address.setPlaceholderString_("输入另一页网址")
            address.setStringValue_(url)
            address.setTarget_(bar)
            address.setAction_("openPage:")
            address.setAutoresizingMask_(A.NSViewWidthSizable)
            address.setAccessibilityLabel_("预览网址")
            view.addSubview_(address)
            bar.address = address
            bar.go_button = button("前往", "openPage:", width - 283, 70)
            bar.finish_button = button("完成", "finishBook:", width - 210, 76)
            bar.finish_button.setToolTip_("提前结束并保留已添加的页面")

        bar.setView_(view)
        window.addTitlebarAccessoryViewController_(bar)
        window.setTitle_("PageHarbor  ·  " + urlsplit(url).netloc)
        update(bar, state)

        # Keep the URL visible after following an ordinary link in the web view.
        def show_address(address):
            if bar.view().window() is not None:
                window.setTitle_("PageHarbor  ·  " + urlsplit(address).netloc)
                if bar.multi and not bar.address.currentEditor():
                    bar.address.setStringValue_(address)

        def loaded():
            address = viewer.get_current_url()
            if address and address.startswith(("http://", "https://")):
                AppHelper.callAfter(show_address, address)

        viewer.events.loaded += loaded
        viewer._preview_progress = lambda progress: AppHelper.callAfter(update, bar, progress)

    AppHelper.callAfter(install)
