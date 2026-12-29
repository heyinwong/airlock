"""PyInstaller entry point for the standalone Airlock.app macOS bundle."""

from __future__ import annotations

import sys

from airlock.cli import main

if __name__ == "__main__":
    # When double-clicked from Finder, macOS passes no CLI flags (or -psn_...);
    # strip any Finder -psn argument and launch cleanly into the Menu Bar.
    cleaned = [a for a in sys.argv[1:] if not a.startswith("-psn_")]
    sys.exit(main(cleaned))
