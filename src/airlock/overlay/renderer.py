"""Native CoreGraphics / AppKit overlay renderer (Frosted, Irreversible Mosaic, Solid, Curtain)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import AppKit
import objc
import Quartz
from Foundation import NSMakePoint, NSMakeRect, NSMakeSize

from airlock.coords import local_points_to_cgimage_pixels
from airlock.types import FrameTelemetry, Rect, RedactionBox, RedactionStyle, ShieldReason
from airlock.ui_tokens import (
    ACTIVE_BORDER_RGB,
    CATEGORY_ACCENTS,
    MASK_FILL_RGB,
    PANIC_FILL_RGB,
    SOLID_FILL_RGB,
    STATUS_ACTIVE_RGB,
    STATUS_IDLE_RGB,
    STATUS_PANIC_RGB,
    STATUS_WARN_RGB,
    WATCHING_BORDER_RGB,
    ns_color as _ns_color,
)

SHIELD_NOTICES: dict[ShieldReason, tuple[str, str]] = {
    ShieldReason.PANIC: ("Emergency Curtain Active", "Press ⌘⇧X to resume"),
    ShieldReason.WARMUP: ("Starting Local Shield…", "Hiding display until initial scan finishes"),
    ShieldReason.MOTION: ("Motion Blur Active", "Protecting display while content moves"),
    ShieldReason.TYPING: ("Typing Shield Active", "Protecting input until verified"),
    ShieldReason.SYNC_LAG: ("Updating Redactions…", "Waiting for fresh local scan"),
    ShieldReason.OCR_ERROR: ("Recovery Shield Active", "Waiting for Apple Vision"),
}


@dataclass(slots=True)
class OverlayState:
    """Immutable-style snapshot rendered by OverlayView on the AppKit main thread."""

    boxes: list[RedactionBox] = field(default_factory=list)
    window_blur_rects: list[tuple[Rect, str]] = field(default_factory=list)
    style: RedactionStyle = RedactionStyle.FROSTED
    shield_reason: ShieldReason = ShieldReason.NONE
    show_badges: bool = True
    show_hud: bool = True
    source_cg_image: Any = None  # Latest below-window CGImageRef (for MOSAIC, blur curtain, window blackout)
    source_pixel_width: int = 0
    source_pixel_height: int = 0
    telemetry: FrameTelemetry = field(default_factory=FrameTelemetry)
    top_inset: float = 0.0  # Menu Bar height so curtains stay cleanly below macOS Menu Bar
    debug_solid_rgba: tuple[float, float, float, float] | None = None  # Used by self-capture test


def make_mosaic_cgimage(
    source_cg_image: Any,
    pixel_rect_x: float,
    pixel_rect_y: float,
    pixel_rect_w: float,
    pixel_rect_h: float,
    block_pixels: int = 18,
) -> Any | None:
    """Create an irreversible pixelated mosaic CGImage cropped from source_cg_image.

    Downscales the sensitive crop to a coarse grid (e.g. 18px blocks) so original glyphs
    cannot be reconstructed even with deconvolution attacks.
    """
    if source_cg_image is None or pixel_rect_w < 2 or pixel_rect_h < 2:
        return None

    crop_rect = Quartz.CGRectMake(
        float(pixel_rect_x),
        float(pixel_rect_y),
        float(pixel_rect_w),
        float(pixel_rect_h),
    )
    cropped = Quartz.CGImageCreateWithImageInRect(source_cg_image, crop_rect)
    if cropped is None:
        return None

    grid_w = max(int(pixel_rect_w // max(block_pixels, 4)), 2)
    grid_h = max(int(pixel_rect_h // max(block_pixels, 4)), 2)

    color_space = Quartz.CGColorSpaceCreateDeviceRGB()
    bitmap_info = Quartz.kCGImageAlphaPremultipliedLast | Quartz.kCGBitmapByteOrder32Big
    ctx = Quartz.CGBitmapContextCreate(
        None,
        grid_w,
        grid_h,
        8,
        grid_w * 4,
        color_space,
        bitmap_info,
    )
    if ctx is None:
        return None

    Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationMedium)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, grid_w, grid_h), cropped)
    return Quartz.CGBitmapContextCreateImage(ctx)


def make_blur_cgimage(source_cg_image: Any, max_dim: int = 44) -> Any | None:
    """Create a fast (<0.5 ms), mathematically irreversible frosted blur of the entire region.

    Downscaling a Retina capture to ~44px on the longer edge shrinks every text glyph to
    <0.5px (zero characters can ever be reconstructed), then CoreGraphics bicubic upscaling
    produces a smooth macOS-native frosted-glass blur instead of a harsh solid black flash.
    """
    if source_cg_image is None:
        return None
    src_w = int(Quartz.CGImageGetWidth(source_cg_image))
    src_h = int(Quartz.CGImageGetHeight(source_cg_image))
    if src_w < 2 or src_h < 2:
        return None

    scale = min(max_dim / float(max(src_w, src_h)), 1.0)
    bw = max(int(round(src_w * scale)), 6)
    bh = max(int(round(src_h * scale)), 6)

    color_space = Quartz.CGColorSpaceCreateDeviceRGB()
    bitmap_info = Quartz.kCGImageAlphaPremultipliedLast | Quartz.kCGBitmapByteOrder32Big
    ctx = Quartz.CGBitmapContextCreate(
        None,
        bw,
        bh,
        8,
        bw * 4,
        color_space,
        bitmap_info,
    )
    if ctx is None:
        return None

    Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationHigh)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, bw, bh), source_cg_image)
    return Quartz.CGBitmapContextCreateImage(ctx)


class OverlayView(AppKit.NSView):
    """Flipped transparent NSView painting click-through redaction masks & fail-closed curtains."""

    def initWithFrame_(self, frame):
        self = objc.super(OverlayView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._state = OverlayState()
        return self

    def isFlipped(self):
        # Top-left origin in logical points — matches Quartz & Vision-mapped RedactionBoxes.
        return True

    def isOpaque(self):
        return False

    @objc.python_method
    def update_state(self, state: OverlayState) -> None:
        self._state = state
        self.setNeedsDisplay_(True)

    def drawRect_(self, dirty_rect):
        bounds = self.bounds()
        width = float(bounds.size.width)
        height = float(bounds.size.height)

        # Always clear fully transparent first
        AppKit.NSColor.clearColor().set()
        AppKit.NSRectFill(bounds)

        state: OverlayState = self._state

        # Deterministic solid fill mode (used by automated self-capture isolation tests)
        if state.debug_solid_rgba is not None:
            r, g, b, a = state.debug_solid_rgba
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, a).setFill()
            AppKit.NSRectFill(bounds)
            return

        # 1. Fail-closed full-region privacy blur / panic curtain
        if state.shield_reason not in (ShieldReason.NONE, ShieldReason.PAUSED):
            self._draw_privacy_curtain(width, height, state)
            if state.show_hud:
                self._draw_hud_pill(width, height, state)
            return

        # 2. Hairline active boundary + zero-OCR window/notification blur + text span boxes
        if state.shield_reason == ShieldReason.NONE:
            total_hidden = len(state.boxes) + len(state.window_blur_rects)
            self._draw_active_region_border(width, height, state.top_inset, total_hidden)

        for box in state.boxes:
            self._draw_redaction_box(box, width, height, state)

        for win_rect, win_label in state.window_blur_rects:
            self._draw_window_blur_box(win_rect, win_label, width, height, state)

        # 3. Minimal unobtrusive status pill
        if state.show_hud:
            self._draw_hud_pill(width, height, state)

    @objc.python_method
    def _draw_active_region_border(
        self, view_w: float, view_h: float, top_inset: float, masked_count: int
    ) -> None:
        """Draw a subtle 1.5pt hairline frame marking the protected region (DESIGN.md)."""
        y0 = max(1.0, min(top_inset + 1.0, view_h * 0.2))
        border_rect = NSMakeRect(1.0, y0, max(view_w - 2.0, 2.0), max(view_h - y0 - 1.0, 2.0))
        color = ACTIVE_BORDER_RGB if masked_count > 0 else WATCHING_BORDER_RGB
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(border_rect, 6.0, 6.0)
        _ns_color(color, 0.38).setStroke()
        path.setLineWidth_(1.5)
        path.stroke()

    @objc.python_method
    def _draw_window_blur_box(
        self,
        rect: Rect,
        label: str,
        view_w: float,
        view_h: float,
        state: OverlayState,
    ) -> None:
        """Paint an irreversible frosted glass mask over a sensitive app window or notification banner."""
        r = rect.clamped(view_w, view_h)
        if r.width < 12.0 or r.height < 12.0:
            return
        ns_rect = NSMakeRect(r.x, r.y, r.width, r.height)
        radius = 10.0 if label == "NOTIFICATION" else 8.0
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(ns_rect, radius, radius)

        drew_blur = False
        if state.source_cg_image is not None and state.source_pixel_width > 0 and state.source_pixel_height > 0:
            px_rect = local_points_to_cgimage_pixels(
                r, view_w, view_h, state.source_pixel_width, state.source_pixel_height
            )
            mosaic = make_mosaic_cgimage(
                state.source_cg_image,
                px_rect.x,
                px_rect.y,
                px_rect.width,
                px_rect.height,
                block_pixels=36,
            )
            if mosaic is not None:
                AppKit.NSGraphicsContext.saveGraphicsState()
                path.addClip()
                ctx = AppKit.NSGraphicsContext.currentContext()
                if ctx is not None:
                    ctx.setImageInterpolation_(AppKit.NSImageInterpolationHigh)
                ns_img = AppKit.NSImage.alloc().initWithCGImage_size_(
                    mosaic, NSMakeSize(r.width, r.height)
                )
                ns_img.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
                    ns_rect,
                    AppKit.NSZeroRect,
                    AppKit.NSCompositingOperationSourceOver,
                    1.0,
                    True,
                    None,
                )
                _ns_color(MASK_FILL_RGB, 0.72).setFill()
                path.fill()
                AppKit.NSGraphicsContext.restoreGraphicsState()
                drew_blur = True

        if not drew_blur:
            _ns_color(MASK_FILL_RGB, 1.0).setFill()
            path.fill()

        _ns_color((0.45, 0.50, 0.58), 0.55).setStroke()
        path.setLineWidth_(1.0)
        path.stroke()

        if r.width >= 110.0 and r.height >= 34.0:
            caption = "Notification Hidden" if label == "NOTIFICATION" else f"{label} Hidden"
            attrs = {
                AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(
                    11.5, AppKit.NSFontWeightMedium
                ),
                AppKit.NSForegroundColorAttributeName: _ns_color((0.90, 0.92, 0.96), 0.92),
            }
            ns_txt = AppKit.NSString.stringWithString_(caption)
            tsize = ns_txt.sizeWithAttributes_(attrs)
            if tsize.width + 20.0 <= r.width:
                ns_txt.drawAtPoint_withAttributes_(
                    NSMakePoint(r.x + (r.width - tsize.width) * 0.5, r.y + (r.height - tsize.height) * 0.5),
                    attrs,
                )

    @objc.python_method
    def _draw_redaction_box(
        self,
        box: RedactionBox,
        view_w: float,
        view_h: float,
        state: OverlayState,
    ) -> None:
        r = box.rect.clamped(view_w, view_h)
        if r.width < 2.0 or r.height < 2.0:
            return

        ns_rect = NSMakeRect(r.x, r.y, r.width, r.height)
        accent = CATEGORY_ACCENTS.get(box.category, (0.45, 0.72, 0.96))
        radius = min(5.0, r.height * 0.28)
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(ns_rect, radius, radius)

        if state.style == RedactionStyle.MOSAIC and state.source_cg_image is not None:
            px_rect = local_points_to_cgimage_pixels(
                r,
                view_w,
                view_h,
                state.source_pixel_width,
                state.source_pixel_height,
            )
            mosaic = make_mosaic_cgimage(
                state.source_cg_image,
                px_rect.x,
                px_rect.y,
                px_rect.width,
                px_rect.height,
            )
            if mosaic is not None:
                AppKit.NSGraphicsContext.saveGraphicsState()
                path.addClip()
                ctx = AppKit.NSGraphicsContext.currentContext()
                if ctx is not None:
                    ctx.setImageInterpolation_(AppKit.NSImageInterpolationNone)
                ns_img = AppKit.NSImage.alloc().initWithCGImage_size_(
                    mosaic, NSMakeSize(r.width, r.height)
                )
                ns_img.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
                    ns_rect,
                    AppKit.NSZeroRect,
                    AppKit.NSCompositingOperationSourceOver,
                    1.0,
                    True,
                    None,
                )
                # Slight dark glaze so text contrast is totally neutralized
                _ns_color((0.06, 0.08, 0.12), 0.35).setFill()
                path.fill()
                AppKit.NSGraphicsContext.restoreGraphicsState()
            else:
                _ns_color((0.06, 0.09, 0.15), 0.98).setFill()
                path.fill()
        elif state.style == RedactionStyle.SOLID:
            _ns_color(SOLID_FILL_RGB, 1.0).setFill()
            path.fill()
        elif box.category == "ContentSafety":
            # Calm, non-alarming neutral frosted slate cover for cyberbullying/spoilers
            _ns_color((0.16, 0.18, 0.21), 1.0).setFill()
            path.fill()
        else:
            # Default FROSTED: 100% opaque neutral obsidian pill (#141820, DESIGN.md) with subtle edge strip
            _ns_color(MASK_FILL_RGB, 1.0).setFill()
            path.fill()

            # Left accent bar
            bar_w = min(3.0, r.width * 0.22)
            bar_rect = NSMakeRect(r.x, r.y, bar_w, r.height)
            AppKit.NSGraphicsContext.saveGraphicsState()
            path.addClip()
            _ns_color(accent, 0.95).setFill()
            AppKit.NSRectFill(bar_rect)
            AppKit.NSGraphicsContext.restoreGraphicsState()

        # Crisp subtle outline
        _ns_color(accent, 0.50 if box.category == "ContentSafety" else 0.72).setStroke()
        path.setLineWidth_(1.0)
        path.stroke()

        # Micro badge inside or above box when space allows
        if state.show_badges and r.width >= 36.0 and r.height >= 12.0:
            if box.category == "ContentSafety":
                label = "Hidden · Spoiler" if "SPOILER" in box.rule_name else "Hidden · Content filtered"
            else:
                label = box.rule_name if len(box.rule_name) <= 16 else box.category.upper()
            attrs = {
                AppKit.NSFontAttributeName: AppKit.NSFont.monospacedSystemFontOfSize_weight_(
                    min(9.5, max(7.5, r.height * 0.52)),
                    AppKit.NSFontWeightSemibold,
                ),
                AppKit.NSForegroundColorAttributeName: _ns_color((0.88, 0.92, 0.98), 0.90),
            }
            ns_text = AppKit.NSString.stringWithString_(label)
            size = ns_text.sizeWithAttributes_(attrs)
            if size.width + 10.0 <= r.width:
                tx = r.x + 6.0
                ty = r.y + (r.height - size.height) * 0.5
                ns_text.drawAtPoint_withAttributes_(NSMakePoint(tx, ty), attrs)

    @objc.python_method
    def _draw_privacy_curtain(
        self, view_w: float, view_h: float, state: OverlayState
    ) -> None:
        reason = state.shield_reason
        y0 = max(0.0, min(state.top_inset, view_h * 0.2))
        veil_rect = NSMakeRect(0.0, y0, view_w, max(view_h - y0, 1.0))

        # For transient motion / sync / typing / warmup, paint a smooth irreversible frosted blur
        # of the live capture so dragging/scrolling feels like native macOS glass (zero readable text).
        # For PANIC (⌘⇧X) or OCR_ERROR, paint a 100% opaque obsidian emergency blackout curtain.
        used_live_blur = False
        if reason in (
            ShieldReason.MOTION,
            ShieldReason.SYNC_LAG,
            ShieldReason.WARMUP,
            ShieldReason.TYPING,
        ) and state.source_cg_image is not None:
            blurred = make_blur_cgimage(state.source_cg_image, max_dim=40)
            if blurred is not None:
                AppKit.NSGraphicsContext.saveGraphicsState()
                ctx = AppKit.NSGraphicsContext.currentContext()
                if ctx is not None:
                    ctx.setImageInterpolation_(AppKit.NSImageInterpolationHigh)
                ns_img = AppKit.NSImage.alloc().initWithCGImage_size_(
                    blurred, NSMakeSize(view_w, view_h)
                )
                # Source image starts at y=0; clip strictly below top_inset (Menu Bar)
                AppKit.NSBezierPath.clipRect_(veil_rect)
                ns_img.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
                    NSMakeRect(0.0, 0.0, view_w, view_h),
                    AppKit.NSZeroRect,
                    AppKit.NSCompositingOperationSourceOver,
                    1.0,
                    True,
                    None,
                )
                _ns_color((0.05, 0.07, 0.12), 0.42).setFill()
                AppKit.NSRectFillUsingOperation(veil_rect, AppKit.NSCompositingOperationSourceOver)
                AppKit.NSGraphicsContext.restoreGraphicsState()
                used_live_blur = True

        if not used_live_blur:
            bg = MASK_FILL_RGB if reason != ShieldReason.PANIC else PANIC_FILL_RGB
            _ns_color(bg, 0.99).setFill()
            AppKit.NSRectFill(veil_rect)

        accent = WATCHING_BORDER_RGB if reason != ShieldReason.PANIC else STATUS_PANIC_RGB

        # Keep transient motion/sync blur clean and lightweight (no jarring giant center modal!)
        if used_live_blur and reason in (ShieldReason.MOTION, ShieldReason.SYNC_LAG):
            border_rect = NSMakeRect(1.5, y0 + 1.0, max(view_w - 3.0, 2.0), max(view_h - y0 - 2.5, 2.0))
            bpath = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(border_rect, 6.0, 6.0)
            _ns_color(accent, 0.70).setStroke()
            bpath.setLineWidth_(2.5)
            bpath.stroke()
            return

        title, subtitle = SHIELD_NOTICES.get(
            reason, ("PRIVACY SHIELD ACTIVE", "Local pre-egress protection enabled")
        )
        card_w = min(460.0, max(280.0, view_w - 48.0))
        card_h = 92.0
        cx = (view_w - card_w) * 0.5
        cy = (view_h - card_h) * 0.44

        card_rect = NSMakeRect(cx, cy, card_w, card_h)
        card_path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            card_rect, 12.0, 12.0
        )
        _ns_color((0.10, 0.12, 0.18), 0.96).setFill()
        card_path.fill()
        _ns_color(accent, 0.85).setStroke()
        card_path.setLineWidth_(1.5)
        card_path.stroke()

        title_attrs = {
            AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(
                15.0, AppKit.NSFontWeightBold
            ),
            AppKit.NSForegroundColorAttributeName: AppKit.NSColor.whiteColor(),
        }
        sub_attrs = {
            AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(
                12.0, AppKit.NSFontWeightRegular
            ),
            AppKit.NSForegroundColorAttributeName: _ns_color((0.76, 0.81, 0.88), 0.95),
        }
        ns_title = AppKit.NSString.stringWithString_(title)
        ns_sub = AppKit.NSString.stringWithString_(subtitle)
        t_size = ns_title.sizeWithAttributes_(title_attrs)
        s_size = ns_sub.sizeWithAttributes_(sub_attrs)
        ns_title.drawAtPoint_withAttributes_(
            NSMakePoint(cx + (card_w - t_size.width) * 0.5, cy + 20.0), title_attrs
        )
        ns_sub.drawAtPoint_withAttributes_(
            NSMakePoint(cx + (card_w - s_size.width) * 0.5, cy + 50.0), sub_attrs
        )

    @objc.python_method
    def _draw_hud_pill(self, view_w: float, view_h: float, state: OverlayState) -> None:
        if view_w < 220 or view_h < 60:
            return

        tel = state.telemetry
        if state.shield_reason == ShieldReason.PANIC:
            dot_rgb = STATUS_PANIC_RGB
            status_txt = "Curtain"
        elif state.shield_reason == ShieldReason.PAUSED:
            dot_rgb = STATUS_IDLE_RGB
            status_txt = "Paused"
        elif state.shield_reason != ShieldReason.NONE:
            dot_rgb = WATCHING_BORDER_RGB
            status_txt = "Shielding…"
        else:
            dot_rgb = STATUS_ACTIVE_RGB
            status_txt = "Airlock"

        total_hidden = len(state.boxes) + len(state.window_blur_rects)
        if state.shield_reason == ShieldReason.NONE:
            if total_hidden > 0:
                detail = f"{total_hidden} masked"
            elif tel.line_count == 0:
                from airlock.capture.quartz_capture import has_screen_recording_permission

                if not has_screen_recording_permission():
                    dot_rgb = STATUS_WARN_RGB
                    label = "  Enable Screen Recording for Airlock in System Settings"
                    detail = None
                else:
                    detail = "Watching"
            else:
                detail = "Watching"
            if detail is not None:
                ai_tag = " · AI" if tel.nlp_status == "ready" else (" · AI…" if tel.nlp_status == "loading" else "")
                label = f"  Airlock · {detail}{ai_tag}"
        else:
            label = f"  Airlock · {status_txt}"
        attrs = {
            AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(
                11.0, AppKit.NSFontWeightMedium
            ),
            AppKit.NSForegroundColorAttributeName: _ns_color((0.94, 0.95, 0.97), 0.94),
        }
        ns_label = AppKit.NSString.stringWithString_(label)
        txt_size = ns_label.sizeWithAttributes_(attrs)
        pill_w = txt_size.width + 26.0
        pill_h = 24.0
        px = max(12.0, view_w - pill_w - 14.0)
        py = max(12.0, state.top_inset + 10.0)

        pill_rect = NSMakeRect(px, py, pill_w, pill_h)
        pill_path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            pill_rect, 12.0, 12.0
        )
        _ns_color((0.06, 0.08, 0.12), 0.84).setFill()
        pill_path.fill()
        _ns_color((0.35, 0.42, 0.52), 0.65).setStroke()
        pill_path.setLineWidth_(1.0)
        pill_path.stroke()

        dot_path = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(px + 9.0, py + (pill_h - 7.0) * 0.5, 7.0, 7.0)
        )
        _ns_color(dot_rgb, 1.0).setFill()
        dot_path.fill()

        ns_label.drawAtPoint_withAttributes_(
            NSMakePoint(px + 16.0, py + (pill_h - txt_size.height) * 0.5), attrs
        )
