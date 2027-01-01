"""Native macOS AppKit Control Panel grounded in DESIGN.md (adaptive vibrancy + SF Symbols)."""

from __future__ import annotations

import subprocess
from typing import Any

import AppKit
import objc
from Foundation import NSMakeRect

from airlock import __version__
from airlock.capture.quartz_capture import (
    has_screen_recording_permission,
    request_screen_recording_permission,
)
from airlock.coords import appkit_to_quartz, get_mac_displays, get_primary_screen_height
from airlock.pipeline.logger import default_log_dir
from airlock.privacy.policy import PROFILES
from airlock.types import PrecisionMode, Rect, RedactionStyle
from airlock.ui_tokens import (
    STATUS_ACTIVE_RGB,
    STATUS_IDLE_RGB,
    STATUS_PANIC_RGB,
    STATUS_WARN_RGB,
    ns_color,
    sf_symbol,
)


def _synthetic_demo_text() -> str:
    w_tfn = (1, 4, 3, 7, 5, 8, 6, 9, 10)
    f8 = "87654321"
    tfn = f"{f8[:3]} {f8[3:6]} {f8[6:8]}{sum(int(d) * w for d, w in zip(f8, w_tfn[:8])) % 11}"
    w_med = (1, 3, 7, 9, 1, 3, 7, 9)
    m8 = "24567891"
    med = f"{m8[:4]} {m8[4:8]}{sum(int(d) * w for d, w in zip(m8, w_med)) % 10} 1"
    openai_tok = "sk-" + "proj-AbCdEf1234567890XyZ987654"
    anth_tok = "sk-" + "ant-api03-XyZ1234567890abcDEF12"
    gh_tok = "ghp_" + "1234567890abcdefghijklmnopqrstuv"
    return (
        "# Airlock Sample Fixture (100% Synthetic)\n\n"
        f"OPENAI_API_KEY={openai_tok}\n"
        f"ANTHROPIC_API_KEY={anth_tok}\n"
        f"GITHUB_TOKEN={gh_tok}\n"
        "DATABASE_URL=postgresql://admin:Sup3rS3cret!@db.internal:5432/prod\n\n"
        "# Safe placeholders (remain readable)\n"
        "TEMPLATE_KEY=YOUR_API_KEY_HERE\n"
        "WEBHOOK_TOKEN=disabled\n\n"
        "# Personal & Financial Identifiers\n"
        "Full Name: Jordan Taylor\n"
        "Contact Email: jordan.taylor@example.com.au\n"
        "Mobile: 0412 345 678\n"
        f"Tax File Number (ATO Mod-11): {tfn}\n"
        f"Medicare Card (Mod-10): {med}\n"
        "Corporate Visa (Luhn valid): 4532 0151 1283 0366\n"
        "Invalid Order ID (non-Luhn, stays readable): 4532 0151 1283 0367\n"
        "BSB: 062-000  |  Bank account number: 1029384756\n"
        "Passport number: E12345678\n"
    )


class _DemoWindowDelegate(AppKit.NSObject):
    """Cleanly stops Demo-pinned overlay when the user closes the Demo window."""

    def initWithPanel_(self, panel):
        self = objc.super(_DemoWindowDelegate, self).init()
        if self is None:
            return None
        self._panel = panel
        return self

    def windowWillClose_(self, _notification):
        self._panel.on_demo_window_closed()


