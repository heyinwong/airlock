"""Live macOS PyObjC integration tests for P0 click-through overlay & below-window capture."""

import time

import numpy as np
import pytest

from airlock.capture.base import (
    cgimage_to_gray_thumbnail,
    cgimage_to_rgb_numpy,
    compute_motion_score,
)
from airlock.coords import get_primary_screen_height, quartz_to_appkit
from airlock.types import Rect


def _pump_runloop(seconds: float = 0.08) -> None:
    from Foundation import NSDate, NSRunLoop

    deadline = time.time() + seconds
    rl = NSRunLoop.currentRunLoop()
    while time.time() < deadline:
        rl.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.015))


@pytest.mark.macos_gui
def test_click_through_overlay_properties_and_below_window_isolation():
    """Prove empirically on macOS WindowServer:
    1. ClickThroughOverlayWindow is click-through (ignoresMouseEvents=True) and visible to
       screen-sharing / AI agents (sharingType=NSWindowSharingReadOnly).
    2. Capturing OnScreenOnly sees the RED overlay (what Zoom / Skydive receive).
    3. Capturing OnScreenBelowWindow(overlay.window_number) sees the GREEN window underneath
       and ZERO red overlay pixels (breaking the self-capture feedback loop!).
    """
    import AppKit
    from Foundation import NSMakeRect

    from airlock.capture.quartz_capture import QuartzBelowWindowCapture
    from airlock.overlay.renderer import OverlayState, make_mosaic_cgimage
    from airlock.overlay.window import ClickThroughOverlayWindow
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    quartz_rect = Rect(x=120.0, y=120.0, width=160.0, height=160.0)
    primary_h = get_primary_screen_height()
    appkit_rect = quartz_to_appkit(quartz_rect, primary_h)

    # Bottom backing window painted solid bright GREEN
    under_win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(appkit_rect.x, appkit_rect.y, appkit_rect.width, appkit_rect.height),
        AppKit.NSWindowStyleMaskBorderless,
        AppKit.NSBackingStoreBuffered,
        False,
    )
    under_win.setOpaque_(True)
    under_win.setBackgroundColor_(
        AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.95, 0.0, 1.0)
    )
    under_win.setLevel_(int(AppKit.NSStatusWindowLevel) - 3)
    under_win.setReleasedWhenClosed_(False)

    overlay = ClickThroughOverlayWindow(quartz_rect=quartz_rect)
    try:
        assert overlay.ns_window.ignoresMouseEvents() is True
        assert overlay.ns_window.sharingType() == AppKit.NSWindowSharingReadOnly
        assert overlay.window_number > 0

        under_win.orderFrontRegardless()
        overlay.update_state(OverlayState(debug_solid_rgba=(0.95, 0.0, 0.0, 1.0)))
        overlay.show()
        overlay.ns_window.display()
        under_win.display()
        _pump_runloop(0.15)

        cap = QuartzBelowWindowCapture(best_resolution=True)

        # A. What external screen-share / AI agents capture (includes overlay)
        external_view = cap.grab(quartz_rect, exclude_window_id=None)
        assert external_view is not None
        ext_rgb = cgimage_to_rgb_numpy(external_view.cg_image)
        assert ext_rgb.size > 0
        # Crop inner region to avoid window edge anti-aliasing
        h, w, _ = ext_rgb.shape
        ext_center = ext_rgb[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4]
        ext_mean_r, ext_mean_g, ext_mean_b = ext_center.mean(axis=(0, 1))
        assert ext_mean_r > 180 and ext_mean_g < 60, (
            f"Expected RED overlay in external capture, got RGB=({ext_mean_r:.1f}, {ext_mean_g:.1f}, {ext_mean_b:.1f})"
        )

        # B. What Airlock captures strictly below the overlay (excludes overlay!)
        below_view = cap.grab(quartz_rect, exclude_window_id=overlay.window_number)
        assert below_view is not None
        below_rgb = cgimage_to_rgb_numpy(below_view.cg_image)
        bh, bw, _ = below_rgb.shape
        below_center = below_rgb[bh // 4 : 3 * bh // 4, bw // 4 : 3 * bw // 4]
        below_mean_r, below_mean_g, below_mean_b = below_center.mean(axis=(0, 1))
        assert below_mean_g > 180 and below_mean_r < 60, (
            f"Expected GREEN underlying window below overlay, got RGB=({below_mean_r:.1f}, {below_mean_g:.1f}, {below_mean_b:.1f})"
        )

        # C. Fast 160x90 grayscale thumbnail & motion diff + mosaic helper
        thumb_a = cgimage_to_gray_thumbnail(below_view.cg_image)
        thumb_b = cgimage_to_gray_thumbnail(external_view.cg_image)
        assert thumb_a.shape == (90, 160)
        assert compute_motion_score(thumb_a, thumb_a) == 0.0
        assert compute_motion_score(thumb_a, thumb_b) > 20.0

        mosaic = make_mosaic_cgimage(below_view.cg_image, 0, 0, below_view.pixel_width, below_view.pixel_height)
        assert mosaic is not None
        mosaic_rgb = cgimage_to_rgb_numpy(mosaic)
        assert mosaic_rgb.size > 0
        assert np.mean(mosaic_rgb[:, :, 1]) > 150
    finally:
        overlay.close()
        under_win.orderOut_(None)
        under_win.close()
        _pump_runloop(0.05)
