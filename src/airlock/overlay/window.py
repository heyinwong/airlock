"""Native macOS click-through transparent NSWindow for pre-egress redaction."""

from __future__ import annotations

import AppKit
from Foundation import NSMakeRect

from airlock.coords import appkit_to_quartz, get_primary_screen_height, quartz_to_appkit
from airlock.overlay.renderer import OverlayState, OverlayView
from airlock.types import Rect


class ClickThroughOverlayWindow:
    """Borderless, transparent, click-through NSWindow visible to screen share & AI agents.

    Key macOS properties:
    - ``ignoresMouseEvents = True``: user clicks/scrolls pass straight through to apps below.
    - ``sharingType = NSWindowSharingReadOnly``: Zoom, Meet, OS screenshots, and screen-reading
      AI agents ALWAYS see the painted redaction masks (Pre-Egress guarantee).
    - ``level = NSStatusWindowLevel - 1``: floats above all normal/floating/fullscreen windows
      while staying strictly beneath the macOS Menu Bar dropdown so the user can always access
      our Menu Bar controls even during a Panic Curtain.
    - ``windowNumber``: passed to ``CGWindowListCreateImage(..., kCGWindowListOptionOnScreenBelowWindow)``
      so our own capture engine sees clean unmasked pixels strictly underneath this window.
    """

    def __init__(self, quartz_rect: Rect | None = None) -> None:
        self._primary_height = get_primary_screen_height()
        if quartz_rect is None:
            screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
            sf = screen.frame()
            appkit_rect = Rect(
                x=float(sf.origin.x),
                y=float(sf.origin.y),
                width=float(sf.size.width),
                height=float(sf.size.height),
            )
            quartz_rect = appkit_to_quartz(appkit_rect, self._primary_height)
        else:
            appkit_rect = quartz_to_appkit(quartz_rect, self._primary_height)

        self._quartz_rect = quartz_rect
        self._appkit_rect = appkit_rect

        ns_rect = NSMakeRect(
            appkit_rect.x,
            appkit_rect.y,
            appkit_rect.width,
            appkit_rect.height,
        )
        # Use non-activating NSPanel so the overlay reliably floats over BOTH regular
        # Desktop Spaces AND macOS Full-Screen App Spaces without stealing focus.
        style_mask = (
            AppKit.NSWindowStyleMaskBorderless
            | AppKit.NSWindowStyleMaskNonactivatingPanel
        )
        self._window = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ns_rect,
            style_mask,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self._window.setFloatingPanel_(True)
        self._window.setHidesOnDeactivate_(False)
        self._window.setWorksWhenModal_(True)
        self._window.setOpaque_(False)
        self._window.setBackgroundColor_(AppKit.NSColor.clearColor())
        self._window.setHasShadow_(False)
        self._window.setIgnoresMouseEvents_(True)
        # Stay above regular/floating apps & fullscreen spaces, but below Menu Bar dropdowns
        self._window.setLevel_(int(AppKit.NSStatusWindowLevel) - 1)
        # CRITICAL: ReadOnly ensures screen sharing / screenshots / AI agents capture our masks!
        self._window.setSharingType_(AppKit.NSWindowSharingReadOnly)
        self._window.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
        )
        self._window.setReleasedWhenClosed_(False)

        self._view = OverlayView.alloc().initWithFrame_(
            NSMakeRect(0.0, 0.0, appkit_rect.width, appkit_rect.height)
        )
        self._window.setContentView_(self._view)

    @property
    def ns_window(self) -> AppKit.NSWindow:
        return self._window

    @property
    def view(self) -> OverlayView:
        return self._view

    @property
    def window_number(self) -> int:
        return int(self._window.windowNumber())

    @property
    def quartz_rect(self) -> Rect:
        return self._quartz_rect

    @property
    def appkit_rect(self) -> Rect:
        return self._appkit_rect

    def show(self) -> None:
        self._window.orderFrontRegardless()

    def hide(self) -> None:
        self._window.orderOut_(None)

    def set_region(self, quartz_rect: Rect) -> None:
        self._primary_height = get_primary_screen_height()
        appkit_rect = quartz_to_appkit(quartz_rect, self._primary_height)
        self._quartz_rect = quartz_rect
        self._appkit_rect = appkit_rect
        self._window.setFrame_display_(
            NSMakeRect(appkit_rect.x, appkit_rect.y, appkit_rect.width, appkit_rect.height),
            True,
        )
        self._view.setFrame_(NSMakeRect(0.0, 0.0, appkit_rect.width, appkit_rect.height))

    def update_state(self, state: OverlayState) -> None:
        self._view.update_state(state)

    def close(self) -> None:
        self._window.orderOut_(None)
        self._window.close()
