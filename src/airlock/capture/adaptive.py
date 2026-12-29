"""Adaptive macOS capture backend: Quartz below-window primary with automatic ScreenCaptureKit failover."""

from __future__ import annotations

from airlock.capture.base import CaptureBackend, CapturedFrame
from airlock.capture.quartz_capture import QuartzBelowWindowCapture
from airlock.capture.sck_capture import ScreenCaptureKitCapture
from airlock.types import Rect


class AdaptiveMacCapture:
    """Tries Quartz below-window capture first; fails over to ScreenCaptureKit if Quartz stops returning frames."""

    def __init__(
        self,
        primary: CaptureBackend | None = None,
        fallback: CaptureBackend | None = None,
        failover_threshold: int = 3,
    ) -> None:
        self.primary: CaptureBackend = primary or QuartzBelowWindowCapture(best_resolution=True)
        self.fallback: CaptureBackend | None = fallback or (
            ScreenCaptureKitCapture() if ScreenCaptureKitCapture.is_available() else None
        )
        self.failover_threshold = max(int(failover_threshold), 1)
        self._consecutive_primary_failures = 0
        self._using_fallback = False

    @property
    def name(self) -> str:
        if self._using_fallback and self.fallback is not None:
            return self.fallback.name
        return self.primary.name

    @property
    def using_fallback(self) -> bool:
        return self._using_fallback

    def grab(self, quartz_rect: Rect, exclude_window_id: int | None = None) -> CapturedFrame | None:
        if self._using_fallback and self.fallback is not None:
            return self.fallback.grab(quartz_rect, exclude_window_id=exclude_window_id)

        frame = self.primary.grab(quartz_rect, exclude_window_id=exclude_window_id)
        if frame is not None:
            self._consecutive_primary_failures = 0
            return frame

        self._consecutive_primary_failures += 1
        if self.fallback is not None and self._consecutive_primary_failures >= self.failover_threshold:
            fb_frame = self.fallback.grab(quartz_rect, exclude_window_id=exclude_window_id)
            if fb_frame is not None:
                self._using_fallback = True
                return fb_frame
        return None
