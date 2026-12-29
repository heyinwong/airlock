"""Test Carbon HIToolbox global hotkey registration & cleanup on macOS."""

import pytest


@pytest.mark.macos_gui
def test_carbon_hotkey_register_and_unregister_without_accessibility():
    import AppKit

    from airlock.input.hotkey import CarbonHotkeyManager, MOD_CMD, MOD_SHIFT

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    mgr = CarbonHotkeyManager()
    called = []
    hk_id = mgr.register("x", MOD_CMD | MOD_SHIFT, lambda: called.append(True))
    try:
        assert hk_id is not None, f"Hotkey registration failed: {mgr.error}"
        assert mgr.error is None
    finally:
        mgr.unregister_all()
