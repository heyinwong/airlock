"""Unit tests for AppKit <-> Quartz <-> Vision <-> Retina coordinate math."""

from airlock.coords import (
    appkit_to_quartz,
    local_points_to_cgimage_pixels,
    merge_overlapping_rects,
    quartz_to_appkit,
    vision_norm_to_local_top_left,
)
from airlock.types import Rect


def test_appkit_quartz_roundtrip_primary_display():
    primary_h = 982.0
    # Top-left menu area in Quartz (y=0..40) sits at top of AppKit (y=942..982)
    q = Rect(x=100.0, y=0.0, width=300.0, height=40.0)
    a = quartz_to_appkit(q, primary_h)
    assert a == Rect(x=100.0, y=942.0, width=300.0, height=40.0)
    assert appkit_to_quartz(a, primary_h) == q


def test_appkit_quartz_secondary_display_above_primary():
    primary_h = 982.0
    # Secondary monitor positioned ABOVE primary has AppKit y = 982..2062 (height 1080)
    a = Rect(x=0.0, y=982.0, width=1920.0, height=1080.0)
    q = appkit_to_quartz(a, primary_h)
    # In Quartz top-left space, a monitor above primary has negative Y (-1080..0)
    assert q == Rect(x=0.0, y=-1080.0, width=1920.0, height=1080.0)
    assert quartz_to_appkit(q, primary_h) == a


def test_vision_norm_to_local_top_left_flips_y_cleanly():
    # Vision bottom-left box near the very top of a 1000x500 region: vy=0.9, vh=0.05
    r = vision_norm_to_local_top_left(0.1, 0.9, 0.2, 0.05, 1000.0, 500.0)
    assert abs(r.x - 100.0) < 1e-6
    assert abs(r.y - 25.0) < 1e-6  # (1 - 0.95) * 500
    assert abs(r.width - 200.0) < 1e-6
    assert abs(r.height - 25.0) < 1e-6


def test_local_points_to_retina_cgimage_pixels():
    r = Rect(x=50.0, y=20.0, width=100.0, height=30.0)
    px = local_points_to_cgimage_pixels(r, 1512.0, 982.0, 3024, 1964)
    assert px == Rect(x=100.0, y=40.0, width=200.0, height=60.0)


def test_merge_overlapping_rects():
    rects = [
        Rect(10, 10, 50, 20),
        Rect(58, 10, 40, 20),  # gap= -2 (overlaps within margin=2)
        Rect(200, 10, 30, 20),
    ]
    merged = merge_overlapping_rects(rects, margin=2.0)
    assert len(merged) == 2
    assert merged[0] == Rect(10, 10, 88, 20)
    assert merged[1] == Rect(200, 10, 30, 20)
