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


@dataclass(frozen=True, slots=True)
class MotionAnalysis:
    """Spatial 4x4 grid motion telemetry to separate scene transitions from corner animations."""

    overall_mean: float
    active_cell_ratio: float
    max_cell_mean: float
    is_scene_transition: bool


def compute_motion_score(prev_thumb: np.ndarray | None, curr_thumb: np.ndarray) -> float:
    """Mean absolute pixel intensity delta between consecutive grayscale thumbnails."""
    if prev_thumb is None or prev_thumb.shape != curr_thumb.shape:
        return 0.0
    diff = np.abs(curr_thumb.astype(np.int16) - prev_thumb.astype(np.int16))
    return float(np.mean(diff))


def analyze_spatial_motion(
    prev_thumb: np.ndarray | None,
    curr_thumb: np.ndarray,
    grid_rows: int = 4,
    grid_cols: int = 4,
    cell_threshold: float = 4.0,
    scene_ratio_threshold: float = 0.35,
    overall_threshold: float = 3.2,
) -> MotionAnalysis:
    """Evaluate motion across a spatial grid so corner videos/GIFs don't flash full-screen curtains.

    - A single-quadrant animation (e.g., YouTube/Slack GIF) raises ``max_cell_mean`` so
      background OCR still runs immediately, while ``active_cell_ratio`` stays low (< 0.35)
      and avoids interrupting the entire screen with a fail-closed curtain.
    - Scrolling, tab switches, or Space swipes move >= 35% of cells simultaneously and
      immediately trigger ``is_scene_transition = True``.
    """
    if prev_thumb is None or prev_thumb.shape != curr_thumb.shape or curr_thumb.size == 0:
        return MotionAnalysis(0.0, 0.0, 0.0, False)

    diff = np.abs(curr_thumb.astype(np.int16) - prev_thumb.astype(np.int16))
    overall = float(np.mean(diff))

    h, w = diff.shape
    rows = max(1, min(grid_rows, h))
    cols = max(1, min(grid_cols, w))
    r_edges = np.linspace(0, h, rows + 1, dtype=int)
    c_edges = np.linspace(0, w, cols + 1, dtype=int)

    active_cells = 0
    total_cells = rows * cols
    max_cell = 0.0
    for r in range(rows):
        for c in range(cols):
            patch = diff[r_edges[r] : r_edges[r + 1], c_edges[c] : c_edges[c + 1]]
            cell_mean = float(np.mean(patch)) if patch.size else 0.0
            if cell_mean > max_cell:
                max_cell = cell_mean
            if cell_mean >= cell_threshold:
                active_cells += 1

    ratio = active_cells / max(total_cells, 1)
    is_scene = (overall >= overall_threshold) and (ratio >= scene_ratio_threshold)
    return MotionAnalysis(
        overall_mean=overall,
        active_cell_ratio=ratio,
        max_cell_mean=max_cell,
        is_scene_transition=is_scene,
    )


def compute_boxes_motion_score(
    prev_thumb: np.ndarray | None,
    curr_thumb: np.ndarray,
    box_rects: list[Rect],
    region_width: float,
    region_height: float,
    pad_px: int = 3,
) -> float:
    """Return the maximum mean pixel diff inside/around any currently masked RedactionBox.

    Even if a small window containing sensitive data is dragged slowly (moving < 25% of
    the full display), pixels directly beneath active masks change immediately so Airlock
    can raise the fail-closed blur veil within a single 33 ms tick before secrets slip out.
    """
    if (
        prev_thumb is None
        or prev_thumb.shape != curr_thumb.shape
        or curr_thumb.size == 0
        or not box_rects
        or region_width <= 0
        or region_height <= 0
    ):
        return 0.0

    h, w = curr_thumb.shape
    diff = np.abs(curr_thumb.astype(np.int16) - prev_thumb.astype(np.int16))
    sx = w / float(region_width)
    sy = h / float(region_height)

    max_delta = 0.0
    for r in box_rects:
        x1 = max(0, int(r.x * sx) - pad_px)
        y1 = max(0, int(r.y * sy) - pad_px)
        x2 = min(w, int(r.x2 * sx) + pad_px + 1)
        y2 = min(h, int(r.y2 * sy) + pad_px + 1)
        if x2 <= x1 or y2 <= y1:
            continue
        val = float(np.mean(diff[y1:y2, x1:x2]))
        if val > max_delta:
            max_delta = val
    return max_delta


class CaptureBackend(Protocol):
    """Protocol implemented by macOS screen capture engines."""

    name: str

    def grab(self, quartz_rect: Rect, exclude_window_id: int | None = None) -> CapturedFrame | None:
        """Capture the given Quartz logical-point rect while excluding our overlay window."""
        ...
