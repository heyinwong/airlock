"""Integration tests for ShieldController state machine, panic curtain, and sanitized audit log."""

from __future__ import annotations

import json
import time

import pytest
from PIL import Image, ImageDraw, ImageFont

from airlock.capture.base import CapturedFrame
from airlock.types import Rect, ShieldReason


class _FakeOverlay:
    def __init__(self, rect: Rect):
        self.quartz_rect = rect
        self.window_number = 99999
        self.visible = False
        self.states: list[OverlayState] = []

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False

    def set_region(self, rect: Rect):
        self.quartz_rect = rect

    def update_state(self, state: OverlayState):
        self.states.append(state)


class _FakeCapture:
    name = "fake_below_window"

    def __init__(self, cg_image, rect: Rect, px_w: int, px_h: int):
        self.cg_image = cg_image
        self.rect = rect
        self.px_w = px_w
        self.px_h = px_h
        self.last_excluded_id = None

    def grab(self, quartz_rect: Rect, exclude_window_id=None):
        self.last_excluded_id = exclude_window_id
        return CapturedFrame(
            cg_image=self.cg_image,
            quartz_rect=quartz_rect,
            pixel_width=self.px_w,
            pixel_height=self.px_h,
            timestamp=time.time(),
            backend_name=self.name,
        )


@pytest.mark.macos_only
def test_controller_end_to_end_warmup_redaction_panic_and_sanitized_log(tmp_path):
    from airlock.ocr.apple_vision import pil_to_cgimage
    from airlock.overlay.renderer import OverlayState
    from airlock.pipeline.controller import ShieldController
    from airlock.pipeline.logger import OcrTimingLogger, SanitizedAuditLogger
    from airlock.privacy.engine import PrivacyEngine

    img = Image.new("RGB", (900, 160), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 24)
    except Exception:
        font = ImageFont.load_default()
    secret = "sk-proj-AbCdEf1234567890XyZ987654"
    draw.text((24, 55), f"OPENAI_API_KEY={secret}", fill=(10, 15, 25), font=font)
    cg_img = pil_to_cgimage(img)

    rect = Rect(0, 0, 900, 160)
    overlay = _FakeOverlay(rect)
    capture = _FakeCapture(cg_img, rect, 900, 160)
    audit = SanitizedAuditLogger(log_dir=tmp_path, enabled=True)
    timing = OcrTimingLogger(log_dir=tmp_path, enabled=True)

    ctrl = ShieldController(
        overlay=overlay,
        capture_backend=capture,
        privacy_engine=PrivacyEngine(profile="developer", use_semantic_model=False),
        audit_logger=audit,
        timing_logger=timing,
    )
    try:
        # 1. Activating immediately paints fail-closed WARMUP before first OCR finishes
        ctrl.set_active(True)
        assert overlay.visible is True
        assert capture.last_excluded_id == overlay.window_number
        assert overlay.states[0].shield_reason == ShieldReason.WARMUP

        # 2. Wait briefly for background Apple Vision worker to scan and publish span boxes
        deadline = time.time() + 5.0
        while time.time() < deadline:
            tel = ctrl.tick_ui()
            if tel.shield_reason == ShieldReason.NONE and tel.active_box_count > 0:
                break
            time.sleep(0.05)

        assert ctrl.telemetry.shield_reason == ShieldReason.NONE
        assert ctrl.telemetry.active_box_count >= 1
        last_state = overlay.states[-1]
        assert any(
            b.category == "Security"
            and b.rule_name in {"OPENAI_KEY", "ENV_SECRET"}
            and b.is_span_level
            and b.rect.x > 180
            for b in last_state.boxes
        )

        # 3. Emergency Panic Curtain overrides instantly
        ctrl.toggle_panic()
        assert overlay.states[-1].shield_reason == ShieldReason.PANIC
        assert overlay.states[-1].boxes == []
        ctrl.toggle_panic()
        assert ctrl.panic_active is False

        # 4. Verify sanitized audit log NEVER contains plaintext secret
        audit_file = tmp_path / "audit.jsonl"
        assert audit_file.exists()
        raw_log = audit_file.read_text(encoding="utf-8")
        assert secret not in raw_log
        entry = json.loads(raw_log.strip().splitlines()[0])
        assert entry["detections"][0]["rule"] in {"OPENAI_KEY", "ENV_SECRET"}
        assert "••••" in entry["detections"][0]["preview"]
    finally:
        ctrl.stop()