class _PanelActionTarget(AppKit.NSObject):
    """Receives native AppKit control events from AirlockControlPanel."""

    def initWithPanel_(self, panel):
        self = objc.super(_PanelActionTarget, self).init()
        if self is None:
            return None
        self._panel = panel
        return self

    def onOneClickDemo_(self, _sender):
        self._panel.launch_one_click_live_demo()

    def onToggleShield_(self, _sender):
        self._panel.app_delegate.onToggleActive_(None)
        self._panel.refresh()

    def onTogglePanic_(self, _sender):
        self._panel.app_delegate.onTogglePanic_(None)
        self._panel.refresh()

    def onSelectROI_(self, _sender):
        self._panel.window.orderOut_(None)
        self._panel.app_delegate.onSelectROI_(None)

    def onFullScreen_(self, _sender):
        self._panel.app_delegate.activate_single_primary_display()
        self._panel.refresh()

    def onAllDisplays_(self, _sender):
        self._panel.app_delegate.activate_all_displays()
        self._panel.refresh()

    def onStyleSegment_(self, sender):
        styles = [RedactionStyle.FROSTED, RedactionStyle.MOSAIC, RedactionStyle.SOLID]
        idx = int(sender.selectedSegment())
        if 0 <= idx < len(styles):
            self._panel.app_delegate.apply_style_all(styles[idx])
        self._panel.refresh()

    def onPrecisionSegment_(self, sender):
        modes = [PrecisionMode.SPAN, PrecisionMode.LINE]
        idx = int(sender.selectedSegment())
        if 0 <= idx < len(modes):
            self._panel.app_delegate.apply_precision_all(modes[idx])
        self._panel.refresh()

    def onProfileChanged_(self, sender):
        keys = list(PROFILES.keys())
        idx = int(sender.indexOfSelectedItem())
        if 0 <= idx < len(keys):
            self._panel.app_delegate.apply_profile_all(keys[idx])
        self._panel.refresh()

    def onToggleNLP_(self, sender):
        enabled = bool(sender.state() == AppKit.NSControlStateValueOn)
        self._panel.app_delegate.apply_nlp_all(enabled)
        self._panel.refresh()

    def onToggleScrollCurtain_(self, sender):
        enabled = bool(sender.state() == AppKit.NSControlStateValueOn)
        self._panel.app_delegate.apply_motion_shield_all(enabled)
        self._panel.refresh()

    def onToggleWindowShield_(self, sender):
        enabled = bool(sender.state() == AppKit.NSControlStateValueOn)
        self._panel.app_delegate.apply_window_shield_all(enabled)
        self._panel.refresh()

    def onToggleAutoTrigger_(self, sender):
        enabled = bool(sender.state() == AppKit.NSControlStateValueOn)
        self._panel.app_delegate.apply_auto_trigger(enabled)
        self._panel.refresh()

    def onPermissionBtn_(self, _sender):
        if not has_screen_recording_permission():
            request_screen_recording_permission()
            subprocess.Popen(
                [
                    "open",
                    "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
                ]
            )
        self._panel.refresh()

    def onOpenLogs_(self, _sender):
        subprocess.Popen(["open", str(default_log_dir())])

    def onCustomizeRules_(self, _sender):
        self._panel.app_delegate.onShowPolicyEditor_(None)


def _make_label(
    text: str,
    frame,
    *,
    size: float = 12.0,
    weight: Any = None,
    color: Any = None,
    mono: bool = False,
) -> AppKit.NSTextField:
    lbl = AppKit.NSTextField.alloc().initWithFrame_(frame)
    lbl.setStringValue_(text)
    lbl.setBezeled_(False)
    lbl.setDrawsBackground_(False)
    lbl.setEditable_(False)
    lbl.setSelectable_(False)
    w = AppKit.NSFontWeightRegular if weight is None else weight
    if mono:
        font = AppKit.NSFont.monospacedSystemFontOfSize_weight_(size, w)
    else:
        font = AppKit.NSFont.systemFontOfSize_weight_(size, w)
    lbl.setFont_(font)
    lbl.setTextColor_(color if color is not None else AppKit.NSColor.labelColor())
    return lbl


def _make_divider(y: float, width: float, pad: float = 20.0) -> AppKit.NSBox:
    box = AppKit.NSBox.alloc().initWithFrame_(NSMakeRect(pad, y, width - 2 * pad, 1.0))
    box.setBoxType_(AppKit.NSBoxSeparator)
    return box


def _style_button(btn: AppKit.NSButton, title: str, symbol: str | None = None) -> None:
    btn.setTitle_(title)
    btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
    if symbol:
        img = sf_symbol(symbol, title, point_size=12.5)
        if img is not None:
            btn.setImage_(img)
            btn.setImagePosition_(AppKit.NSImageLeading)


