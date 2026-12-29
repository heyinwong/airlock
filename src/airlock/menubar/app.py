"""Native macOS Menu Bar app (AppKit NSStatusBar + Carbon Panic Hotkey + Click-Through Overlay)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import AppKit
import objc
from Foundation import NSTimer

from airlock.capture.quartz_capture import (
    has_screen_recording_permission,
    request_screen_recording_permission,
)
from airlock.coords import get_mac_displays
from airlock.input.hotkey import CarbonHotkeyManager, MOD_CMD, MOD_SHIFT
from airlock.menubar.control_panel import AirlockControlPanel
from airlock.menubar.roi_selector import NativeROISelector
from airlock.overlay.window import ClickThroughOverlayWindow
from airlock.pipeline.controller import ShieldController
from airlock.pipeline.logger import default_log_dir
from airlock.privacy.engine import PrivacyEngine
from airlock.privacy.policy import CATEGORY_REGISTRY, PROFILES, save_settings
from airlock.types import PrecisionMode, Rect, RedactionStyle, ShieldReason


def _default_settings_path() -> Path:
    d = Path.home() / ".airlock"
    d.mkdir(parents=True, exist_ok=True)
    return d / "settings.json"


def _symbol_image(name: str, accessibility: str) -> AppKit.NSImage | None:
    try:
        img = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            name, accessibility
        )
        if img is not None:
            img.setTemplate_(True)
        return img
    except Exception:
        return None


class AirlockMenuBarApp(AppKit.NSObject):
    """AppKit delegate driving the macOS Menu Bar UI, hotkeys, and 20 Hz overlay tick."""

    def initWithOptions_(self, options: dict):
        self = objc.super(AirlockMenuBarApp, self).init()
        if self is None:
            return None

        self._options = options or {}
        self._settings_path = Path(self._options.get("settings_path") or _default_settings_path())
        profile = self._options.get("profile", "developer")

        self._overlay = ClickThroughOverlayWindow()
        self._privacy = PrivacyEngine(
            settings_path=str(self._settings_path),
            custom_rules_path=self._options.get("custom_rules_path"),
            profile=profile,
        )
        if self._options.get("style"):
            self._privacy.settings["redaction_style"] = self._options["style"]
        if self._options.get("precision"):
            self._privacy.settings["precision_mode"] = self._options["precision"]
        if self._options.get("enable_nlp"):
            self._privacy.set_nlp_enabled(True)

        self._controller = ShieldController(
            overlay=self._overlay,
            privacy_engine=self._privacy,
            ignored_bundle_ids=set(self._privacy.settings.get("ignored_bundle_ids", [])),
        )
        self._hotkeys = CarbonHotkeyManager()
        self._roi_selector: NativeROISelector | None = None
        self._status_item = None
        self._menu = None
        self._timer = None
        self._status_line_item = None
        self._toggle_item = None
        self._panic_item = None
        self._last_icon_state = None
        self._control_panel: AirlockControlPanel | None = None
        self._tick_counter: int = 0
        self._tracking_display_id: int | None = self._detect_current_display_id()
        self._sync_curtain_inset()
        return self

    @objc.python_method
    def _save_current_settings(self) -> None:
        self._privacy.settings["ignored_bundle_ids"] = sorted(self._controller.ignored_bundle_ids)
        save_settings(self._privacy.settings, self._settings_path)

    @objc.python_method
    def _detect_current_display_id(self) -> int | None:
        for disp in get_mac_displays():
            if disp.quartz_frame == self._overlay.quartz_rect:
                return disp.display_id
        return None

    @objc.python_method
    def _sync_curtain_inset(self) -> None:
        # Leave macOS Menu Bar clear when overlay starts at the top of a display
        if self._tracking_display_id is not None:
            try:
                screen = AppKit.NSScreen.mainScreen()
                if screen is not None:
                    sf = screen.frame()
                    vf = screen.visibleFrame()
                    mb_h = max(0.0, float((sf.origin.y + sf.size.height) - (vf.origin.y + vf.size.height)))
                    self._controller.curtain_top_inset = mb_h
                    return
            except Exception:
                pass
        self._controller.curtain_top_inset = 0.0

    def applicationDidFinishLaunching_(self, _notification):
        self._setup_status_bar()
        self._register_hotkeys()
        AppKit.NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self,
            "onScreenParametersChanged:",
            AppKit.NSApplicationDidChangeScreenParametersNotification,
            None,
        )

        # 30 Hz lightweight UI timer (~33 ms motion reaction time before secrets slip out)
        self._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.033,
            self,
            "onTickTimer:",
            None,
            True,
        )

        if self._options.get("start_active", False):
            self._controller.set_active(True)
        self._refresh_status_icon()

        # Always show the sleek native Control Panel on desktop launch so the user gets
        # immediate visual confirmation even on notched MacBook Menu Bars.
        if self._options.get("show_control_panel", True):
            self._ensure_control_panel().show()

        if self._options.get("prompt_permissions_on_launch", False) and not has_screen_recording_permission():
            request_screen_recording_permission()

    def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _has_visible):
        self._ensure_control_panel().show()
        return True

    @objc.python_method
    def _ensure_control_panel(self) -> AirlockControlPanel:
        if self._control_panel is None:
            self._control_panel = AirlockControlPanel(self)
        return self._control_panel

    def onScreenParametersChanged_(self, _notification):
        """Auto-realign full-screen overlay when external monitors are plugged/unplugged or scaled."""
        if self._tracking_display_id is None:
            return
        displays = get_mac_displays()
        if not displays:
            return
        target = next((d for d in displays if d.display_id == self._tracking_display_id), displays[0])
        self._tracking_display_id = target.display_id
        self._controller.set_region(target.quartz_frame)
        self._sync_curtain_inset()

    def applicationWillTerminate_(self, _notification):
        AppKit.NSNotificationCenter.defaultCenter().removeObserver_(self)
        if self._timer is not None:
            self._timer.invalidate()
        self._hotkeys.unregister_all()
        self._controller.stop()
        self._privacy.settings["ignored_bundle_ids"] = sorted(self._controller.ignored_bundle_ids)
        save_settings(self._privacy.settings, self._settings_path)

    @objc.python_method
    def _register_hotkeys(self) -> None:
        # ⌘⇧X — Instant Emergency Privacy Curtain
        self._hotkeys.register("x", MOD_CMD | MOD_SHIFT, self._handle_panic_hotkey)
        # ⌘⇧P — Toggle Shield Pause / Active
        self._hotkeys.register("p", MOD_CMD | MOD_SHIFT, self._handle_toggle_hotkey)

    @objc.python_method
    def _handle_panic_hotkey(self) -> None:
        self._controller.toggle_panic()
        self._refresh_status_icon()

    @objc.python_method
    def _handle_toggle_hotkey(self) -> None:
        self._controller.toggle_active()
        self._refresh_status_icon()

    @objc.python_method
    def _setup_status_bar(self) -> None:
        bar = AppKit.NSStatusBar.systemStatusBar()
        self._status_item = bar.statusItemWithLength_(AppKit.NSVariableStatusItemLength)
        self._menu = AppKit.NSMenu.alloc().initWithTitle_("Airlock")
        self._menu.setDelegate_(self)
        self._status_item.setMenu_(self._menu)
        self._rebuild_menu()

    @objc.python_method
    def _refresh_status_icon(self) -> None:
        if self._status_item is None:
            return
        btn = self._status_item.button()
        if btn is None:
            return

        tel = self._controller.telemetry
        if self._controller.panic_active:
            state_key = ("panic", 0)
            symbol, title = "eye.slash.fill", " PANIC"
        elif self._controller.active:
            state_key = ("active", tel.active_box_count)
            symbol = "shield.lefthalf.filled"
            title = f" {tel.active_box_count}" if tel.active_box_count > 0 else ""
        else:
            state_key = ("paused", 0)
            symbol, title = "shield.slash", ""

        if state_key == self._last_icon_state:
            return
        self._last_icon_state = state_key

        img = _symbol_image(symbol, "Airlock")
        if img is not None:
            btn.setImage_(img)
            btn.setTitle_(title)
        else:
            btn.setTitle_("AL!" if self._controller.panic_active else ("AL" if self._controller.active else "al"))

    def onTickTimer_(self, _timer):
        self._controller.tick_ui()
        self._refresh_status_icon()
        self._tick_counter += 1
        if self._control_panel is not None and self._control_panel.window.isVisible() and self._tick_counter % 8 == 0:
            self._control_panel.refresh()

    def menuWillOpen_(self, _menu):
        self._rebuild_menu()

    @objc.python_method
    def _add_item(self, menu, title: str, action: str | None = None, key: str = "", represented=None, checked: bool = False, enabled: bool = True):
        item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            title, action, key
        )
        if action is not None:
            item.setTarget_(self)
        if represented is not None:
            item.setRepresentedObject_(represented)
        if checked:
            item.setState_(AppKit.NSControlStateValueOn)
        item.setEnabled_(enabled)
        menu.addItem_(item)
        return item

    @objc.python_method
    def _rebuild_menu(self) -> None:
        menu = self._menu
        menu.removeAllItems()
        tel = self._controller.telemetry
        perm_ok = has_screen_recording_permission()

        # Header & Live Status
        self._add_item(menu, "Airlock · Pre-Egress Local Shield", enabled=False)
        if self._controller.panic_active:
            status_str = "Status: PANIC CURTAIN ACTIVE (⌘⇧X)"
        elif self._controller.active:
            status_str = (
                f"Status: Active · {tel.active_box_count} spans · "
                f"OCR {tel.ocr_ms:.0f}ms · 0 KB cloud"
            )
        else:
            status_str = "Status: Paused (0% OCR CPU)"
        self._add_item(menu, status_str, enabled=False)
        if not perm_ok:
            self._add_item(
                menu,
                "⚠ Screen Recording permission needed (click below)",
                action="onCheckPermissions:",
            )
        menu.addItem_(AppKit.NSMenuItem.separatorItem())

        # Primary Controls
        self._add_item(menu, "Open Control Panel…", action="onShowControlPanel:")
        toggle_title = "Pause Shield (⌘⇧P)" if self._controller.active else "Start Shield (⌘⇧P)"
        self._add_item(menu, toggle_title, action="onToggleActive:")
        panic_title = (
            "Disable Emergency Curtain (⌘⇧X)"
            if self._controller.panic_active
            else "Emergency Privacy Curtain (⌘⇧X)"
        )
        self._add_item(menu, panic_title, action="onTogglePanic:")
        menu.addItem_(AppKit.NSMenuItem.separatorItem())

        # Scope Submenu
        scope_menu = AppKit.NSMenu.alloc().initWithTitle_("Capture Scope")
        self._add_item(scope_menu, "Select Region (Drag ROI)…", action="onSelectROI:")
        scope_menu.addItem_(AppKit.NSMenuItem.separatorItem())
        for idx, disp in enumerate(get_mac_displays()):
            label = f"Display {idx + 1} ({int(disp.quartz_frame.width)}×{int(disp.quartz_frame.height)})"
            if disp.is_primary:
                label += " · Primary"
            is_cur = self._overlay.quartz_rect == disp.quartz_frame
            self._add_item(
                scope_menu,
                label,
                action="onSelectDisplay:",
                represented=disp.quartz_frame,
                checked=is_cur,
            )
        scope_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Capture Scope", None, "")
        scope_item.setSubmenu_(scope_menu)
        menu.addItem_(scope_item)

        # Redaction Style Submenu
        style_menu = AppKit.NSMenu.alloc().initWithTitle_("Redaction Style")
        for st, label in (
            (RedactionStyle.FROSTED, "Frosted Glass Pill (Default)"),
            (RedactionStyle.MOSAIC, "Irreversible Pixel Mosaic"),
            (RedactionStyle.SOLID, "Solid Blackout"),
        ):
            self._add_item(
                style_menu,
                label,
                action="onSelectStyle:",
                represented=st.value,
                checked=(self._controller.style == st),
            )
        style_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Redaction Style", None, "")
        style_item.setSubmenu_(style_menu)
        menu.addItem_(style_item)

        # Precision Mode Submenu
        prec_menu = AppKit.NSMenu.alloc().initWithTitle_("Precision Mode")
        for pm, label in (
            (PrecisionMode.SPAN, "Word / Span Precision (Apple Vision)"),
            (PrecisionMode.LINE, "Full Line Redaction"),
        ):
            self._add_item(
                prec_menu,
                label,
                action="onSelectPrecision:",
                represented=pm.value,
                checked=(self._privacy.precision_mode == pm),
            )
        prec_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Precision Mode", None, "")
        prec_item.setSubmenu_(prec_menu)
        menu.addItem_(prec_item)

        # Privacy Profile Submenu
        prof_menu = AppKit.NSMenu.alloc().initWithTitle_("Privacy Profile")
        cur_prof = self._privacy.settings.get("profile", "developer")
        for key, meta in PROFILES.items():
            self._add_item(
                prof_menu,
                meta["display_name"],
                action="onSelectProfile:",
                represented=key,
                checked=(cur_prof == key),
            )
        prof_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Privacy Profile", None, "")
        prof_item.setSubmenu_(prof_menu)
        menu.addItem_(prof_item)

        # Categories Submenu
        cat_menu = AppKit.NSMenu.alloc().initWithTitle_("Categories & NLP")
        for cat in CATEGORY_REGISTRY:
            self._add_item(
                cat_menu,
                cat,
                action="onToggleCategory:",
                represented=cat,
                checked=self._privacy.enabled_categories.get(cat, False),
            )
        cat_menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self._add_item(
            cat_menu,
            "GLiNER2 Contextual NLP (Optional .[nlp])",
            action="onToggleNLP:",
            checked=self._privacy.semantic_detector.enabled,
        )
        cat_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Categories & NLP", None, "")
        cat_item.setSubmenu_(cat_menu)
        menu.addItem_(cat_item)

        # Fail-Closed & HUD Submenu
        opt_menu = AppKit.NSMenu.alloc().initWithTitle_("Shield Options")
        self._add_item(
            opt_menu,
            "Fail-Closed on Scroll / Scene Change",
            action="onToggleMotionShield:",
            checked=self._controller.motion_shield_enabled,
        )
        self._add_item(
            opt_menu,
            "Fail-Closed While Typing",
            action="onToggleTypingShield:",
            checked=self._controller.typing_shield_enabled,
        )
        self._add_item(
            opt_menu,
            "Show Category/Rule Micro-Badges",
            action="onToggleBadges:",
            checked=self._controller.show_badges,
        )
        self._add_item(
            opt_menu,
            "Show Minimal HUD Status Pill",
            action="onToggleHUD:",
            checked=self._controller.show_hud,
        )
        opt_menu.addItem_(AppKit.NSMenuItem.separatorItem())
        front_app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if front_app and front_app.bundleIdentifier():
            bid = str(front_app.bundleIdentifier())
            app_name = str(front_app.localizedName() or bid)
            is_ignored = bid in self._controller.ignored_bundle_ids
            self._add_item(
                opt_menu,
                f"Pause While Using {app_name}",
                action="onToggleIgnoreApp:",
                represented=bid,
                checked=is_ignored,
            )
        if self._controller.ignored_bundle_ids:
            self._add_item(
                opt_menu,
                f"Clear Ignored Apps ({len(self._controller.ignored_bundle_ids)})",
                action="onClearIgnoredApps:",
            )
        opt_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Shield Options", None, "")
        opt_item.setSubmenu_(opt_menu)
        menu.addItem_(opt_item)

        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self._add_item(menu, "Check macOS Permissions…", action="onCheckPermissions:")
        self._add_item(menu, "Open Sanitized Audit Logs", action="onOpenLogs:")
        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self._add_item(menu, "Quit Airlock", action="onQuit:", key="q")

    # ---- Menu Actions ----
    def onShowControlPanel_(self, _sender):
        self._ensure_control_panel().show()

    def onToggleActive_(self, _sender):
        self._controller.toggle_active()
        self._refresh_status_icon()
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onTogglePanic_(self, _sender):
        self._controller.toggle_panic()
        self._refresh_status_icon()
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onSelectDisplay_(self, sender):
        rect = sender.representedObject()
        if isinstance(rect, Rect):
            self._controller.set_region(rect)
            self._tracking_display_id = self._detect_current_display_id()
            self._sync_curtain_inset()

    def onSelectROI_(self, _sender):
        self._overlay.hide()

        def on_done(selected: Rect | None) -> None:
            if selected is not None:
                self._tracking_display_id = None
                self._controller.set_region(selected)
                self._sync_curtain_inset()
                # Selecting a region immediately activates shielding so the user sees results right away
                self._controller.set_active(True)
            elif self._controller.active:
                self._overlay.show()
                self._controller.tick_ui()
            if self._control_panel is not None:
                self._control_panel.show()
            self._refresh_status_icon()

        self._roi_selector = NativeROISelector(on_selected=on_done)
        self._roi_selector.open()

    def onSelectStyle_(self, sender):
        self._controller.set_style(RedactionStyle(str(sender.representedObject())))
        save_settings(self._privacy.settings, self._settings_path)

    def onSelectPrecision_(self, sender):
        self._controller.set_precision_mode(PrecisionMode(str(sender.representedObject())))
        save_settings(self._privacy.settings, self._settings_path)

    def onSelectProfile_(self, sender):
        self._privacy.set_profile(str(sender.representedObject()))
        self._controller.force_rescan()
        save_settings(self._privacy.settings, self._settings_path)

    def onToggleCategory_(self, sender):
        cat = str(sender.representedObject())
        cur = self._privacy.enabled_categories.get(cat, False)
        self._privacy.set_category_enabled(cat, not cur)
        self._controller.force_rescan()
        save_settings(self._privacy.settings, self._settings_path)

    def onToggleNLP_(self, _sender):
        self._controller.set_nlp_enabled(not self._privacy.semantic_detector.enabled)
        save_settings(self._privacy.settings, self._settings_path)
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onToggleMotionShield_(self, _sender):
        self._controller.motion_shield_enabled = not self._controller.motion_shield_enabled
        self._privacy.settings["motion_shield_enabled"] = self._controller.motion_shield_enabled
        save_settings(self._privacy.settings, self._settings_path)
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onToggleTypingShield_(self, _sender):
        self._controller.set_typing_shield(not self._controller.typing_shield_enabled)

    def onToggleBadges_(self, _sender):
        self._controller.show_badges = not self._controller.show_badges
        self._privacy.settings["show_badges"] = self._controller.show_badges

    def onToggleHUD_(self, _sender):
        self._controller.show_hud = not self._controller.show_hud
        self._privacy.settings["show_hud"] = self._controller.show_hud

    def onToggleIgnoreApp_(self, sender):
        bid = str(sender.representedObject() or "")
        if not bid:
            return
        if bid in self._controller.ignored_bundle_ids:
            self._controller.ignored_bundle_ids.discard(bid)
        else:
            self._controller.ignored_bundle_ids.add(bid)
        self._privacy.settings["ignored_bundle_ids"] = sorted(self._controller.ignored_bundle_ids)
        save_settings(self._privacy.settings, self._settings_path)

    def onClearIgnoredApps_(self, _sender):
        self._controller.ignored_bundle_ids.clear()
        self._privacy.settings["ignored_bundle_ids"] = []
        save_settings(self._privacy.settings, self._settings_path)

    def onCheckPermissions_(self, _sender):
        granted = has_screen_recording_permission()
        if not granted:
            request_screen_recording_permission()
            subprocess.Popen(
                [
                    "open",
                    "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
                ]
            )
            return

        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_("Airlock Permissions OK")
        alert.setInformativeText_(
            "Screen Recording permission is granted.\n"
            "Global Panic Hotkey (⌘⇧X) uses Carbon HIToolbox and requires no Accessibility permission."
        )
        alert.runModal()

    def onOpenLogs_(self, _sender):
        log_dir = default_log_dir()
        subprocess.Popen(["open", str(log_dir)])

    def onQuit_(self, _sender):
        AppKit.NSApplication.sharedApplication().terminate_(None)


def run_menubar_app(**options) -> None:
    """Launch the Airlock native macOS app (Control Panel + Menu Bar)."""
    app = AppKit.NSApplication.sharedApplication()
    policy = (
        AppKit.NSApplicationActivationPolicyRegular
        if options.get("show_in_dock", True)
        else AppKit.NSApplicationActivationPolicyAccessory
    )
    app.setActivationPolicy_(policy)
    delegate = AirlockMenuBarApp.alloc().initWithOptions_(options)
    app.setDelegate_(delegate)
    app.run()
