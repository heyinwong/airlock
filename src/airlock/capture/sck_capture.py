"""ScreenCaptureKit (macOS 14+) single-frame capture backend.

Provides a modern fallback/alternative to ``CGWindowListCreateImage`` using
``SCShareableContent`` + ``SCContentFilter(display:excludingWindows:)`` +
``SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_``.
"""

from __future__ import annotations

import threading
import time

from airlock.capture.base import CapturedFrame
from airlock.types import Rect


class ScreenCaptureKitCapture:
    """On-demand ScreenCaptureKit capture excluding the overlay NSWindow."""

    name = "screencapturekit"

    def __init__(self, timeout_seconds: float = 1.5) -> None:
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def is_available() -> bool:
        try:
            import ScreenCaptureKit  # noqa: F401

            return hasattr(ScreenCaptureKit, "SCScreenshotManager")
        except Exception:
            return False

    def grab(self, quartz_rect: Rect, exclude_window_id: int | None = None) -> CapturedFrame | None:
        if not self.is_available() or quartz_rect.width <= 0 or quartz_rect.height <= 0:
            return None

        import Quartz
        import ScreenCaptureKit as SCK

        content_box: dict[str, object] = {}
        content_done = threading.Event()

        def on_content(content, error):
            content_box["content"] = content
            content_box["error"] = error
            content_done.set()

        SCK.SCShareableContent.getShareableContentWithCompletionHandler_(on_content)
        if not content_done.wait(self.timeout_seconds) or content_box.get("content") is None:
            return None

        content = content_box["content"]
        displays = list(content.displays() or [])
        if not displays:
            return None

        # Pick display containing the top-left of quartz_rect (fallback to primary)
        target_display = displays[0]
        for disp in displays:
            frame = disp.frame()
            if (
                frame.origin.x <= quartz_rect.x < frame.origin.x + frame.size.width
                and frame.origin.y <= quartz_rect.y < frame.origin.y + frame.size.height
            ):
                target_display = disp
                break

        excluded = []
        if exclude_window_id is not None and exclude_window_id > 0:
            for win in content.windows() or []:
                if int(win.windowID()) == int(exclude_window_id):
                    excluded.append(win)

        content_filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(
            target_display,
            excluded,
        )
        disp_frame = target_display.frame()
        source_rect = Quartz.CGRectMake(
            float(quartz_rect.x - disp_frame.origin.x),
            float(quartz_rect.y - disp_frame.origin.y),
            float(quartz_rect.width),
            float(quartz_rect.height),
        )
        config = SCK.SCStreamConfiguration.alloc().init()
        config.setSourceRect_(source_rect)
        config.setWidth_(max(int(quartz_rect.width * 2), 1))
        config.setHeight_(max(int(quartz_rect.height * 2), 1))
        config.setShowsCursor_(False)

        shot_box: dict[str, object] = {}
        shot_done = threading.Event()

        def on_shot(cg_image, error):
            shot_box["image"] = cg_image
            shot_box["error"] = error
            shot_done.set()

        SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
            content_filter,
            config,
            on_shot,
        )
        if not shot_done.wait(self.timeout_seconds):
            return None

        cg_image = shot_box.get("image")
        if cg_image is None:
            return None

        return CapturedFrame(
            cg_image=cg_image,
            quartz_rect=quartz_rect,
            pixel_width=int(Quartz.CGImageGetWidth(cg_image)),
            pixel_height=int(Quartz.CGImageGetHeight(cg_image)),
            timestamp=time.time(),
            backend_name=self.name,
        )
