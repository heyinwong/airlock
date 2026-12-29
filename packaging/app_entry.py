"""PyInstaller entry point for the standalone Airlock.app macOS bundle."""

from __future__ import annotations

import sys


def _is_already_running() -> bool:
    try:
        import AppKit

        cur = AppKit.NSRunningApplication.currentApplication()
        bid = cur.bundleIdentifier()
        if not bid:
            return False
        instances = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(bid)
        return len(instances or []) > 1
    except Exception:
        return False


if __name__ == "__main__":
    # When double-clicked from Finder/Spotlight, strip -psn_... and avoid duplicate Menu Bar icons
    cleaned = [a for a in sys.argv[1:] if not a.startswith("-psn_")]
    if cleaned:
        from airlock.cli import main

        sys.exit(main(cleaned))

    if _is_already_running():
        sys.exit(0)

    from airlock.menubar.app import run_menubar_app

    run_menubar_app(
        start_active=False,
        profile="developer",
        style="frosted",
        precision="span",
        show_control_panel=True,
        show_in_dock=True,
        prompt_permissions_on_launch=True,
    )

