"""Native macOS AppKit Control Panel window for Airlock (one-click GUI alongside Menu Bar)."""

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
from airlock.coords import get_mac_displays
from airlock.pipeline.logger import default_log_dir
from airlock.privacy.policy import PROFILES
from airlock.types import PrecisionMode, RedactionStyle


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
        "# Airlock Live Test Fixture (100% Synthetic Values)\n\n"
        f"OPENAI_API_KEY={openai_tok}\n"
        f"ANTHROPIC_API_KEY={anth_tok}\n"
        f"GITHUB_TOKEN={gh_tok}\n"
        "DATABASE_URL=postgresql://admin:Sup3rS3cret!@db.internal:5432/prod\n\n"
        "# Safe placeholders (should remain readable)\n"
        "TEMPLATE_KEY=YOUR_API_KEY_HERE\n"
        "WEBHOOK_TOKEN=disabled\n\n"
        "# Australian PII & Checksums\n"
        "Full Name: Alex Mercer\n"
        "Contact Email: alice.mercer@example.com.au\n"
        "Mobile: 0412 345 678\n"
        f"Tax File Number (ATO Mod-11): {tfn}\n"
        f"Medicare Card (Mod-10): {med}\n"
        "Corporate Visa (Luhn valid): 4532 0151 1283 0366\n"
        "Invalid Order ID (non-Luhn, stays readable): 4532 0151 1283 0367\n"
        "BSB: 062-000  |  Account Number: 10293847\n"
    )


class _PanelActionTarget(AppKit.NSObject):
    """Receives native AppKit button & segmented control events from AirlockControlPanel."""

    def initWithPanel_(self, panel):
        self = objc.super(_PanelActionTarget, self).init()
        if self is None:
            return None
        self._panel = panel
        return self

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
        displays = get_mac_displays()
        if displays:
            self._panel.app_delegate._controller.set_region(displays[0].quartz_frame)
            self._panel.app_delegate._tracking_display_id = displays[0].display_id
            self._panel.app_delegate._sync_curtain_inset()
        self._panel.refresh()

    def onStyleSegment_(self, sender):
        styles = [RedactionStyle.FROSTED, RedactionStyle.MOSAIC, RedactionStyle.SOLID]
        idx = int(sender.selectedSegment())
        if 0 <= idx < len(styles):
            self._panel.app_delegate._controller.set_style(styles[idx])
            self._panel.app_delegate._save_current_settings()
        self._panel.refresh()

    def onPrecisionSegment_(self, sender):
        modes = [PrecisionMode.SPAN, PrecisionMode.LINE]
        idx = int(sender.selectedSegment())
        if 0 <= idx < len(modes):
            self._panel.app_delegate._controller.set_precision_mode(modes[idx])
            self._panel.app_delegate._save_current_settings()
        self._panel.refresh()

    def onProfileChanged_(self, sender):
        keys = list(PROFILES.keys())
        idx = int(sender.indexOfSelectedItem())
        if 0 <= idx < len(keys):
            self._panel.app_delegate._privacy.set_profile(keys[idx])
            self._panel.app_delegate._controller.force_rescan()
            self._panel.app_delegate._save_current_settings()
        self._panel.refresh()

    def onOpenDemo_(self, _sender):
        self._panel.open_demo_window()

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


def _make_label(text: str, frame, size: float = 12.0, bold: bool = False, color=None) -> AppKit.NSTextField:
    lbl = AppKit.NSTextField.alloc().initWithFrame_(frame)
    lbl.setStringValue_(text)
    lbl.setBezeled_(False)
    lbl.setDrawsBackground_(False)
    lbl.setEditable_(False)
    lbl.setSelectable_(False)
    font = (
        AppKit.NSFont.systemFontOfSize_weight_(size, AppKit.NSFontWeightBold)
        if bold
        else AppKit.NSFont.systemFontOfSize_(size)
    )
    lbl.setFont_(font)
    if color is not None:
        lbl.setTextColor_(color)
    return lbl


