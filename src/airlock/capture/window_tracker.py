"""Sub-millisecond Quartz window tracker for notification banners & sensitive app blackout.

Runs at 30 Hz via CGWindowListCopyWindowInfo (~0.3 ms, zero OCR delay) so pop-up macOS
notification banners (2FA SMS codes, iMessage/Slack previews) and sensitive apps
(1Password, Messages, WhatsApp, Mail, Keychain) are blurred immediately before OCR.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from airlock.types import Rect

DEFAULT_NOTIFICATION_OWNERS: frozenset[str] = frozenset(
    {
        "notificationcenter",
        "usernotificationcenter",
    }
)

DEFAULT_SENSITIVE_APPS: tuple[str, ...] = (
    "1Password",
    "Bitwarden",
    "Keychain Access",
    "Messages",
    "WhatsApp",
    "Signal",
    "Telegram",
    "Mail",
)

DEFAULT_AUTOTRIGGER_BUNDLES: tuple[str, ...] = (
    "us.zoom.xos",
    "com.microsoft.teams2",
    "com.microsoft.teams",
    "com.openai.chat",
    "com.loom.desktop",
    "com.obsproject.obs-studio",
    "com.cisco.webexmeetingsapp",
)


@dataclass(frozen=True, slots=True)
class WindowRecord:
    """Minimal cross-platform window descriptor (easy to test without Quartz)."""

    window_id: int
    owner_name: str
    layer: int
    alpha: float
    bounds: Rect  # Quartz global top-left logical points
    title: str = ""


def _intersect_rects(a: Rect, b: Rect) -> Rect | None:
    x1 = max(a.x, b.x)
    y1 = max(a.y, b.y)
    x2 = min(a.x2, b.x2)
    y2 = min(a.y2, b.y2)
    if x2 <= x1 or y2 <= y1:
        return None
    return Rect(x=x1, y=y1, width=x2 - x1, height=y2 - y1)


def subtract_rect(target: Rect, occluder: Rect) -> list[Rect]:
    """Return the non-overlapping visible remainder of ``target`` after removing ``occluder``."""
    inter = _intersect_rects(target, occluder)
    if inter is None:
        return [target]

    pieces: list[Rect] = []
    # Top strip
    if inter.y > target.y:
        pieces.append(Rect(target.x, target.y, target.width, inter.y - target.y))
    # Bottom strip
    if inter.y2 < target.y2:
        pieces.append(Rect(target.x, inter.y2, target.width, target.y2 - inter.y2))
    # Left strip (between inter.y and inter.y2)
    if inter.x > target.x:
        pieces.append(Rect(target.x, inter.y, inter.x - target.x, inter.height))
    # Right strip (between inter.y and inter.y2)
    if inter.x2 < target.x2:
        pieces.append(Rect(inter.x2, inter.y, target.x2 - inter.x2, inter.height))
    return pieces


def subtract_occluders(
    target: Rect,
    occluders: list[Rect],
    min_side: float = 18.0,
) -> list[Rect]:
    """Compute only the unoccluded visible pieces of ``target`` behind frontmost windows."""
    visible = [target]
    for occ in occluders:
        next_visible: list[Rect] = []
        for piece in visible:
            if _intersect_rects(piece, occ) is None:
                next_visible.append(piece)
            else:
                for rem in subtract_rect(piece, occ):
                    if rem.width >= min_side and rem.height >= min_side:
                        next_visible.append(rem)
        visible = next_visible
        if not visible:
            break
    return visible


def compute_protected_window_regions(
    windows: list[WindowRecord],
    overlay_quartz_rect: Rect,
    *,
    hide_notifications: bool = True,
    sensitive_app_names: set[str] | frozenset[str] | None = None,
    exclude_window_ids: set[int] | None = None,
    own_owner_names: set[str] | frozenset[str] = frozenset({"airlock"}),
) -> list[tuple[Rect, str]]:
    """Compute overlay-local rectangles for visible notification banners & sensitive app windows.

    ``windows`` must be ordered front-to-back (matching CGWindowListCopyWindowInfo).
    Normal layer-0 opaque windows in front of a sensitive app automatically occlude it so
    a hidden background app never blurs unrelated apps sitting on top of it.
    """
    excluded = exclude_window_ids or set()
    sens_lower = {name.strip().lower() for name in (sensitive_app_names or ()) if name.strip()}
    own_lower = {name.strip().lower() for name in own_owner_names}

    results: list[tuple[Rect, str]] = []
    # Track opaque layer-0 windows seen so far (front-to-back) to avoid painting over front apps
    layer0_occluders: list[Rect] = []

    for win in windows:
        if win.window_id in excluded or win.alpha <= 0.05:
            continue
        if win.bounds.width < 28.0 or win.bounds.height < 22.0:
            continue

        owner_low = win.owner_name.strip().lower()
        if owner_low in own_lower:
            continue

        # 1. Pop-up macOS Notification Center toast banners (always float above layer 0)
        if hide_notifications and owner_low in DEFAULT_NOTIFICATION_OWNERS:
            # Target actual notification toasts (typically ~344x70..220pt), ignoring the
            # full-height Notification Center sidebar drawer or full-screen backdrops.
            if 140.0 <= win.bounds.width <= 540.0 and 32.0 <= win.bounds.height <= 280.0:
                clipped = _intersect_rects(win.bounds, overlay_quartz_rect)
                if clipped is not None and clipped.width >= 24.0 and clipped.height >= 20.0:
                    local = Rect(
                        x=clipped.x - overlay_quartz_rect.x,
                        y=clipped.y - overlay_quartz_rect.y,
                        width=clipped.width,
                        height=clipped.height,
                    )
                    results.append((local, "NOTIFICATION"))
            continue

        # Ignore menu bar extras, dock, wallpaper, and system chrome outside normal app windows
        if win.layer != 0:
            continue

        # 2. Sensitive app windows (exact visible portion after subtracting front windows)
        if owner_low in sens_lower:
            clipped = _intersect_rects(win.bounds, overlay_quartz_rect)
            if clipped is not None:
                visible_pieces = subtract_occluders(clipped, layer0_occluders, min_side=24.0)
                label = win.owner_name.strip()
                for piece in visible_pieces:
                    local = Rect(
                        x=piece.x - overlay_quartz_rect.x,
                        y=piece.y - overlay_quartz_rect.y,
                        width=piece.width,
                        height=piece.height,
                    )
                    results.append((local, label))

        # Any opaque normal-layer window (including sensitive ones) occludes windows behind it
        if win.alpha >= 0.9:
            layer0_occluders.append(win.bounds)

    return results


def list_onscreen_windows() -> list[WindowRecord]:
    """Query macOS WindowServer for current on-screen windows (front-to-back, ~0.3 ms)."""
    try:
        import Quartz

        opts = (
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements
        )
        raw_list: Any = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID)
        if not raw_list:
            return []

        records: list[WindowRecord] = []
        for entry in raw_list:
            b = entry.get("kCGWindowBounds")
            if not b:
                continue
            w = float(b.get("Width", 0.0))
            h = float(b.get("Height", 0.0))
            if w <= 0.0 or h <= 0.0:
                continue
            records.append(
                WindowRecord(
                    window_id=int(entry.get("kCGWindowNumber", 0)),
                    owner_name=str(entry.get("kCGWindowOwnerName", "") or ""),
                    layer=int(entry.get("kCGWindowLayer", 0)),
                    alpha=float(entry.get("kCGWindowAlpha", 1.0)),
                    bounds=Rect(
                        x=float(b.get("X", 0.0)),
                        y=float(b.get("Y", 0.0)),
                        width=w,
                        height=h,
                    ),
                    title=str(entry.get("kCGWindowName", "") or ""),
                )
            )
        return records
    except Exception:
        return []
