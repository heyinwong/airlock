"""Coordinate-space conversions across AppKit, Quartz, Vision, and Retina pixels.

macOS coordinate conventions:
- AppKit global screen space: origin (0, 0) at bottom-left of primary screen, +Y goes UP, logical points.
- Quartz global screen space: origin (0, 0) at top-left of primary screen, +Y goes DOWN, logical points.
- Overlay local flipped NSView space: origin (0, 0) at top-left of overlay, +Y goes DOWN, logical points.
- Apple Vision space: normalized [0, 1] x [0, 1], origin (0, 0) at bottom-left of image, +Y goes UP.
- CGImage pixel space: origin (0, 0) at top-left of image, +Y goes DOWN, backing pixels (points * scale).
"""

from __future__ import annotations

from airlock.types import DisplayInfo, Rect


def appkit_to_quartz(rect: Rect, primary_screen_height: float) -> Rect:
    """Convert an AppKit global rect (bottom-left origin) to Quartz global rect (top-left origin)."""
    return Rect(
        x=rect.x,
        y=primary_screen_height - (rect.y + rect.height),
        width=rect.width,
        height=rect.height,
    )


def quartz_to_appkit(rect: Rect, primary_screen_height: float) -> Rect:
    """Convert a Quartz global rect (top-left origin) to AppKit global rect (bottom-left origin)."""
    return Rect(
        x=rect.x,
        y=primary_screen_height - (rect.y + rect.height),
        width=rect.width,
        height=rect.height,
    )


def vision_norm_to_local_top_left(
    vx: float,
    vy: float,
    vw: float,
    vh: float,
    region_width: float,
    region_height: float,
) -> Rect:
    """Convert Apple Vision normalized bottom-left bbox to top-left rect of size (region_width, region_height)."""
    x = vx * region_width
    y = (1.0 - (vy + vh)) * region_height
    w = vw * region_width
    h = vh * region_height
    return Rect(x=x, y=y, width=w, height=h).clamped(region_width, region_height)


def local_points_to_cgimage_pixels(
    rect: Rect,
    region_width: float,
    region_height: float,
    image_width: int,
    image_height: int,
) -> Rect:
    """Map an overlay-local logical-point rect to CGImage backing pixel coordinates (top-left origin)."""
    if region_width <= 0 or region_height <= 0:
        return Rect(0.0, 0.0, 0.0, 0.0)
    sx = image_width / region_width
    sy = image_height / region_height
    return Rect(
        x=rect.x * sx,
        y=rect.y * sy,
        width=rect.width * sx,
        height=rect.height * sy,
    ).clamped(float(image_width), float(image_height))


def merge_overlapping_rects(rects: list[Rect], margin: float = 2.0) -> list[Rect]:
    """Iteratively merge overlapping or nearly touching rectangles."""
    if len(rects) <= 1:
        return list(rects)

    merged = list(rects)
    changed = True
    while changed:
        changed = False
        next_merged: list[Rect] = []
        used = [False] * len(merged)
        for i, rect_a in enumerate(merged):
            if used[i]:
                continue
            current = rect_a
            used[i] = True
            for j in range(i + 1, len(merged)):
                if not used[j] and current.intersects(merged[j], margin=margin):
                    current = current.union(merged[j])
                    used[j] = True
                    changed = True
            next_merged.append(current)
        merged = next_merged
    return merged


def get_mac_displays() -> list[DisplayInfo]:
    """Query active macOS displays via AppKit NSScreen."""
    import AppKit

    screens = list(AppKit.NSScreen.screens() or [])
    if not screens:
        return []

    primary_height = float(screens[0].frame().size.height)
    displays: list[DisplayInfo] = []
    for idx, screen in enumerate(screens):
        sf = screen.frame()
        appkit_rect = Rect(
            x=float(sf.origin.x),
            y=float(sf.origin.y),
            width=float(sf.size.width),
            height=float(sf.size.height),
        )
        quartz_rect = appkit_to_quartz(appkit_rect, primary_height)
        desc = screen.deviceDescription()
        display_id = int(desc.get("NSScreenNumber", idx))
        displays.append(
            DisplayInfo(
                display_id=display_id,
                appkit_frame=appkit_rect,
                quartz_frame=quartz_rect,
                backing_scale=float(screen.backingScaleFactor()),
                is_primary=(idx == 0),
            )
        )
    return displays


def get_primary_screen_height() -> float:
    """Return primary display height in AppKit points."""
    displays = get_mac_displays()
    if displays:
        return displays[0].appkit_frame.height
    return 0.0
