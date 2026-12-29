"""Capture backend protocol and zero-copy CapturedFrame container."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from airlock.types import Rect


@dataclass(slots=True)
class CapturedFrame:
    """Zero-copy screen capture wrapping a CoreGraphics CGImageRef."""

    cg_image: Any  # Quartz.CGImageRef
    quartz_rect: Rect  # Captured region in Quartz global logical points
    pixel_width: int
    pixel_height: int
    timestamp: float
    backend_name: str

    @property
    def logical_width(self) -> float:
        return self.quartz_rect.width

    @property
    def logical_height(self) -> float:
        return self.quartz_rect.height

    @property
    def scale_x(self) -> float:
        return self.pixel_width / self.logical_width if self.logical_width > 0 else 1.0

    @property
    def scale_y(self) -> float:
        return self.pixel_height / self.logical_height if self.logical_height > 0 else 1.0


def cgimage_to_gray_thumbnail(
    cg_image: Any,
    thumb_width: int = 160,
    thumb_height: int = 90,
) -> np.ndarray:
    """Downsample a CGImageRef directly into a tiny uint8 grayscale array via CoreGraphics.

    Avoids full-resolution Retina RGBA->NumPy copies (~24 MB -> 14 KB per frame) so
    motion detection runs in <1 ms on Apple Silicon.
    """
    import Quartz

    width = max(int(thumb_width), 1)
    height = max(int(thumb_height), 1)
    buf = bytearray(width * height)
    color_space = Quartz.CGColorSpaceCreateDeviceGray()
    ctx = Quartz.CGBitmapContextCreate(
        buf,
        width,
        height,
        8,
        width,
        color_space,
        Quartz.kCGImageAlphaNone,
    )
    if ctx is None:
        return np.zeros((height, width), dtype=np.uint8)

    Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationLow)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, width, height), cg_image)
    return np.frombuffer(buf, dtype=np.uint8).reshape((height, width)).copy()


def cgimage_to_rgb_numpy(cg_image: Any) -> np.ndarray:
    """Convert a CGImageRef to an RGB uint8 NumPy array (used in tests and offline tools)."""
    import Quartz

    width = int(Quartz.CGImageGetWidth(cg_image))
    height = int(Quartz.CGImageGetHeight(cg_image))
    if width <= 0 or height <= 0:
        return np.zeros((0, 0, 3), dtype=np.uint8)

    bytes_per_row = width * 4
    buf = bytearray(height * bytes_per_row)
    color_space = Quartz.CGColorSpaceCreateDeviceRGB()
    bitmap_info = Quartz.kCGImageAlphaPremultipliedLast | Quartz.kCGBitmapByteOrder32Big
    ctx = Quartz.CGBitmapContextCreate(
        buf,
        width,
        height,
        8,
        bytes_per_row,
        color_space,
        bitmap_info,
    )
    if ctx is None:
        return np.zeros((height, width, 3), dtype=np.uint8)

    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, width, height), cg_image)
    rgba = np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 4))
    return rgba[:, :, :3].copy()


def compute_motion_score(prev_thumb: np.ndarray | None, curr_thumb: np.ndarray) -> float:
    """Mean absolute pixel intensity delta between consecutive grayscale thumbnails."""
    if prev_thumb is None or prev_thumb.shape != curr_thumb.shape:
        return 0.0
    diff = np.abs(curr_thumb.astype(np.int16) - prev_thumb.astype(np.int16))
    return float(np.mean(diff))


class CaptureBackend(Protocol):
    """Protocol implemented by macOS screen capture engines."""

    name: str

    def grab(self, quartz_rect: Rect, exclude_window_id: int | None = None) -> CapturedFrame | None:
        """Capture the given Quartz logical-point rect while excluding our overlay window."""
        ...
