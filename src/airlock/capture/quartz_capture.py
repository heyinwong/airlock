"""Primary macOS capture backend using Quartz CGWindowListCreateImage below-window capture.

Using ``kCGWindowListOptionOnScreenBelowWindow`` with the overlay NSWindow's windowNumber
captures *only* windows strictly beneath our click-through overlay. This breaks the
self-capture feedback loop completely:
- Zoom / Google Meet / Skydive / OS screenshots capture the overlay masks (Pre-Egress).
- Airlock captures clean unmasked pixels underneath the overlay for continuous OCR,
  even while a full-screen fail-closed privacy curtain is active.
"""

from __future__ import annotations

import time

from airlock.capture.base import CapturedFrame
from airlock.types import Rect


def has_screen_recording_permission() -> bool:
    """Return True if the current process holds macOS Screen Recording permission."""
    try:
        import Quartz

        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return False


def request_screen_recording_permission() -> bool:
    """Trigger the macOS Screen Recording consent prompt if not already granted."""
    try:
        import Quartz

        return bool(Quartz.CGRequestScreenCaptureAccess())
    except Exception:
        return False


class QuartzBelowWindowCapture:
    """Zero-copy CoreGraphics screen capture excluding the overlay window and anything above it."""

    name = "quartz_below_window"

    def __init__(self, best_resolution: bool = True) -> None:
        self.best_resolution = best_resolution

    def grab(self, quartz_rect: Rect, exclude_window_id: int | None = None) -> CapturedFrame | None:
        if quartz_rect.width <= 0 or quartz_rect.height <= 0:
            return None

        import Quartz

        cg_rect = Quartz.CGRectMake(
            float(quartz_rect.x),
            float(quartz_rect.y),
            float(quartz_rect.width),
            float(quartz_rect.height),
        )

        if exclude_window_id is not None and exclude_window_id > 0:
            list_option = Quartz.kCGWindowListOptionOnScreenBelowWindow
            window_id = int(exclude_window_id)
        else:
            list_option = Quartz.kCGWindowListOptionOnScreenOnly
            window_id = Quartz.kCGNullWindowID

        image_option = Quartz.kCGWindowImageBoundsIgnoreFraming
        if self.best_resolution:
            image_option |= Quartz.kCGWindowImageBestResolution
        else:
            image_option |= Quartz.kCGWindowImageNominalResolution

        cg_image = Quartz.CGWindowListCreateImage(cg_rect, list_option, window_id, image_option)
        if cg_image is None:
            return None

        pixel_w = int(Quartz.CGImageGetWidth(cg_image))
        pixel_h = int(Quartz.CGImageGetHeight(cg_image))
        if pixel_w <= 0 or pixel_h <= 0:
            return None

        return CapturedFrame(
            cg_image=cg_image,
            quartz_rect=quartz_rect,
            pixel_width=pixel_w,
            pixel_height=pixel_h,
            timestamp=time.time(),
            backend_name=self.name,
        )
