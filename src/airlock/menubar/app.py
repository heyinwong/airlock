"""Native macOS Menu Bar app (AppKit NSStatusBar + Multi-Display + Auto-Trigger + Hotkeys)."""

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
from airlock.capture.window_tracker import DEFAULT_AUTOTRIGGER_BUNDLES, DEFAULT_SENSITIVE_APPS
from airlock.coords import get_mac_displays
from airlock.input.hotkey import CarbonHotkeyManager, MOD_CMD, MOD_SHIFT
from airlock.menubar.control_panel import AirlockControlPanel
from airlock.menubar.policy_editor import AirlockPolicyEditor
from airlock.menubar.roi_selector import NativeROISelector
from airlock.overlay.window import ClickThroughOverlayWindow
from airlock.pipeline.controller import ShieldController
from airlock.pipeline.logger import default_log_dir
from airlock.privacy.engine import PrivacyEngine
from airlock.privacy.policy import CATEGORY_REGISTRY, PROFILES, save_settings
from airlock.types import PrecisionMode, Rect, RedactionStyle
from airlock.ui_tokens import sf_symbol


def _default_settings_path() -> Path:
    d = Path.home() / ".airlock"
    d.mkdir(parents=True, exist_ok=True)
    return d / "settings.json"


class AirlockMenuBarApp(AppKit.NSObject):
    """AppKit delegate driving Menu Bar UI, multi-display overlays, hotkeys, and 30 Hz tick."""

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
            semantic_backend=self._options.get("nlp_backend"),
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
        self._secondary_overlays: list[ClickThroughOverlayWindow] = []
        self._secondary_controllers: list[ShieldController] = []
        self._all_displays_mode: bool = False

        self._auto_trigger_enabled: bool = bool(
            self._privacy.settings.get("auto_trigger_enabled", True)
        )
        self._auto_trigger_bundles: set[str] = set(
            self._privacy.settings.get("auto_trigger_bundle_ids", DEFAULT_AUTOTRIGGER_BUNDLES)
        )

        self._hotkeys = CarbonHotkeyManager()
        self._roi_selector: NativeROISelector | None = None
        self._status_item = None
        self._menu = None
        self._timer = None
        self._last_icon_state = None
        self._control_panel: AirlockControlPanel | None = None
        self._policy_editor: AirlockPolicyEditor | None = None
        self._tick_counter: int = 0
        self._tracking_display_id: int | None = self._detect_current_display_id()
        self._sync_curtain_inset()
        return self

    # ---- Multi-Display Helpers ----
    @objc.python_method
    def all_controllers(self) -> list[ShieldController]:
        return [self._controller, *self._secondary_controllers]

    @objc.python_method
    def total_active_masked_count(self) -> int:
        return sum(c.telemetry.active_box_count for c in self.all_controllers())

    @objc.python_method
    def _clear_secondary_controllers(self) -> None:
        for c in self._secondary_controllers:
            c.stop()
        for ov in self._secondary_overlays:
            ov.close()
        self._secondary_controllers.clear()
        self._secondary_overlays.clear()

    @objc.python_method
    def _sync_controller_settings(self, target: ShieldController) -> None:
        src = self._controller
        target.style = src.style
        target.motion_shield_enabled = src.motion_shield_enabled
        target.hide_notifications = src.hide_notifications
        target.sensitive_app_shield_enabled = src.sensitive_app_shield_enabled
        target.sensitive_app_names = set(src.sensitive_app_names)
        target.typing_shield_enabled = src.typing_shield_enabled
        target.show_badges = src.show_badges
        target.show_hud = src.show_hud
        target.ignored_bundle_ids = set(src.ignored_bundle_ids)

    @objc.python_method
    def activate_single_primary_display(self) -> None:
        self._all_displays_mode = False
        self._clear_secondary_controllers()
        displays = get_mac_displays()
        if displays:
            self._controller.set_region(displays[0].quartz_frame)
            self._tracking_display_id = displays[0].display_id
            self._sync_curtain_inset()
            self._controller.set_active(True)
            self._refresh_status_icon()

    @objc.python_method
    def activate_all_displays(self) -> None:
        displays = get_mac_displays()
        if not displays:
            return
        self._clear_secondary_controllers()
        self._all_displays_mode = len(displays) > 1
        self._tracking_display_id = displays[0].display_id
        self._controller.set_region(displays[0].quartz_frame)
        self._sync_curtain_inset()
        self._controller.set_active(True)

        for disp in displays[1:]:
            ov = ClickThroughOverlayWindow(quartz_rect=disp.quartz_frame)
            ctrl = ShieldController(
                overlay=ov,
                privacy_engine=self._privacy,
                ignored_bundle_ids=set(self._controller.ignored_bundle_ids),
            )
            self._sync_controller_settings(ctrl)
            ctrl.curtain_top_inset = self._controller.curtain_top_inset
            ctrl.set_active(True)
            self._secondary_overlays.append(ov)
            self._secondary_controllers.append(ctrl)
        self._refresh_status_icon()

    @objc.python_method
    def _save_current_settings(self) -> None:
        self._privacy.settings["ignored_bundle_ids"] = sorted(self._controller.ignored_bundle_ids)
        self._privacy.settings["sensitive_app_names"] = sorted(self._controller.sensitive_app_names)
        self._privacy.settings["hide_notifications"] = self._controller.hide_notifications
        self._privacy.settings["sensitive_app_shield_enabled"] = (
            self._controller.sensitive_app_shield_enabled
        )
        self._privacy.settings["motion_shield_enabled"] = self._controller.motion_shield_enabled
        self._privacy.settings["auto_trigger_enabled"] = self._auto_trigger_enabled
        save_settings(self._privacy.settings, self._settings_path)

    @objc.python_method
    def _detect_current_display_id(self) -> int | None:
        for disp in get_mac_displays():
            if disp.quartz_frame == self._overlay.quartz_rect:
                return disp.display_id
        return None

    @objc.python_method
    def _sync_curtain_inset(self) -> None:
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

    # ---- Cross-controller Apply Helpers (called by Control Panel & Menu Bar) ----
    @objc.python_method
    def apply_style_all(self, style: RedactionStyle) -> None:
        for c in self.all_controllers():
            c.set_style(style)
        self._save_current_settings()

    @objc.python_method
    def apply_precision_all(self, mode: PrecisionMode) -> None:
        self._privacy.set_precision_mode(mode)
        for c in self.all_controllers():
            c.force_rescan()
        self._save_current_settings()

    @objc.python_method
    def apply_profile_all(self, profile_key: str) -> None:
        self._privacy.set_profile(profile_key)
        for c in self.all_controllers():
            c.force_rescan()
        self._save_current_settings()

    @objc.python_method
    def apply_nlp_all(self, enabled: bool) -> None:
        self._controller.set_nlp_enabled(enabled)
        for c in self._secondary_controllers:
            c.force_rescan()
        self._save_current_settings()

    @objc.python_method
    def apply_nlp_backend_all(self, backend: str) -> None:
        self._privacy.set_nlp_backend(backend)
        for c in self.all_controllers():
            c.force_rescan()
        self._save_current_settings()

    @objc.python_method
    def apply_motion_shield_all(self, enabled: bool) -> None:
        for c in self.all_controllers():
            c.motion_shield_enabled = bool(enabled)
        self._save_current_settings()

    @objc.python_method
    def apply_window_shield_all(self, enabled: bool) -> None:
        for c in self.all_controllers():
            c.hide_notifications = bool(enabled)
            c.sensitive_app_shield_enabled = bool(enabled)
        self._save_current_settings()

    @objc.python_method
    def apply_auto_trigger(self, enabled: bool) -> None:
        self._auto_trigger_enabled = bool(enabled)
        self._save_current_settings()

    # ---- AppKit Lifecycle ----
    def applicationDidFinishLaunching_(self, _notification):
        self._setup_status_bar()
        self._register_hotkeys()
        AppKit.NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self,
            "onScreenParametersChanged:",
            AppKit.NSApplicationDidChangeScreenParametersNotification,
            None,
        )
        # Auto-trigger Airlock when Zoom, Teams, ChatGPT (Skydive), Loom, or OBS launches
        AppKit.NSWorkspace.sharedWorkspace().notificationCenter().addObserver_selector_name_object_(
            self,
            "onWorkspaceAppLaunched:",
            AppKit.NSWorkspaceDidLaunchApplicationNotification,
            None,
        )

        # 30 Hz lightweight UI timer (~33 ms motion & window-tracking reaction time)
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

    @objc.python_method
    def _ensure_policy_editor(self) -> AirlockPolicyEditor:
        if self._policy_editor is None:
            self._policy_editor = AirlockPolicyEditor(self)
        return self._policy_editor

    def onWorkspaceAppLaunched_(self, notification):
        """Auto-enable Airlock when a meeting app or screen-reading agent launches."""
        if not self._auto_trigger_enabled or self._controller.active:
            return
        try:
            user_info = notification.userInfo()
            app = user_info.get(AppKit.NSWorkspaceApplicationKey) if user_info else None
            bid = str(app.bundleIdentifier() or "") if app else ""
            if bid and bid in self._auto_trigger_bundles:
                if self._all_displays_mode:
                    self.activate_all_displays()
                else:
                    self._controller.set_active(True)
                    self._refresh_status_icon()
                if self._control_panel is not None:
                    self._control_panel.refresh()
        except Exception:
            pass

    def onScreenParametersChanged_(self, _notification):
        """Auto-realign overlay(s) when external monitors are plugged/unplugged or scaled."""
        if self._all_displays_mode:
            was_active = self._controller.active
            self.activate_all_displays()
            if not was_active:
                for c in self.all_controllers():
                    c.set_active(False)
            return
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
        try:
            AppKit.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(self)
        except Exception:
            pass
        if self._timer is not None:
            self._timer.invalidate()
        self._hotkeys.unregister_all()
        self._clear_secondary_controllers()
        self._controller.stop()
        self._save_current_settings()

    @objc.python_method
    def _register_hotkeys(self) -> None:
        self._hotkeys.register("x", MOD_CMD | MOD_SHIFT, self._handle_panic_hotkey)
        self._hotkeys.register("p", MOD_CMD | MOD_SHIFT, self._handle_toggle_hotkey)

    @objc.python_method
    def _handle_panic_hotkey(self) -> None:
        new_state = not self._controller.panic_active
        for c in self.all_controllers():
            c.set_panic(new_state)
        self._refresh_status_icon()
        if self._control_panel is not None:
            self._control_panel.refresh()

    @objc.python_method
    def _handle_toggle_hotkey(self) -> None:
        new_state = not self._controller.active
        for c in self.all_controllers():
            c.set_active(new_state)
        self._refresh_status_icon()
        if self._control_panel is not None:
            self._control_panel.refresh()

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

        total_masked = self.total_active_masked_count()
        if self._controller.panic_active:
            state_key = ("panic", 0)
            symbol, title = "eye.slash.fill", " CURTAIN"
        elif self._controller.active:
            state_key = ("active", total_masked)
            symbol = "shield.lefthalf.filled"
            title = f" {total_masked}" if total_masked > 0 else ""
        else:
            state_key = ("paused", 0)
            symbol, title = "shield.slash", ""

        if state_key == self._last_icon_state:
            return
        self._last_icon_state = state_key

        img = sf_symbol(symbol, "Airlock")
        if img is not None:
            btn.setImage_(img)
            btn.setTitle_(title)
        else:
            btn.setTitle_("AL!" if self._controller.panic_active else ("AL" if self._controller.active else "al"))

    def onTickTimer_(self, _timer):
        for c in self.all_controllers():
            c.tick_ui()
        self._refresh_status_icon()
        self._tick_counter += 1
        if self._control_panel is not None and self._control_panel.window.isVisible() and self._tick_counter % 10 == 0:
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
        total_masked = self.total_active_masked_count()

        if self._controller.panic_active:
            status_str = "Emergency Curtain Active (⌘⇧X)"
        elif self._controller.active:
            status_str = f"Active · {total_masked} masked · OCR {tel.ocr_ms:.0f} ms"
        else:
            status_str = "Paused"
        self._add_item(menu, f"Airlock — {status_str}", enabled=False)
        if not perm_ok:
            self._add_item(
                menu,
                "Grant Screen Recording Permission…",
                action="onCheckPermissions:",
            )
        menu.addItem_(AppKit.NSMenuItem.separatorItem())

        # Primary Controls
        self._add_item(menu, "Open Control Panel…", action="onShowControlPanel:")
        self._add_item(menu, "Customize Rules & Content Shield…", action="onShowPolicyEditor:")
        toggle_title = "Pause Shield (⌘⇧P)" if self._controller.active else "Start Shield (⌘⇧P)"
        self._add_item(menu, toggle_title, action="onToggleActive:")
        panic_title = (
            "Resume from Curtain (⌘⇧X)"
            if self._controller.panic_active
            else "Emergency Curtain (⌘⇧X)"
        )
        self._add_item(menu, panic_title, action="onTogglePanic:")
        menu.addItem_(AppKit.NSMenuItem.separatorItem())

        # Capture Scope Submenu
        scope_menu = AppKit.NSMenu.alloc().initWithTitle_("Capture Scope")
        self._add_item(scope_menu, "Select Region…", action="onSelectROI:")
        displays = get_mac_displays()
        if len(displays) > 1:
            self._add_item(
                scope_menu,
                f"All Displays ({len(displays)})",
                action="onSelectAllDisplays:",
                checked=self._all_displays_mode,
            )
        scope_menu.addItem_(AppKit.NSMenuItem.separatorItem())
        for idx, disp in enumerate(displays):
            label = f"Display {idx + 1} ({int(disp.quartz_frame.width)}×{int(disp.quartz_frame.height)})"
            if disp.is_primary:
                label += " · Main"
            is_cur = (not self._all_displays_mode) and (self._overlay.quartz_rect == disp.quartz_frame)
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
        style_menu = AppKit.NSMenu.alloc().initWithTitle_("Mask Style")
        for st, label in (
            (RedactionStyle.FROSTED, "Frosted Pill"),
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
        style_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Mask Style", None, "")
        style_item.setSubmenu_(style_menu)
        menu.addItem_(style_item)

        # Precision Mode Submenu
        prec_menu = AppKit.NSMenu.alloc().initWithTitle_("Precision")
        for pm, label in (
            (PrecisionMode.SPAN, "Word / Span Precision"),
            (PrecisionMode.LINE, "Full Line"),
        ):
            self._add_item(
                prec_menu,
                label,
                action="onSelectPrecision:",
                represented=pm.value,
                checked=(self._privacy.precision_mode == pm),
            )
        prec_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Precision", None, "")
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

        # Categories & Local AI Submenu
        cat_menu = AppKit.NSMenu.alloc().initWithTitle_("Categories & Local AI")
        for cat in CATEGORY_REGISTRY:
            self._add_item(
                cat_menu,
                cat,
                action="onToggleCategory:",
                represented=cat,
                checked=self._privacy.enabled_categories.get(cat, False),
            )
        self._add_item(
            cat_menu,
            "Cyberbullying & Hate Speech Shield (Local ONNX)",
            action="onToggleToxicity:",
            checked=self._privacy.toxicity_detector.enabled,
        )
        cat_menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self._add_item(
            cat_menu,
            "Enable Local Semantic AI",
            action="onToggleNLP:",
            checked=self._privacy.semantic_detector.enabled,
            enabled=self._privacy.semantic_detector.installed,
        )
        cur_backend = self._privacy.settings.get("nlp_backend", "auto")
        for bkey, blabel in (
            ("auto", "AI Backend: Auto (prefers OpenAI privacy-filter ONNX)"),
            ("openai_onnx", "AI Backend: OpenAI privacy-filter (ONNX, 50M MoE)"),
            ("gliner2", "AI Backend: GLiNER2 (Business & Contextual)"),
        ):
            self._add_item(
                cat_menu,
                blabel,
                action="onSelectNLPBackend:",
                represented=bkey,
                checked=(cur_backend == bkey),
            )
        cat_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Categories & Local AI", None, "")
        cat_item.setSubmenu_(cat_menu)
        menu.addItem_(cat_item)

        # Shield Options & Per-App Controls
        opt_menu = AppKit.NSMenu.alloc().initWithTitle_("Shield Options")
        self._add_item(
            opt_menu,
            "Auto-Blur While Dragging or Scrolling",
            action="onToggleMotionShield:",
            checked=self._controller.motion_shield_enabled,
        )
        self._add_item(
            opt_menu,
            "Hide Pop-Up Notification Banners",
            action="onToggleNotifications:",
            checked=self._controller.hide_notifications,
        )
        self._add_item(
            opt_menu,
            "Auto-Blur Sensitive Apps (1Password, Messages, Mail…)",
            action="onToggleSensitiveApps:",
            checked=self._controller.sensitive_app_shield_enabled,
        )
        self._add_item(
            opt_menu,
            "Auto-Start for Zoom, Teams & ChatGPT",
            action="onToggleAutoTrigger:",
            checked=self._auto_trigger_enabled,
        )
        self._add_item(
            opt_menu,
            "Fail-Closed While Typing",
            action="onToggleTypingShield:",
            checked=self._controller.typing_shield_enabled,
        )
        self._add_item(
            opt_menu,
            "Show Rule Micro-Badges",
            action="onToggleBadges:",
            checked=self._controller.show_badges,
        )
        self._add_item(
            opt_menu,
            "Show Minimal Status Pill on Overlay",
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
            if app_name.lower() != "airlock":
                is_hidden = any(s.lower() == app_name.lower() for s in self._controller.sensitive_app_names)
                self._add_item(
                    opt_menu,
                    f"Always Blur {app_name} Window",
                    action="onToggleSensitiveAppName:",
                    represented=app_name,
                    checked=is_hidden,
                )
        if self._controller.ignored_bundle_ids:
            self._add_item(
                opt_menu,
                f"Clear Paused Apps ({len(self._controller.ignored_bundle_ids)})",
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

    def onShowPolicyEditor_(self, _sender):
        self._ensure_policy_editor().show()

    def onToggleToxicity_(self, _sender):
        self._controller.set_toxicity_enabled(not self._privacy.toxicity_detector.enabled)
        for c in self._secondary_controllers:
            c.force_rescan()
        self._save_current_settings()
        if self._control_panel is not None:
            self._control_panel.refresh()
        if self._policy_editor is not None:
            self._policy_editor.refresh()

    def onToggleActive_(self, _sender):
        self._handle_toggle_hotkey()

    def onTogglePanic_(self, _sender):
        self._handle_panic_hotkey()

    def onSelectAllDisplays_(self, _sender):
        self.activate_all_displays()
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onSelectDisplay_(self, sender):
        rect = sender.representedObject()
        if isinstance(rect, Rect):
            self._all_displays_mode = False
            self._clear_secondary_controllers()
            self._controller.set_region(rect)
            self._tracking_display_id = self._detect_current_display_id()
            self._sync_curtain_inset()

    def onSelectROI_(self, _sender):
        for ov in [self._overlay, *self._secondary_overlays]:
            ov.hide()

        def on_done(selected: Rect | None) -> None:
            if selected is not None:
                self._all_displays_mode = False
                self._clear_secondary_controllers()
                self._tracking_display_id = None
                self._controller.set_region(selected)
                self._sync_curtain_inset()
                self._controller.set_active(True)
            elif self._controller.active:
                for c in self.all_controllers():
                    c.overlay.show()
                    c.tick_ui()
            if self._control_panel is not None:
                self._control_panel.show()
            self._refresh_status_icon()

        self._roi_selector = NativeROISelector(on_selected=on_done)
        self._roi_selector.open()

    def onSelectStyle_(self, sender):
        self.apply_style_all(RedactionStyle(str(sender.representedObject())))

    def onSelectPrecision_(self, sender):
        self.apply_precision_all(PrecisionMode(str(sender.representedObject())))

    def onSelectProfile_(self, sender):
        self.apply_profile_all(str(sender.representedObject()))

    def onToggleCategory_(self, sender):
        cat = str(sender.representedObject())
        cur = self._privacy.enabled_categories.get(cat, False)
        self._privacy.set_category_enabled(cat, not cur)
        for c in self.all_controllers():
            c.force_rescan()
        self._save_current_settings()

    def onToggleNLP_(self, _sender):
        self.apply_nlp_all(not self._privacy.semantic_detector.enabled)
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onSelectNLPBackend_(self, sender):
        self.apply_nlp_backend_all(str(sender.representedObject()))
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onToggleMotionShield_(self, _sender):
        self.apply_motion_shield_all(not self._controller.motion_shield_enabled)
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onToggleNotifications_(self, _sender):
        new_val = not self._controller.hide_notifications
        for c in self.all_controllers():
            c.hide_notifications = new_val
        self._save_current_settings()
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onToggleSensitiveApps_(self, _sender):
        new_val = not self._controller.sensitive_app_shield_enabled
        for c in self.all_controllers():
            c.sensitive_app_shield_enabled = new_val
        self._save_current_settings()
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onToggleAutoTrigger_(self, _sender):
        self.apply_auto_trigger(not self._auto_trigger_enabled)
        if self._control_panel is not None:
            self._control_panel.refresh()

    def onToggleTypingShield_(self, _sender):
        new_val = not self._controller.typing_shield_enabled
        for c in self.all_controllers():
            c.set_typing_shield(new_val)

    def onToggleBadges_(self, _sender):
        new_val = not self._controller.show_badges
        for c in self.all_controllers():
            c.show_badges = new_val
        self._privacy.settings["show_badges"] = new_val
        self._save_current_settings()

    def onToggleHUD_(self, _sender):
        new_val = not self._controller.show_hud
        for c in self.all_controllers():
            c.show_hud = new_val
        self._privacy.settings["show_hud"] = new_val
        self._save_current_settings()

    def onToggleIgnoreApp_(self, sender):
        bid = str(sender.representedObject() or "")
        if not bid:
            return
        if bid in self._controller.ignored_bundle_ids:
            for c in self.all_controllers():
                c.ignored_bundle_ids.discard(bid)
        else:
            for c in self.all_controllers():
                c.ignored_bundle_ids.add(bid)
        self._save_current_settings()

    def onToggleSensitiveAppName_(self, sender):
        app_name = str(sender.representedObject() or "").strip()
        if not app_name:
            return
        existing = next(
            (s for s in self._controller.sensitive_app_names if s.lower() == app_name.lower()),
            None,
        )
        for c in self.all_controllers():
            if existing is not None:
                c.sensitive_app_names.discard(existing)
            else:
                c.sensitive_app_names.add(app_name)
        self._save_current_settings()

    def onClearIgnoredApps_(self, _sender):
        for c in self.all_controllers():
            c.ignored_bundle_ids.clear()
        self._save_current_settings()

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
            "Global shortcuts (⌘⇧X and ⌘⇧P) use Carbon HIToolbox and need no Accessibility permission.\n\n"
            "Note: Visual masking protects screen-sharing streams and visual AI agents. "
            "If an agent also holds macOS Accessibility permission, it may read app text directly."
        )
        alert.runModal()

    def onOpenLogs_(self, _sender):
        subprocess.Popen(["open", str(default_log_dir())])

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
