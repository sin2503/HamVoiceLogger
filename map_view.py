"""Google Maps inside the map tab on macOS.

Tk does not draw web pages, so the map is a borderless child window placed
over the map frame. The API key never goes into the QSO database.
"""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any


def _map_window_class() -> type:
    """Borderless panel. It must not become key: Tk would treat the map's
    mouse coordinates as the main window and gray the list on the left.
    """
    cached = getattr(_map_window_class, "cls", None)
    if cached is not None:
        return cached
    from AppKit import NSPanel, NSWindow

    class MapWindow(NSPanel):
        def canBecomeKeyWindow(self) -> bool:  # noqa: N802
            return False

        def canBecomeMainWindow(self) -> bool:  # noqa: N802
            return False

        def _hide_ok(self) -> bool:
            allow = getattr(self, "_allow_hide", None)
            return bool(callable(allow) and allow())

        def orderOut_(self, sender: object) -> None:  # noqa: N802
            if not self._hide_ok():
                return
            NSWindow.orderOut_(self, sender)

        def orderBack_(self, sender: object) -> None:  # noqa: N802
            # A click can restack this panel behind the Tk window.
            return

        def setIsVisible_(self, flag: bool) -> None:  # noqa: N802
            if not flag and not self._hide_ok():
                return
            NSWindow.setIsVisible_(self, flag)

        def orderWindow_relativeTo_(self, place: int, other: int) -> None:  # noqa: N802
            # 0 is NSWindowOut and -1 is NSWindowBelow.
            if int(place) <= 0 and not self._hide_ok():
                return
            NSWindow.orderWindow_relativeTo_(self, place, other)

    _map_window_class.cls = MapWindow  # type: ignore[attr-defined]
    return MapWindow


def _install_map_mouse_guard() -> None:
    """Keep mouse events on the map window out of Tk's coordinate conversion."""
    from AppKit import NSApplication, NSEventTypeLeftMouseDragged, NSEventTypeMouseMoved

    app_class = NSApplication.sharedApplication().__class__
    if getattr(app_class, "_hvl_map_mouse_guard", False):
        return
    ignored = {int(NSEventTypeMouseMoved), int(NSEventTypeLeftMouseDragged)}
    original = app_class.instanceMethodForSelector_(b"tkProcessMouseEvent:")

    def tkProcessMouseEvent_(self: object, event: object) -> object:
        try:
            window = event.window()
            if (
                window is not None
                and getattr(window, "_hvl_map", False)
                and int(event.type()) in ignored
            ):
                return event
        except Exception:
            pass
        return original(self, event)

    import objc

    objc.classAddMethod(app_class, b"tkProcessMouseEvent:", tkProcessMouseEvent_)
    app_class._hvl_map_mouse_guard = True  # type: ignore[attr-defined]


