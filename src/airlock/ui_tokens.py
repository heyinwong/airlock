"""Centralized visual tokens and SF Symbol helpers grounded in DESIGN.md."""

from __future__ import annotations

from typing import Any

# Refined, desaturated category accent RGB tuples (0..1) from DESIGN.md
CATEGORY_ACCENTS: dict[str, tuple[float, float, float]] = {
    "Security": (0.88, 0.32, 0.37),   # #E0525E
    "Identity": (0.85, 0.54, 0.17),   # #D98A2B
    "Financial": (0.29, 0.48, 0.93),  # #4B7BEC
    "PII": (0.18, 0.61, 0.86),        # #2D9CDB
    "Location": (0.18, 0.66, 0.47),   # #2FA877
    "Business": (0.55, 0.39, 0.82),   # #8C63D2
    "Education": (0.16, 0.62, 0.56),  # #2A9D90
    "Numeric": (0.72, 0.64, 0.24),    # #B8A43C
    "Custom": (0.85, 0.42, 0.26),     # #D96B43
    "ContentSafety": (0.46, 0.51, 0.58),  # Calm neutral slate for cyberbullying/spoilers
}

# Mask pill & curtain neutral obsidian fill (#141820) — 100% opaque to prevent bleed-through
MASK_FILL_RGB: tuple[float, float, float] = (0.078, 0.094, 0.125)
SOLID_FILL_RGB: tuple[float, float, float] = (0.04, 0.045, 0.055)
PANIC_FILL_RGB: tuple[float, float, float] = (0.08, 0.04, 0.05)

# Semantic status RGB tuples
STATUS_ACTIVE_RGB: tuple[float, float, float] = (0.12, 0.56, 0.35)  # #1E8E5A
STATUS_WARN_RGB: tuple[float, float, float] = (0.85, 0.47, 0.02)    # #D97706
STATUS_PANIC_RGB: tuple[float, float, float] = (0.85, 0.19, 0.15)   # #D93025
STATUS_IDLE_RGB: tuple[float, float, float] = (0.55, 0.58, 0.64)
ACTIVE_BORDER_RGB: tuple[float, float, float] = (0.20, 0.68, 0.46)
WATCHING_BORDER_RGB: tuple[float, float, float] = (0.34, 0.56, 0.82)


def ns_color(rgb: tuple[float, float, float], alpha: float = 1.0) -> Any:
    import AppKit

    return AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
        rgb[0], rgb[1], rgb[2], alpha
    )


def sf_symbol(name: str, accessibility: str = "", point_size: float | None = None) -> Any | None:
    """Load a native macOS SF Symbol template image with optional point-size configuration."""
    try:
        import AppKit

        img = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            name, accessibility or name
        )
        if img is None:
            return None
        if point_size is not None and hasattr(AppKit, "NSImageSymbolConfiguration"):
            cfg = AppKit.NSImageSymbolConfiguration.configurationWithPointSize_weight_(
                float(point_size), AppKit.NSFontWeightMedium
            )
            configured = img.imageWithSymbolConfiguration_(cfg)
            if configured is not None:
                img = configured
        img.setTemplate_(True)
        return img
    except Exception:
        return None
