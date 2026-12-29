"""CLI entry point for Airlock."""

from __future__ import annotations

import argparse
import sys
import time

from airlock import __version__
from airlock.capture.quartz_capture import (
    QuartzBelowWindowCapture,
    has_screen_recording_permission,
    request_screen_recording_permission,
)
from airlock.capture.sck_capture import ScreenCaptureKitCapture
from airlock.coords import get_mac_displays
from airlock.privacy.policy import PROFILES
from airlock.types import PrecisionMode, RedactionStyle


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="airlock",
        description="Airlock — Zero-cloud pre-egress real-time macOS privacy shield.",
    )
    parser.add_argument("--version", action="version", version=f"airlock {__version__}")
    parser.add_argument(
        "--start-active",
        action="store_true",
        help="Begin live shielding immediately when the Menu Bar app launches.",
    )
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILES.keys()),
        default="developer",
        help="Initial privacy rule profile (default: developer).",
    )
    parser.add_argument(
        "--style",
        choices=tuple(s.value for s in RedactionStyle),
        default=RedactionStyle.FROSTED.value,
        help="Overlay redaction mask style (default: frosted).",
    )
    parser.add_argument(
        "--precision",
        choices=tuple(p.value for p in PrecisionMode),
        default=PrecisionMode.SPAN.value,
        help="Redaction granularity (default: span).",
    )
    parser.add_argument(
        "--nlp",
        action="store_true",
        help="Enable optional local GLiNER2 contextual NLP engine (free-form PII & business text).",
    )
    parser.add_argument(
        "--custom-rules",
        default=None,
        help="Optional path to custom_rules.json.",
    )
    parser.add_argument(
        "--check-permissions",
        action="store_true",
        help="Print macOS permissions & runtime capability diagnostics and exit.",
    )
    parser.add_argument(
        "--request-permission",
        action="store_true",
        help="Trigger macOS Screen Recording permission prompt and exit.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run a fast live Apple Vision + span-level redaction + below-window smoke test.",
    )
    return parser.parse_args(argv)


def _cmd_check_permissions() -> int:
    perm = has_screen_recording_permission()
    sck = ScreenCaptureKitCapture.is_available()
    displays = get_mac_displays()
    try:
        import gliner2  # noqa: F401

        nlp_installed = True
    except Exception:
        nlp_installed = False

    print(f"Airlock v{__version__} — macOS Pre-Egress Diagnostics")
    print(f"  Screen Recording Permission : {'GRANTED' if perm else 'NOT GRANTED (enable for Terminal / app in System Settings)'}")
    print(f"  Quartz Below-Window Capture : READY")
    print(f"  ScreenCaptureKit Fallback   : {'AVAILABLE' if sck else 'UNAVAILABLE'}")
    print(f"  Carbon Panic Hotkey (⌘⇧X)  : READY (zero Accessibility permission required)")
    print(f"  Optional GLiNER2 NLP Extra  : {'INSTALLED' if nlp_installed else 'not installed (uv sync --extra nlp)'}")
    print(f"  Active Displays ({len(displays)}):")
    for idx, d in enumerate(displays):
        tag = " [primary]" if d.is_primary else ""
        print(
            f"    #{idx + 1}{tag}: {int(d.quartz_frame.width)}x{int(d.quartz_frame.height)} pt "
            f"@ {d.backing_scale:.1f}x"
        )
    return 0


def _cmd_self_test(enable_nlp: bool = False) -> int:
    from PIL import Image, ImageDraw, ImageFont

    from airlock.ocr.apple_vision import AppleVisionOCR
    from airlock.privacy.engine import PrivacyEngine

    img = Image.new("RGB", (960, 240), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 24)
    except Exception:
        font = ImageFont.load_default()
    draw.text((24, 30), "OPENAI_API_KEY=sk-proj-AbCdEf1234567890XyZ987654", fill=(10, 15, 25), font=font)
    draw.text((24, 96), "Contact alice@example.com or Visa 4532 0151 1283 0366", fill=(10, 15, 25), font=font)
    draw.text((24, 162), "my name is Jordan Taylor and I live in north sydney", fill=(10, 15, 25), font=font)

    t0 = time.perf_counter()
    ocr = AppleVisionOCR(accurate=True, uses_language_correction=False)
    lines = ocr.recognize_pil(img, frame_id=1)
    ocr_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    engine = PrivacyEngine(
        profile="developer",
        use_semantic_model=enable_nlp,
        semantic_block_on_load=enable_nlp,
    )
    boxes, stats = engine.scan_lines(lines, region_width=960, region_height=240, use_temporal=False)
    scan_ms = (time.perf_counter() - t1) * 1000.0

    cap = QuartzBelowWindowCapture()
    displays = get_mac_displays()
    cap_ok = False
    if displays:
        sample = cap.grab(displays[0].quartz_frame)
        cap_ok = sample is not None

    print(f"Self-Test Summary (Airlock v{__version__}):")
    print(f"  Quartz Capture   : {'OK' if cap_ok else 'FAILED'}")
    print(f"  Apple Vision OCR : {len(lines)} lines in {ocr_ms:.1f} ms")
    print(f"  Privacy Scanner  : {len(boxes)} span boxes in {scan_ms:.2f} ms (nlp={stats.get('nlp_status')})")
    if engine.semantic_detector.model_error:
        print(f"  NLP Error        : {engine.semantic_detector.model_error}")
    for b in boxes:
        print(
            f"    - [{b.category}/{b.rule_name}] preview={b.masked_preview} "
            f"span={b.is_span_level} rect=({b.rect.x:.0f},{b.rect.y:.0f},{b.rect.width:.0f}x{b.rect.height:.0f})"
        )
    nlp_ok = (not enable_nlp) or (stats.get("nlp_span_count", 0) >= 1)
    return 0 if (cap_ok and len(boxes) >= 3 and nlp_ok) else 1


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.request_permission:
        ok = request_screen_recording_permission()
        print(f"Screen Recording permission status: {ok}")
        return 0
    if args.check_permissions:
        return _cmd_check_permissions()
    if args.self_test:
        return _cmd_self_test(enable_nlp=args.nlp)

    from airlock.menubar.app import run_menubar_app

    run_menubar_app(
        start_active=args.start_active,
        profile=args.profile,
        style=args.style,
        precision=args.precision,
        enable_nlp=args.nlp,
        custom_rules_path=args.custom_rules,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
