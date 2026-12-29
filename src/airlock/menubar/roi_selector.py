"""Pure AppKit click-and-drag screen Region-Of-Interest (ROI) selector (zero OpenCV UI)."""

from __future__ import annotations

from typing import Callable

import AppKit
import objc
from Foundation import NSMakePoint, NSMakeRect

from airlock.coords import appkit_to_quartz, get_primary_screen_height
from airlock.types import Rect


class _ROISelectorView(AppKit.NSView):
    def initWithFrame_onComplete_(self, frame, on_complete):
        self = objc.super(_ROISelectorView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._on_complete = on_complete
        self._start = None
        self._current = None
        return self

    def isFlipped(self):
        return True

    def acceptsFirstResponder(self):
        return True

    def mouseDown_(self, event):
        pt = self.convertPoint_fromView_(event.locationInWindow(), None)
        self._start = (float(pt.x), float(pt.y))
        self._current = self._start
        self.setNeedsDisplay_(True)

    def mouseDragged_(self, event):
        pt = self.convertPoint_fromView_(event.locationInWindow(), None)
        self._current = (float(pt.x), float(pt.y))
        self.setNeedsDisplay_(True)

    def mouseUp_(self, event):
        if self._start is None:
            return
        pt = self.convertPoint_fromView_(event.locationInWindow(), None)
        x1, y1 = self._start
        x2, y2 = float(pt.x), float(pt.y)
        rx = min(x1, x2)
        ry = min(y1, y2)
        rw = abs(x2 - x1)
        rh = abs(y2 - y1)
        if rw >= 60 and rh >= 40:
            self._on_complete(Rect(x=rx, y=ry, width=rw, height=rh))
        else:
            self._on_complete(None)

    def keyDown_(self, event):
        if event.keyCode() == 53:  # ESC
            self._on_complete(None)

    def drawRect_(self, dirty_rect):
        bounds = self.bounds()
        AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.04, 0.06, 0.10, 0.42).setFill()
        AppKit.NSRectFill(bounds)

        # Prompt banner at top center
        banner = "Drag to select protected region · Press ESC to cancel"
        attrs = {
            AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(
                14.0, AppKit.NSFontWeightSemibold
            ),
            AppKit.NSForegroundColorAttributeName: AppKit.NSColor.whiteColor(),
        }
        ns_str = AppKit.NSString.stringWithString_(banner)
        sz = ns_str.sizeWithAttributes_(attrs)
        bx = (float(bounds.size.width) - sz.width) * 0.5
        pill = NSMakeRect(bx - 18, 34, sz.width + 36, sz.height + 16)
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(pill, 10, 10)
        AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.08, 0.10, 0.15, 0.90).setFill()
        path.fill()
        ns_str.drawAtPoint_withAttributes_(NSMakePoint(bx, 42), attrs)

        if self._start and self._current:
            x1, y1 = self._start
            x2, y2 = self._current
            sel = NSMakeRect(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
            AppKit.NSColor.clearColor().setFill()
            AppKit.NSRectFill(sel)
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.28, 0.85, 0.98, 0.95).setStroke()
            border = AppKit.NSBezierPath.bezierPathWithRect_(sel)
            border.setLineWidth_(2.0)
            border.stroke()


class NativeROISelector:
    """Opens a fullscreen AppKit drag selector on the active screen and returns a Quartz Rect."""

    def __init__(self, on_selected: Callable[[Rect | None], None]) -> None:
        self._on_selected = on_selected
        self._window: AppKit.NSWindow | None = None

    def open(self) -> None:
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        sf = screen.frame()
        primary_h = get_primary_screen_height()
        screen_appkit = Rect(
            x=float(sf.origin.x),
            y=float(sf.origin.y),
            width=float(sf.size.width),
            height=float(sf.size.height),
        )
        screen_quartz = appkit_to_quartz(screen_appkit, primary_h)

        def finish(local_rect: Rect | None) -> None:
            self.close()
            if local_rect is None:
                self._on_selected(None)
                return
            global_quartz = Rect(
                x=screen_quartz.x + local_rect.x,
                y=screen_quartz.y + local_rect.y,
                width=local_rect.width,
                height=local_rect.height,
            )
            self._on_selected(global_quartz)

        win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            sf,
            AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        win.setOpaque_(False)
        win.setBackgroundColor_(AppKit.NSColor.clearColor())
        win.setLevel_(int(AppKit.NSStatusWindowLevel) + 2)
        win.setReleasedWhenClosed_(False)

        view = _ROISelectorView.alloc().initWithFrame_onComplete_(
            NSMakeRect(0, 0, sf.size.width, sf.size.height),
            finish,
        )
        win.setContentView_(view)
        win.makeKeyAndOrderFront_(None)
        win.makeFirstResponder_(view)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self._window = win

    def close(self) -> None:
        if self._window is not None:
            self._window.orderOut_(None)
            self._window.close()
            self._window = None