class AirlockControlPanel:
    """Clean, native macOS Control Center window shown when launching Airlock.app."""

    def __init__(self, app_delegate: Any) -> None:
        self.app_delegate = app_delegate
        self._target = _PanelActionTarget.alloc().initWithPanel_(self)
        self._demo_window: AppKit.NSWindow | None = None

        w, h = 400.0, 470.0
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        sf = screen.visibleFrame()
        x = float(sf.origin.x + (sf.size.width - w) * 0.5)
        y = float(sf.origin.y + (sf.size.height - h) * 0.55)

        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(x, y, w, h),
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskMiniaturizable,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_(f"Airlock v{__version__}")
        self.window.setReleasedWhenClosed_(False)
        self.window.setAppearance_(
            AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
        )
        self.window.setBackgroundColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.07, 0.09, 0.14, 1.0)
        )

        content = self.window.contentView()
        white = AppKit.NSColor.whiteColor()
        muted = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.68, 0.74, 0.82, 1.0)

        # Header
        content.addSubview_(_make_label("Airlock", NSMakeRect(22, h - 46, 200, 28), size=20.0, bold=True, color=white))
        content.addSubview_(
            _make_label(
                "Zero-Cloud Pre-Egress macOS Privacy Shield",
                NSMakeRect(22, h - 66, 356, 18),
                size=11.5,
                color=muted,
            )
        )

        # Live Status Box
        self._status_lbl = _make_label("○ PAUSED · 0% OCR CPU", NSMakeRect(22, h - 104, 356, 22), size=13.5, bold=True, color=white)
        content.addSubview_(self._status_lbl)

        self._telemetry_lbl = _make_label("0 KB cloud · Apple Vision local", NSMakeRect(22, h - 124, 356, 18), size=11.0, color=muted)
        content.addSubview_(self._telemetry_lbl)

        # Screen Recording Permission Row
        self._perm_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 160, 360, 28))
        self._perm_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
        self._perm_btn.setTarget_(self._target)
        self._perm_btn.setAction_("onPermissionBtn:")
        content.addSubview_(self._perm_btn)

        # Primary Start/Pause & Panic Buttons
        self._toggle_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 208, 360, 36))
        self._toggle_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
        self._toggle_btn.setKeyEquivalent_("\r")
        self._toggle_btn.setTarget_(self._target)
        self._toggle_btn.setAction_("onToggleShield:")
        content.addSubview_(self._toggle_btn)

        self._panic_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 248, 360, 32))
        self._panic_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
        self._panic_btn.setTarget_(self._target)
        self._panic_btn.setAction_("onTogglePanic:")
        content.addSubview_(self._panic_btn)

        # Scope buttons (Full Screen vs Drag ROI)
        full_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(20, h - 286, 175, 28))
        full_btn.setTitle_("Full Primary Screen")
        full_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
        full_btn.setTarget_(self._target)
        full_btn.setAction_("onFullScreen:")
        content.addSubview_(full_btn)

        roi_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(205, h - 286, 175, 28))
        roi_btn.setTitle_("Drag Select Region…")
        roi_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
        roi_btn.setTarget_(self._target)
        roi_btn.setAction_("onSelectROI:")
        content.addSubview_(roi_btn)

        # Mask Style selector
        content.addSubview_(_make_label("Mask Style", NSMakeRect(22, h - 318, 120, 18), size=11.5, bold=True, color=muted))
        self._style_seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(NSMakeRect(20, h - 346, 360, 26))
        self._style_seg.setSegmentCount_(3)
        for i, title in enumerate(("Frosted Pill", "Irreversible Mosaic", "Solid Black")):
            self._style_seg.setLabel_forSegment_(title, i)
            self._style_seg.setWidth_forSegment_(118.0, i)
        self._style_seg.setTarget_(self._target)
        self._style_seg.setAction_("onStyleSegment:")
        content.addSubview_(self._style_seg)

        # Precision selector
        content.addSubview_(_make_label("Precision", NSMakeRect(22, h - 376, 120, 18), size=11.5, bold=True, color=muted))
        self._prec_seg = AppKit.NSSegmentedControl.alloc().initWithFrame_(NSMakeRect(20, h - 404, 360, 26))
        self._prec_seg.setSegmentCount_(2)
        self._prec_seg.setLabel_forSegment_("Word / Span Precision", 0)
        self._prec_seg.setLabel_forSegment_("Full Line", 1)
        self._prec_seg.setWidth_forSegment_(178.0, 0)
        self._prec_seg.setWidth_forSegment_(178.0, 1)
        self._prec_seg.setTarget_(self._target)
        self._prec_seg.setAction_("onPrecisionSegment:")
        content.addSubview_(self._prec_seg)

        # Profile popup + Demo + Logs footer
        self._profile_pop = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            NSMakeRect(20, 18, 178, 26), False
        )
        for meta in PROFILES.values():
            self._profile_pop.addItemWithTitle_(meta["display_name"])
        self._profile_pop.setTarget_(self._target)
        self._profile_pop.setAction_("onProfileChanged:")
        content.addSubview_(self._profile_pop)

        demo_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(204, 18, 108, 26))
        demo_btn.setTitle_("Try Demo Text")
        demo_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
        demo_btn.setTarget_(self._target)
        demo_btn.setAction_("onOpenDemo:")
        content.addSubview_(demo_btn)

        logs_btn = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(318, 18, 62, 26))
        logs_btn.setTitle_("Logs")
        logs_btn.setBezelStyle_(AppKit.NSBezelStyleRounded)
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

        if ctrl.panic_active:
            self._status_lbl.setStringValue_("● EMERGENCY CURTAIN ACTIVE (⌘⇧X)")
            self._status_lbl.setTextColor_(
                AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.98, 0.36, 0.42, 1.0)
            )
        elif ctrl.active:
            self._status_lbl.setStringValue_(f"● SHIELD ACTIVE · {tel.active_box_count} spans masked")
            self._status_lbl.setTextColor_(
                AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.28, 0.88, 0.56, 1.0)
            )
        else:
            self._status_lbl.setStringValue_("○ PAUSED · Press Start or ⌘⇧P")
            self._status_lbl.setTextColor_(
                AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.78, 0.83, 0.90, 1.0)
            )

        self._telemetry_lbl.setStringValue_(
            f"OCR {tel.ocr_ms:.0f} ms · {tel.capture_backend} · 0 KB cloud"
        )

        perm_ok = has_screen_recording_permission()
        if perm_ok:
            self._perm_btn.setTitle_("✓ Screen Recording Permission Granted")
            self._perm_btn.setEnabled_(False)
        else:
            self._perm_btn.setTitle_("⚠ Grant Screen Recording Permission (Click Here)…")
            self._perm_btn.setEnabled_(True)

        self._toggle_btn.setTitle_(
            "Pause Airlock Shield (⌘⇧P)" if ctrl.active else "▶ Start Airlock Shield (⌘⇧P)"
        )
        self._panic_btn.setTitle_(
            "Disable Emergency Curtain (⌘⇧X)"
            if ctrl.panic_active
            else "Emergency Privacy Curtain (⌘⇧X)"
        )

        style_idx = {
            RedactionStyle.FROSTED: 0,
            RedactionStyle.MOSAIC: 1,
            RedactionStyle.SOLID: 2,
        }.get(ctrl.style, 0)
        self._style_seg.setSelectedSegment_(style_idx)

        prec_idx = 0 if priv.precision_mode == PrecisionMode.SPAN else 1
        self._prec_seg.setSelectedSegment_(prec_idx)

        prof_keys = list(PROFILES.keys())
        cur_prof = priv.settings.get("profile", "developer")
        if cur_prof in prof_keys:
            self._profile_pop.selectItemAtIndex_(prof_keys.index(cur_prof))

    def open_demo_window(self) -> None:
        if self._demo_window is None:
            win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(120, 160, 760, 500),
                AppKit.NSWindowStyleMaskTitled
                | AppKit.NSWindowStyleMaskClosable
                | AppKit.NSWindowStyleMaskResizable,
                AppKit.NSBackingStoreBuffered,
                False,
            )
            win.setTitle_("Airlock — Synthetic Test Fixture (100% Fake Data)")
            win.setReleasedWhenClosed_(False)

            scroll = AppKit.NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 0, 760, 500))
            scroll.setHasVerticalScroller_(True)
            scroll.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)

            tv = AppKit.NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, 760, 500))
            tv.setEditable_(True)
            tv.setBackgroundColor_(
                AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.06, 0.08, 0.13, 1.0)
            )
            tv.setTextColor_(
                AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.90, 0.94, 0.98, 1.0)
            )
            tv.setFont_(
                AppKit.NSFont.monospacedSystemFontOfSize_weight_(15.0, AppKit.NSFontWeightRegular)
            )
            tv.setTextContainerInset_(AppKit.NSMakeSize(20, 18))
            tv.setString_(_synthetic_demo_text())

            scroll.setDocumentView_(tv)
            win.setContentView_(scroll)
            self._demo_window = win

        self._demo_window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
