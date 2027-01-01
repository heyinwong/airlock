"""Tests for sub-millisecond window/notification blackout tracker and ONNX BIOES Viterbi."""

from __future__ import annotations

import numpy as np
import pytest

from airlock.capture.window_tracker import (
    WindowRecord,
    compute_protected_window_regions,
    subtract_occluders,
)
from airlock.privacy.openai_filter import (
    OptionalOpenAIPrivacyFilter,
    _build_bioes_transition_matrix,
    extract_spans_from_bioes,
    is_onnx_privacy_filter_installed,
    resolve_local_openai_filter_snapshot,
    viterbi_decode_bioes,
)
from airlock.types import Rect


def test_notification_banner_and_sensitive_app_zorder_occlusion():
    screen = Rect(0, 0, 1512, 982)
    windows = [
        # Airlock's own overlay window (must be excluded)
        WindowRecord(window_id=999, owner_name="Airlock", layer=25, alpha=1.0, bounds=screen),
        # Pop-up macOS notification banner in top-right (layer 20, floats above all apps)
        WindowRecord(
            window_id=101,
            owner_name="NotificationCenter",
            layer=20,
            alpha=1.0,
            bounds=Rect(1140, 40, 344, 86),
        ),
        # Frontmost VS Code window covering the left/center
        WindowRecord(
            window_id=201,
            owner_name="Code",
            layer=0,
            alpha=1.0,
            bounds=Rect(100, 100, 800, 700),
        ),
        # 1Password peeking out to the right of VS Code (x=600..1100 -> exposed strip x=900..1100!)
        WindowRecord(
            window_id=202,
            owner_name="1Password",
            layer=0,
            alpha=1.0,
            bounds=Rect(600, 200, 500, 400),
        ),
        # Messages completely hidden behind VS Code (must NOT blur VS Code!)
        WindowRecord(
            window_id=203,
            owner_name="Messages",
            layer=0,
            alpha=1.0,
            bounds=Rect(200, 200, 400, 300),
        ),
    ]

    regions = compute_protected_window_regions(
        windows,
        overlay_quartz_rect=screen,
        hide_notifications=True,
        sensitive_app_names={"1Password", "Messages"},
        exclude_window_ids={999},
    )

    labels = [lbl for _, lbl in regions]
    assert "NOTIFICATION" in labels
    assert "1Password" in labels
    assert "Messages" not in labels  # 100% occluded behind VS Code

    # Exposed 1Password strip must start at x=900 (strictly right of VS Code x2=900!)
    op_rect = next(r for r, lbl in regions if lbl == "1Password")
    assert op_rect.x == pytest.approx(900.0)
    assert op_rect.width == pytest.approx(200.0)
    assert op_rect.y == pytest.approx(200.0)
    assert op_rect.height == pytest.approx(400.0)


def test_subtract_occluders_splits_partial_overlap_cleanly():
    target = Rect(0, 0, 200, 200)
    occ = Rect(0, 0, 200, 120)
    rem = subtract_occluders(target, [occ])
    assert rem == [Rect(0, 120, 200, 80)]


def test_bioes_viterbi_constraints_and_whitespace_trim():
    id2label = [
        "O",
        "B-private_person",
        "I-private_person",
        "E-private_person",
        "S-private_person",
    ]
    trans, start_mask, end_mask = _build_bioes_transition_matrix(id2label)

    # Simulate logits for "Hi Jordan Taylor":
    # Token 0 ("Hi") -> O strongly
    # Token 1 (" Jordan") -> B-private_person
    # Token 2 (" Taylor") -> E-private_person
    logits = np.array(
        [
            [5.0, -5.0, -5.0, -5.0, -5.0],
            [-3.0, 4.0, -5.0, -5.0, -2.0],
            [-3.0, -5.0, -2.0, 4.5, -2.0],
        ],
        dtype=np.float32,
    )
    labels, scores = viterbi_decode_bioes(logits, id2label, trans, start_mask, end_mask)
    assert labels == ["O", "B-private_person", "E-private_person"]

    text = "Hi Jordan Taylor"
    offsets = [(0, 2), (2, 9), (9, 16)]
    spans = extract_spans_from_bioes(text, offsets, labels, scores)
    assert len(spans) == 1
    assert spans[0]["text"] == "Jordan Taylor"  # Leading space stripped cleanly!
    assert spans[0]["start"] == 3
    assert spans[0]["end"] == 16
    assert spans[0]["badge"] == "AI:PERSON"


@pytest.mark.skipif(
    not (is_onnx_privacy_filter_installed() and resolve_local_openai_filter_snapshot() is not None),
    reason="openai/privacy-filter ONNX snapshot not cached locally",
)
def test_openai_privacy_filter_live_onnx_cached():
    det = OptionalOpenAIPrivacyFilter(enabled=True)
    cats = {"PII": True, "Location": True, "Financial": True, "Security": True}
    lines = [
        "my name is Jordan Taylor",
        "my student number is 8891060",
        "I live at 18 Harbour Street, North Wollongong NSW 2500",
        "const config = { retryCount: 3, timeoutMs: 5000 };",
    ]
    res = det.predict(lines, cats, threshold=0.5, block_on_load=True)
    assert res is not None
    assert any(e["text"] == "Jordan Taylor" and e["category"] == "PII" for e in res[0])
    assert any(e["text"] == "8891060" for e in res[1])
    assert any("18 Harbour Street" in e["text"] and e["category"] == "Location" for e in res[2])
    assert res[3] == []
