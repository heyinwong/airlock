---
project: "Airlock"
aesthetic: "Native macOS anodized precision utility"
mode: "dual"
tokens:
  colors:
    surface_light: "NSVisualEffectMaterialSidebar (adaptive)"
    surface_dark: "NSVisualEffectMaterialHUDWindow (adaptive)"
    mask_fill: "#141820"
    ink: "NSColor.labelColor"
    ink_muted: "NSColor.secondaryLabelColor"
    accent: "NSColor.controlAccentColor"
    status_active: "#1E8E5A"
    status_warn: "#D97706"
    status_panic: "#D93025"
    category_security: "#E0525E"
    category_identity: "#D98A2B"
    category_financial: "#4B7BEC"
    category_pii: "#2D9CDB"
    category_location: "#2FA877"
    category_business: "#8C63D2"
    category_education: "#2A9D90"
    category_numeric: "#B8A43C"
    category_custom: "#D96B43"
  fonts:
    sans: "SF Pro (NSFont.systemFontOfSize)"
    mono: "SF Mono (NSFont.monospacedSystemFontOfSize, tabular metrics & redaction tags only)"
  radius:
    sm: "5pt"
    md: "10pt"
    pill: "12pt"
  spacing_base: "4pt"
---

# Airlock Design Contract

## Domain & Audience
- **Who uses this**: Developers, remote workers, and Mac users sharing screens on Zoom/Meet or running live screen-reading AI agents (e.g., OpenAI Skydive).
- **Primary job**: Toggle pre-egress privacy protection in one click or shortcut (`Cmd+Shift+P` / `Cmd+Shift+X`) and confirm live status without distracting visual clutter.
- **Visual signature**: Anodized physical-shutter icon paired with a thin hairline active-region boundary and 100% opaque neutral charcoal redaction pills that blend cleanly into native macOS apps.

## Visual & Subtraction Discipline
- Adapt natively to macOS Light and Dark Mode using `NSVisualEffectView` and semantic system colors (`labelColor`, `secondaryLabelColor`, `separatorColor`). Never force hardcoded cyber-black backgrounds with neon cyan/acid-green glows.
- Use native macOS SF Symbols (`NSImage.imageWithSystemSymbolName_accessibilityDescription_`) for all UI icons; never use emojis (`✨`, `🚀`) or ASCII dot hacks as icons.
- Keep the control panel compact and self-explanatory: zero multi-line instructional essays, zero redundant subtitles, and hide the permission banner automatically once Screen Recording is granted.
- Keep the live screen-share HUD pill minimal (`Airlock · N`) so diagnostic telemetry (`OCR ms`) stays in the control panel and menu bar rather than cluttering shared slides.

## Copy & Data Guardrails
- Button labels state the concrete action (`Start Shield`, `Pause Shield`, `Live Demo`, `Emergency Curtain`).
- Never fabricate benchmarks, user counts, or testimonials; report real measured latencies and honest limitations (such as 8px low-contrast OCR limits and non-visual Accessibility-tree access).

## Intentional Choices & Exemptions
- Redaction mask fills (`#141820` at 100% opacity) are intentionally dark and fully opaque regardless of macOS appearance so underlying sensitive glyphs can never bleed through during screen capture or video compression.
