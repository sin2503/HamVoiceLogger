"""Google Maps inside the map tab on macOS.

Tk does not draw web pages, so the map is a borderless child window placed
over the map frame. The API key never goes into the QSO database.
"""

from __future__ import annotations

import sys
import tkinter as tk
from typing import Any


class EmbeddedMap:
    """Shows HTML over a Tk frame. Unavailable outside macOS WebKit."""

    def __init__(self, host: tk.Misc, owner: tk.Misc) -> None:
        self.host = host
        self.owner = owner
        self._html = ""
        self._loaded = False
        self._pending_script = ""
        self._after_id: str | None = None
        self._child: Any = None
        self._web: Any = None
        self._parent: Any = None
        self.available = False
        self.reason = "このOSでは、画面内のGoogleマップは使えません。"
        if sys.platform != "darwin":
            return
        try:
            from AppKit import NSApplication  # noqa: F401
            from WebKit import WKWebView  # noqa: F401
        except Exception:
            self.reason = (
                "画面内のGoogleマップには pyobjc-framework-WebKit が必要です。"
            )
            return
        self.available = True
        self.reason = ""
        host.bind("<Map>", self._schedule, add="+")
        host.bind("<Unmap>", self._hide, add="+")
        host.bind("<Configure>", self._schedule, add="+")
        host.bind("<Destroy>", self._close, add="+")
        owner.bind("<Configure>", self._schedule, add="+")

    def run_script(self, script: str) -> None:
        """Run JavaScript in the current page, or after the next load."""
        self._pending_script = script
        if self._web is not None and self._loaded:
            self._eval_pending()

    def _eval_pending(self) -> None:
        script = self._pending_script
        if not script or self._web is None:
            return
        self._pending_script = ""

        def _ignore(_result: object, _error: object) -> None:
            return None

        self._web.evaluateJavaScript_completionHandler_(script, _ignore)

    def load_html(self, html: str) -> None:
        if html == self._html and (not html or self._loaded):
            self._schedule()
            return
        self._html = html
        self._loaded = False
        if not html:
            self._hide()
            return
        self._schedule()

    def _schedule(self, _event: object = None) -> None:
        if not self.available or self._after_id is not None:
            return
        self._after_id = self.host.after(40, self._place)

    def _place(self) -> None:
        self._after_id = None
        if not self._html or not self._host_ready():
            self._hide()
            return
        self._ensure()
        if self._child is None:
            return
        frame = self._screen_frame()
        if frame is None:
            self._hide()
            return
        current = self._child.frame()
        moved = (
            abs(float(current.origin.x) - float(frame.origin.x)) > 1
            or abs(float(current.origin.y) - float(frame.origin.y)) > 1
            or abs(float(current.size.width) - float(frame.size.width)) > 1
            or abs(float(current.size.height) - float(frame.size.height)) > 1
        )
        if moved:
            self._child.setFrame_display_(frame, True)
        if self._web is not None and not self._loaded and self._html:
            from Foundation import NSURL

            self._web.loadHTMLString_baseURL_(
                self._html,
                NSURL.URLWithString_("https://localhost/"),
            )
            self._loaded = True
            self._eval_pending()
        if not self._child.isVisible():
            self._child.orderFront_(None)

    def _host_ready(self) -> bool:
        try:
            return bool(
                self.host.winfo_viewable()
                and self.host.winfo_width() > 40
                and self.host.winfo_height() > 40
            )
        except tk.TclError:
            return False

    def _ensure(self) -> None:
        if self._child is not None or not self.available:
            return
        parent = self._find_owner_window()
        if parent is None:
            return
        from AppKit import (
            NSBackingStoreBuffered,
            NSMakeRect,
            NSWindow,
            NSWindowAbove,
        )
        from WebKit import WKWebView, WKWebViewConfiguration

        frame = self._screen_frame() or NSMakeRect(0, 0, 320, 240)
        child = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame,
            0,
            NSBackingStoreBuffered,
            False,
        )
        child.setReleasedWhenClosed_(False)
        web = WKWebView.alloc().initWithFrame_configuration_(
            child.contentView().bounds(),
            WKWebViewConfiguration.alloc().init(),
        )
        child.setContentView_(web)
        parent.addChildWindow_ordered_(child, NSWindowAbove)
        self._parent = parent
        self._child = child
        self._web = web

    def _screen_frame(self) -> Any | None:
        parent = self._parent or self._find_owner_window()
        if parent is None or not self._host_ready():
            return None
        from AppKit import NSMakeRect

        content = parent.contentView()
        rel_x = self.host.winfo_rootx() - self.owner.winfo_rootx()
        rel_y = self.host.winfo_rooty() - self.owner.winfo_rooty()
        width = self.host.winfo_width()
        height = self.host.winfo_height()
        local = NSMakeRect(
            rel_x,
            self.owner.winfo_height() - rel_y - height,
            width,
            height,
        )
        return parent.convertRectToScreen_(content.convertRect_toView_(local, None))

    def _find_owner_window(self) -> Any | None:
        from AppKit import NSApplication

        title = self.owner.title()
        for window in NSApplication.sharedApplication().windows():
            if window.parentWindow() is not None:
                continue
            if str(window.title()) == title:
                return window
        return None

    def _hide(self, _event: object = None) -> None:
        if self._after_id is not None:
            try:
                self.host.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._child is not None:
            self._child.orderOut_(None)

    def _close(self, _event: object = None) -> None:
        self._hide()
        if self._child is not None and self._parent is not None:
            self._parent.removeChildWindow_(self._child)
            self._child.close()
        self._child = None
        self._web = None
        self._parent = None