class EmbeddedMap:
    """Shows HTML over a Tk frame. Unavailable outside macOS WebKit."""

    def __init__(
        self,
        host: tk.Misc,
        owner: tk.Misc,
        on_pin_click: Callable[[str], None] | None = None,
    ) -> None:
        self.host = host
        self.owner = owner
        self._on_pin_click = on_pin_click
        self._html = ""
        self._loaded = False
        self._pending_script = ""
        self._after_id: str | None = None
        self._pin_poll_id: str | None = None
        self._pin_poll_busy = False
        self._pending_pin = ""
        self._child: Any = None
        self._web: Any = None
        self._parent: Any = None
        self._allow_hide = False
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
        # A click can order the borderless child window out. Place it again
        # after the click, while the map tab is still showing.
        owner.bind("<Button-1>", self._schedule, add="+")
        owner.bind("<ButtonRelease-1>", self._schedule, add="+")
        owner.bind("<Activate>", self._schedule, add="+")
        owner.bind("<FocusIn>", self._schedule, add="+")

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
        if not self.available:
            return
        if self._after_id is not None:
            try:
                self.host.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        try:
            self._after_id = self.host.after(80, self._place)
        except tk.TclError:
            self._after_id = None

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
        self._reveal()
        if self._web is not None and not self._loaded and self._html:
            from Foundation import NSURL

            self._web.loadHTMLString_baseURL_(
                self._html,
                NSURL.URLWithString_("https://localhost/"),
            )
            self._loaded = True
            self._eval_pending()
        if self._loaded:
            self._start_pin_poll()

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
            NSColor,
            NSMakeRect,
            NSWindowAbove,
            NSWindowStyleMaskNonactivatingPanel,
        )
        from WebKit import WKWebView, WKWebViewConfiguration

        _install_map_mouse_guard()
        frame = self._screen_frame() or NSMakeRect(0, 0, 320, 240)
        child = _map_window_class().alloc().initWithContentRect_styleMask_backing_defer_(
            frame,
            NSWindowStyleMaskNonactivatingPanel,
            NSBackingStoreBuffered,
            False,
        )
        child.setReleasedWhenClosed_(False)
        child.setHidesOnDeactivate_(False)
        child.setFloatingPanel_(False)
        child.setOpaque_(True)
        child.setBackgroundColor_(NSColor.whiteColor())
        child.setAcceptsMouseMovedEvents_(True)
        child.setHasShadow_(False)
        child.setLevel_(parent.level())
        child._allow_hide = self._hide_allowed
        child._hvl_map = True
        web = WKWebView.alloc().initWithFrame_configuration_(
            child.contentView().bounds(),
            WKWebViewConfiguration.alloc().init(),
        )
        try:
            web.setUnderPageBackgroundColor_(NSColor.whiteColor())
        except Exception:
            pass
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

    def _start_pin_poll(self) -> None:
        if self._pin_poll_id is not None or self._on_pin_click is None:
            return
        self._schedule_pin_poll()

    def _schedule_pin_poll(self) -> None:
        if self._pin_poll_id is not None:
            return
        try:
            self._pin_poll_id = self.host.after(150, self._poll_pin)
        except tk.TclError:
            self._pin_poll_id = None

    def _stop_pin_poll(self) -> None:
        if self._pin_poll_id is None:
            return
        try:
            self.host.after_cancel(self._pin_poll_id)
        except tk.TclError:
            pass
        self._pin_poll_id = None
        self._pin_poll_busy = False

    def _poll_pin(self) -> None:
        """Read the callsign left by a pin click. Tk asks; the page does not call in."""
        self._pin_poll_id = None
        pending = self._pending_pin
        self._pending_pin = ""
        if pending:
            self._deliver_pin_click(pending)
        if not self._html or self._web is None or not self._loaded:
            return
        try:
            if self._child is None or not self._child.isVisible():
                return
        except Exception:
            return
        if self._pin_poll_busy:
            self._schedule_pin_poll()
            return
        self._pin_poll_busy = True

        def _done(result: object, _error: object) -> None:
            self._pin_poll_busy = False
            text = str(result or "").strip()
            if text:
                self._pending_pin = text
                try:
                    self._web.evaluateJavaScript_completionHandler_(
                        "window.__hvlSelectedPin='';",
                        lambda _result, _error: None,
                    )
                except Exception:
                    pass

        try:
            self._web.evaluateJavaScript_completionHandler_(
                "window.__hvlSelectedPin || ''",
                _done,
            )
        except Exception:
            self._pin_poll_busy = False
        self._schedule_pin_poll()

    def _deliver_pin_click(self, callsign: str) -> None:
        callback = self._on_pin_click
        if callback is None:
            return
        wanted = str(callsign or "").strip()
        if not wanted:
            return
        callback(wanted)

    def pointer_is_over_map(self) -> bool:
        """True when the cursor is inside the map window, not the Tk list."""
        if self._child is None:
            return False
        try:
            from AppKit import NSEvent, NSPointInRect

            if not self._child.isVisible():
                return False
            return bool(NSPointInRect(NSEvent.mouseLocation(), self._child.frame()))
        except Exception:
            return False

    def _reveal(self) -> None:
        if self._child is None or self._parent is None:
            return
        from AppKit import NSWindowAbove

        parent = self._child.parentWindow()
        if parent is not self._parent:
            if parent is not None:
                parent.removeChildWindow_(self._child)
            self._parent.addChildWindow_ordered_(self._child, NSWindowAbove)
        # isVisible stays true when the panel has only slipped behind.
        self._child.orderFront_(None)

    def _find_owner_window(self) -> Any | None:
        from AppKit import NSApplication

        title = self.owner.title()
        for window in NSApplication.sharedApplication().windows():
            if window.parentWindow() is not None:
                continue
            if str(window.title()) == title:
                return window
        return None

    def _hide_allowed(self) -> bool:
        return self._allow_hide

    def _hide(self, _event: object = None) -> None:
        self._stop_pin_poll()
        if self._after_id is not None:
            try:
                self.host.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._child is not None:
            self._allow_hide = True
            try:
                self._child.orderOut_(None)
            finally:
                self._allow_hide = False

    def _close(self, _event: object = None) -> None:
        self._hide()
        if self._child is not None and self._parent is not None:
            self._parent.removeChildWindow_(self._child)
            self._child.close()
        self._child = None
        self._web = None
        self._parent = None
        self._pending_pin = ""
