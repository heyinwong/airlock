"""Unit tests for 4x4 spatial motion grid, AdaptiveMacCapture failover, and app ignore list."""

from __future__ import annotations

import time

import numpy as np
import pytest
from PIL import Image

from airlock.capture.adaptive import AdaptiveMacCapture
from airlock.capture.base import CapturedFrame, analyze_spatial_motion, compute_boxes_motion_score
from airlock.types import Rect, ShieldReason


def test_compute_boxes_motion_score_catches_small_window_drag_under_active_mask():
    base = np.full((90, 160), 240, dtype=np.uint8)
    moved = base.copy()
    # Small window shifted slightly ONLY under an active mask box at top-left
    moved[18:28, 20:55] = 40
    mask_boxes = [Rect(x=200, y=180, width=300, height=40)]
    score_under_mask = compute_boxes_motion_score(base, moved, mask_boxes, 1600.0, 900.0)
    assert score_under_mask > 20.0

    # Movement in an unrelated corner far from the mask box produces zero box motion
    other_boxes = [Rect(x=1100, y=650, width=250, height=40)]
    score_away = compute_boxes_motion_score(base, moved, other_boxes, 1600.0, 900.0)
    assert score_away == 0.0


def test_spatial_motion_grid_ignores_corner_video_but_catches_scene_scroll():
    base = np.full((90, 160), 20, dtype=np.uint8)

    # 1. Bright animation inside a single corner cell (1/16 = 6.25% of screen)
    corner_anim = base.copy()
    corner_anim[0:22, 0:40] = 240  # Huge local jump (delta=220 in 1 cell -> overall=13.75!)
    m_corner = analyze_spatial_motion(base, corner_anim)
    assert m_corner.max_cell_mean > 150.0          # Incremental OCR still fires!
    assert m_corner.active_cell_ratio < 0.15       # Only 1 of 16 cells moved
    assert m_corner.is_scene_transition is False   # Does NOT flash full-screen curtain!

    # 2. Full-screen scroll or tab switch moving across >50% of screen
    scroll = base.copy()
    scroll[15:85, 10:150] = 90
    m_scroll = analyze_spatial_motion(base, scroll)
    assert m_scroll.active_cell_ratio >= 0.5
    assert m_scroll.is_scene_transition is True


def test_adaptive_capture_failover_to_fallback_after_consecutive_failures():
    dummy_frame = CapturedFrame(
        cg_image=object(),
        quartz_rect=Rect(0, 0, 100, 100),
        pixel_width=200,
        pixel_height=200,
        timestamp=time.time(),
        backend_name="mock_sck",
    )

    class _FailingPrimary:
        name = "mock_quartz"

        def __init__(self):
            self.calls = 0

        def grab(self, quartz_rect, exclude_window_id=None):
            self.calls += 1
            return None

    class _HealthyFallback:
        name = "mock_sck"

        def __init__(self):
            self.calls = 0

        def grab(self, quartz_rect, exclude_window_id=None):
            self.calls += 1
            return dummy_frame

    p, fb = _FailingPrimary(), _HealthyFallback()
    cap = AdaptiveMacCapture(primary=p, fallback=fb, failover_threshold=3)

    assert cap.grab(Rect(0, 0, 100, 100)) is None
    assert cap.grab(Rect(0, 0, 100, 100)) is None
    assert cap.using_fallback is False
    # 3rd failure triggers seamless failover
    got = cap.grab(Rect(0, 0, 100, 100))
    assert got is dummy_frame
    assert cap.using_fallback is True
    assert cap.name == "mock_sck"
    # Subsequent grabs go straight to fallback without retrying dead primary
    p_calls_before = p.calls
    assert cap.grab(Rect(0, 0, 100, 100)) is dummy_frame
    assert p.calls == p_calls_before


@pytest.mark.macos_only
def test_controller_pauses_on_ignored_app_while_panic_still_overrides(tmp_path):
    from airlock.ocr.apple_vision import pil_to_cgimage
    from airlock.overlay.renderer import OverlayState
    from airlock.pipeline.controller import ShieldController
    from airlock.pipeline.logger import OcrTimingLogger, SanitizedAuditLogger
    from airlock.privacy.engine import PrivacyEngine

    img = Image.new("RGB", (320, 120), color=(255, 255, 255))
    cg = pil_to_cgimage(img)

    class _Overlay:
        quartz_rect = Rect(0, 0, 320, 120)
        window_number = 777
        states: list[OverlayState] = []

        def __init__(self):
            self.states = []

        def show(self):
            pass

        def hide(self):
            pass

        def update_state(self, s):
            self.states.append(s)

    class _Cap:
        name = "fake"

        def grab(self, rect, exclude_window_id=None):
            return CapturedFrame(cg, rect, 320, 120, time.time(), "fake")

    current_app = {"bid": "org.videolan.vlc"}
    ov = _Overlay()
    ctrl = ShieldController(
        overlay=ov,
        capture_backend=_Cap(),
        privacy_engine=PrivacyEngine(profile="developer", use_semantic_model=False),
        audit_logger=SanitizedAuditLogger(log_dir=tmp_path, enabled=False),
        timing_logger=OcrTimingLogger(log_dir=tmp_path, enabled=False),
        ignored_bundle_ids={"org.videolan.vlc"},
        frontmost_app_provider=lambda: current_app["bid"],
    )
    try:
        ctrl.set_active(True)
        # Ignored app -> stays cleanly PAUSED without flashing HUD or running OCR
        assert ctrl.telemetry.shield_reason == ShieldReason.PAUSED
        assert ov.states[-1].shield_reason == ShieldReason.PAUSED

        # Emergency Panic Curtain MUST still work even inside an ignored app!
        ctrl.toggle_panic()
        assert ov.states[-1].shield_reason == ShieldReason.PANIC
        ctrl.toggle_panic()

        # Switch to a normal app -> shield immediately resumes (WARMUP -> active)
        current_app["bid"] = "com.microsoft.VSCode"
        tel = ctrl.tick_ui()
        assert tel.shield_reason != ShieldReason.PAUSED
    finally:
        ctrl.stop()