class AirlockControlPanel:
    """Compact native macOS utility window adapting automatically to Light & Dark Mode."""

    def __init__(self, app_delegate: Any) -> None:
        self.app_delegate = app_delegate
        self._target = _PanelActionTarget.alloc().initWithPanel_(self)
        self._demo_delegate = _DemoWindowDelegate.alloc().initWithPanel_(self)
        self._demo_window: AppKit.NSWindow | None = None
        self._in_demo_mode: bool = False

        w, h = 388.0, 488.0
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        sf = screen.visibleFrame()
        x = float(sf.origin.x + sf.size.width - w - 32.0)
        y = float(sf.origin.y + (sf.size.height - h) * 0.58)

        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(x, y, w, h),
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskMiniaturizable
            | AppKit.NSWindowStyleMaskFullSizeContentView,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_(f"Airlock {__version__}")
        self.window.setTitleVisibility_(AppKit.NSWindowTitleHidden)
        self.window.setTitlebarAppearsTransparent_(True)
        self.window.setReleasedWhenClosed_(False)

        # Native adaptive macOS vibrancy (follows system Light/Dark Mode — DESIGN.md)
        vfx = AppKit.NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
        vfx.setMaterial_(AppKit.NSVisualEffectMaterialSidebar)
        vfx.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        vfx.setState_(AppKit.NSVisualEffectStateFollowsWindowActiveState)
        vfx.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        self.window.setContentView_(vfx)
        content = vfx

        primary_ink = AppKit.NSColor.labelColor()
        muted_ink = AppKit.NSColor.secondaryLabelColor()

        # Header row (clean status icon + title + compact right-aligned telemetry)
        self._icon_view = AppKit.NSImageView.alloc().initWithFrame_(NSMakeRect(20, h - 54, 24, 24))
        sym = sf_symbol("shield.lefthalf.filled", "Airlock", point_size=18.0)
        if sym is not None:
            self._icon_view.setImage_(sym)
        content.addSubview_(self._icon_view)

        content.addSubview_(
            _make_label("Airlock", NSMakeRect(50, h - 52, 110, 24), size=17.0, weight=AppKit.NSFontWeightSemibold, color=primary_ink)
        )
        self._status_lbl = _make_label(
            "Paused",
            NSMakeRect(156, h - 50, 212, 20),
            size=12.5,
            weight=AppKit.NSFontWeightMedium,
            color=muted_ink,
        )
        self._status_lbl.setAlignment_(AppKit.NSTextAlignmentRight)
        content.addSubview_(self._status_lbl)

        self._telemetry_lbl = _make_label(
            "Local only · 0 KB cloud",
            NSMakeRect(20, h - 76, w - 40, 16),
            size=11.0,
            color=muted_ink,
            mono=True,
        )
        content.addSubview_(self._telemetry_lbl)

        # Conditional permission button (hidden once granted to keep panel uncluttered)
        self._perm_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 108, w - 40, 26))
        _style_button(self._perm_btn, "Grant Screen Recording Permission…", "exclamationmark.triangle.fill")
        self._perm_btn.setTarget_(self._target)
        self._perm_btn.setAction_("onPermissionBtn:")
        content.addSubview_(self._perm_btn)

        # Primary Shield Action
        self._toggle_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 148, w - 40, 34))
        _style_button(self._toggle_btn, "Start Shield (⌘⇧P)", "play.fill")
        self._toggle_btn.setKeyEquivalent_("\r")
        self._toggle_btn.setTarget_(self._target)
        self._toggle_btn.setAction_("onToggleShield:")
        content.addSubview_(self._toggle_btn)

        # Secondary Action Row: Live Demo | Emergency Curtain
        half_w = (w - 48) * 0.5
        demo_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 184, half_w, 28))
        _style_button(demo_btn, "Live Demo", "doc.text.magnifyingglass")
        demo_btn.setTarget_(self._target)
        demo_btn.setAction_("onOneClickDemo:")
        content.addSubview_(demo_btn)

        self._panic_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20 + half_w + 8, h - 184, half_w, 28))
        _style_button(self._panic_btn, "Curtain (⌘⇧X)", "eye.slash.fill")
        self._panic_btn.setTarget_(self._target)
        self._panic_btn.setAction_("onTogglePanic:")
        content.addSubview_(self._panic_btn)

        content.addSubview_(_make_divider(h - 200, w))

        # Capture Scope Row: Full Screen | All Displays | Select Region
        content.addSubview_(
            _make_label("Capture Scope", NSMakeRect(20, h - 224, 140, 16), size=11.5, weight=AppKit.NSFontWeightMedium, color=muted_ink)
        )
        third_w = (w - 52) / 3.0
        full_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 254, third_w, 26))
        _style_button(full_btn, "Main Display", "macwindow")
        full_btn.setTarget_(self._target)
        full_btn.setAction_("onFullScreen:")
        content.addSubview_(full_btn)

        all_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20 + third_w + 6, h - 254, third_w, 26))
        _style_button(all_btn, "All Displays", "rectangle.on.rectangle")
        all_btn.setTarget_(self._target)
        all_btn.setAction_("onAllDisplays:")
        content.addSubview_(all_btn)

        roi_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20 + (third_w + 6) * 2, h - 254, third_w, 26))
        _style_button(roi_btn, "Region…", "rectangle.dashed")
        roi_btn.setTarget_(self._target)
        roi_btn.setAction_("onSelectROI:")
        content.addSubview_(roi_btn)

        # Mask Style & Precision (compact side-by-side labels + segmented controls)
        content.addSubview_(
            _make_label("Mask Style", NSMakeRect(20, h - 282, 120, 16), size=11.5, weight=AppKit.NSFontWeightMedium, color=muted_ink)
        )
        self._style_seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(NSMakeRect(20, h - 310, w - 40, 24))
        self._style_seg.setSegmentCount_(3)
        seg_w = (w - 46) / 3.0
        for i, title in enumerate(("Frosted", "Mosaic", "Solid")):
            self._style_seg.setLabel_forSegment_(title, i)
            self._style_seg.setWidth_forSegment_(seg_w, i)
        self._style_seg.setTarget_(self._target)
        self._style_seg.setAction_("onStyleSegment:")
        content.addSubview_(self._style_seg)

        self._prec_seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(NSMakeRect(20, h - 340, w - 40, 24))
        self._prec_seg.setSegmentCount_(2)
        p_w = (w - 44) / 2.0
        self._prec_seg.setLabel_forSegment_("Word / Span Precision", 0)
        self._prec_seg.setLabel_forSegment_("Full Line", 1)
        self._prec_seg.setWidth_forSegment_(p_w, 0)
        self._prec_seg.setWidth_forSegment_(p_w, 1)
        self._prec_seg.setTarget_(self._target)
        self._prec_seg.setAction_("onPrecisionSegment:")
        content.addSubview_(self._prec_seg)

        content.addSubview_(_make_divider(h - 354, w))

        # Protection Toggles (clean 24pt vertical rhythm)
        self._scroll_chk = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, 108, w - 40, 20))
        self._scroll_chk.setButtonType_(AppKit.NSButtonTypeSwitch)
        self._scroll_chk.setTitle_("Auto-blur while dragging or scrolling")
        self._scroll_chk.setTarget_(self._target)
        self._scroll_chk.setAction_("onToggleScrollCurtain:")
        content.addSubview_(self._scroll_chk)

        self._win_chk = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, 84, w - 40, 20))
        self._win_chk.setButtonType_(AppKit.NSButtonTypeSwitch)
        self._win_chk.setTitle_("Hide pop-up notifications & sensitive apps")
        self._win_chk.setTarget_(self._target)
        self._win_chk.setAction_("onToggleWindowShield:")
        content.addSubview_(self._win_chk)

        self._auto_chk = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, 60, w - 40, 20))
        self._auto_chk.setButtonType_(AppKit.NSButtonTypeSwitch)
        self._auto_chk.setTitle_("Auto-start for Zoom, Teams & ChatGPT")
        self._auto_chk.setTarget_(self._target)
        self._auto_chk.setAction_("onToggleAutoTrigger:")
        content.addSubview_(self._auto_chk)

        self._nlp_chk = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, 36, w - 40, 20))
        self._nlp_chk.setButtonType_(AppKit.NSButtonTypeSwitch)
        self._nlp_chk.setTitle_("Local semantic AI")
        self._nlp_chk.setTarget_(self._target)
        self._nlp_chk.setAction_("onToggleNLP:")
        content.addSubview_(self._nlp_chk)

        # Footer: Profile + Customize Rules + Audit Logs
        self._profile_pop = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            NSMakeRect(18, 6, w - 186, 24), False
        )
        for meta in PROFILES.values():
            self._profile_pop.addItemWithTitle_(meta["display_name"])
        self._profile_pop.setTarget_(self._target)
        self._profile_pop.setAction_("onProfileChanged:")
        content.addSubview_(self._profile_pop)

        rules_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(w - 162, 6, 86, 24))
        _style_button(rules_btn, "Rules…", "slider.horizontal.3")
        rules_btn.setTarget_(self._target)
        rules_btn.setAction_("onCustomizeRules:")
        content.addSubview_(rules_btn)

        logs_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(w - 72, 6, 54, 24))
        _style_button(logs_btn, "Logs", None)
        logs_btn.setTarget_(self._target)
        logs_btn.setAction_("onOpenLogs:")
        content.addSubview_(logs_btn)

        self.refresh()

    def show(self) -> None:
        self.refresh()
        self.window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    def refresh(self) -> None:
        ctrl = self.app_delegate._controller
        priv = self.app_delegate._privacy
        tel = ctrl.telemetry
        total_masked = self.app_delegate.total_active_masked_count()
        n_disp = len(self.app_delegate.all_controllers())

        if ctrl.panic_active:
            self._status_lbl.setStringValue_("Emergency Curtain")
            self._status_lbl.setTextColor_(ns_color(STATUS_PANIC_RGB))
        elif ctrl.active:
            disp_tag = f" · {n_disp} displays" if n_disp > 1 else ""
            self._status_lbl.setStringValue_(f"Active · {total_masked} masked{disp_tag}")
            self._status_lbl.setTextColor_(ns_color(STATUS_ACTIVE_RGB))
        else:
            self._status_lbl.setStringValue_("Paused")
            self._status_lbl.setTextColor_(ns_color(STATUS_IDLE_RGB))

        r = self.app_delegate._overlay.quartz_rect
        nlp_st = priv.semantic_detector.status
        backend = getattr(priv.semantic_detector, "backend_name", "AI")
        ai_lbl = (
            f"{backend} ready"
            if nlp_st == "ready"
            else ("loading AI…" if nlp_st == "loading" else "regex only")
        )
        self._telemetry_lbl.setStringValue_(
            f"{int(r.width)}×{int(r.height)} pt · OCR {tel.ocr_ms:.0f} ms · {ai_lbl}"
        )

        perm_ok = has_screen_recording_permission()
        self._perm_btn.setHidden_(perm_ok)

        if ctrl.active:
            _style_button(self._toggle_btn, "Pause Shield (⌘⇧P)", "pause.fill")
        else:
            _style_button(self._toggle_btn, "Start Shield (⌘⇧P)", "play.fill")

        if ctrl.panic_active:
            _style_button(self._panic_btn, "Resume (⌘⇧X)", "eye.fill")
        else:
            _style_button(self._panic_btn, "Curtain (⌘⇧X)", "eye.slash.fill")

        style_idx = {
            RedactionStyle.FROSTED: 0,
            RedactionStyle.MOSAIC: 1,
            RedactionStyle.SOLID: 2,
        }.get(ctrl.style, 0)
        self._style_seg.setSelectedSegment_(style_idx)

        prec_idx = 0 if priv.precision_mode == PrecisionMode.SPAN else 1
        self._prec_seg.setSelectedSegment_(prec_idx)

        self._scroll_chk.setState_(
            AppKit.NSControlStateValueOn if ctrl.motion_shield_enabled else AppKit.NSControlStateValueOff
        )
        win_on = ctrl.hide_notifications or ctrl.sensitive_app_shield_enabled
        self._win_chk.setState_(
            AppKit.NSControlStateValueOn if win_on else AppKit.NSControlStateValueOff
        )
        self._auto_chk.setState_(
            AppKit.NSControlStateValueOn
            if self.app_delegate._auto_trigger_enabled
            else AppKit.NSControlStateValueOff
        )

        nlp_installed = priv.semantic_detector.installed
        self._nlp_chk.setEnabled_(nlp_installed)
        self._nlp_chk.setState_(
            AppKit.NSControlStateValueOn
            if (nlp_installed and priv.semantic_detector.enabled)
            else AppKit.NSControlStateValueOff
        )
        if not nlp_installed:
            self._nlp_chk.setTitle_("Local semantic AI (not installed)")
        elif nlp_st == "loading":
            self._nlp_chk.setTitle_(f"Local semantic AI ({backend} · loading…)")
        elif nlp_st == "ready":
            self._nlp_chk.setTitle_(f"Local semantic AI ({backend} · active)")
        elif nlp_st == "error":
            self._nlp_chk.setTitle_(f"Local semantic AI ({backend} · error)")
        else:
            self._nlp_chk.setTitle_(f"Local semantic AI ({backend})")

        prof_keys = list(PROFILES.keys())
        cur_prof = priv.settings.get("profile", "developer")
        if cur_prof in prof_keys:
            self._profile_pop.selectItemAtIndex_(prof_keys.index(cur_prof))

    def launch_one_click_live_demo(self) -> None:
        """Open synthetic fixture window on the left, park Control Panel on the right, and mask it."""
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        sf = screen.visibleFrame()
        primary_h = get_primary_screen_height()

        demo_w = min(820.0, float(sf.size.width) - 440.0)
        demo_h = min(560.0, float(sf.size.height) - 80.0)
        demo_x = float(sf.origin.x) + 28.0
        demo_y = float(sf.origin.y + (sf.size.height - demo_h) * 0.55)

        if self._demo_window is None:
            win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(demo_x, demo_y, demo_w, demo_h),
                AppKit.NSWindowStyleMaskTitled
                | AppKit.NSWindowStyleMaskClosable
                | AppKit.NSWindowStyleMaskResizable,
                AppKit.NSBackingStoreBuffered,
                False,
            )
            win.setTitle_("Airlock Sample Fixture (Synthetic Data)")
            win.setReleasedWhenClosed_(False)
            win.setDelegate_(self._demo_delegate)

            scroll = AppKit.NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 0, demo_w, demo_h))
            scroll.setHasVerticalScroller_(True)
            scroll.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)

            tv = AppKit.NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, demo_w, demo_h))
            tv.setEditable_(True)
            tv.setBackgroundColor_(AppKit.NSColor.textBackgroundColor())
            pstyle = AppKit.NSMutableParagraphStyle.alloc().init()
            pstyle.setLineSpacing_(7.0)
            attrs = {
                AppKit.NSFontAttributeName: AppKit.NSFont.monospacedSystemFontOfSize_weight_(
                    14.0, AppKit.NSFontWeightRegular
                ),
                AppKit.NSForegroundColorAttributeName: AppKit.NSColor.textColor(),
                AppKit.NSParagraphStyleAttributeName: pstyle,
            }
            attr_str = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                _synthetic_demo_text(), attrs
            )
            tv.textStorage().setAttributedString_(attr_str)
            tv.setTypingAttributes_(attrs)
            tv.setTextContainerInset_(AppKit.NSMakeSize(22, 20))

            scroll.setDocumentView_(tv)
            win.setContentView_(scroll)
            self._demo_window = win
        else:
            self._demo_window.setFrame_display_(NSMakeRect(demo_x, demo_y, demo_w, demo_h), True)

        self._in_demo_mode = True
        self._demo_window.makeKeyAndOrderFront_(None)

        # Keep Control Panel parked neatly on the right side
        pw = float(self.window.frame().size.width)
        ph = float(self.window.frame().size.height)
        px = float(sf.origin.x + sf.size.width - pw - 24.0)
        py = float(sf.origin.y + (sf.size.height - ph) * 0.55)
        self.window.setFrame_display_(NSMakeRect(px, py, pw, ph), True)
        self.window.orderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

        # Collapse secondary overlays and pin primary overlay strictly onto the Demo Window
        self.app_delegate._clear_secondary_controllers()
        df = self._demo_window.frame()
        demo_appkit = Rect(float(df.origin.x), float(df.origin.y), float(df.size.width), float(df.size.height))
        demo_quartz = appkit_to_quartz(demo_appkit, primary_h)
        self.app_delegate._tracking_display_id = None
        self.app_delegate._all_displays_mode = False
        self.app_delegate._controller.curtain_top_inset = 0.0
        self.app_delegate._controller.set_region(demo_quartz)
        self.app_delegate._controller.set_active(True)
        self.app_delegate._refresh_status_icon()
        self.refresh()

    def on_demo_window_closed(self) -> None:
        """Stop the Demo-pinned overlay cleanly when the user closes the Demo window."""
        if not self._in_demo_mode:
            return
        self._in_demo_mode = False
        self.app_delegate._controller.set_active(False)
        displays = get_mac_displays()
        if displays:
            self.app_delegate._tracking_display_id = displays[0].display_id
            self.app_delegate._controller.set_region(displays[0].quartz_frame)
            self.app_delegate._sync_curtain_inset()
        self.app_delegate._refresh_status_icon()
        self.refresh()
