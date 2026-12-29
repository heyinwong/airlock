"""Tests for P1 Apple Vision zero-copy OCR and UTF-16 word/span-level bounding boxes."""

import pytest
from PIL import Image, ImageDraw, ImageFont

from airlock.ocr.span_mapper import (
    python_span_to_utf16_nsrange,
    release_line_candidates,
    resolve_span_boxes,
)
from airlock.types import OCRLine, OCRSegment, Rect


def _load_font(size: int = 28):
    for path in (
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def test_python_span_to_utf16_nsrange_with_emoji_and_cjk():
    # "🔥" is 1 Python char, 2 UTF-16 code units; "中" is 1 Python char, 1 UTF-16 code unit
    text = "🔥中文 secret@test.au ok"
    idx = text.index("secret@test.au")
    loc, length = python_span_to_utf16_nsrange(text, idx, idx + len("secret@test.au"))
    # "🔥" (2) + "中" (1) + "文" (1) + " " (1) = 5 UTF-16 units
    assert loc == 5
    assert length == len("secret@test.au")


def test_resolve_span_boxes_proportional_fallback_across_merged_segments():
    seg1 = OCRSegment(text="OPENAI_API_KEY=", char_start=0, char_end=15, box=Rect(10, 20, 150, 24))
    seg2 = OCRSegment(text="sk-proj-12345678", char_start=16, char_end=32, box=Rect(165, 20, 160, 24))
    line = OCRLine(
        frame_id=1,
        text="OPENAI_API_KEY= sk-proj-12345678",
        normalized_text="openai_api_key= sk-proj-12345678",
        box=Rect(10, 20, 315, 24),
        segments=[seg1, seg2],
    )
    rects, is_span = resolve_span_boxes(line, 16, 32, region_width=800, region_height=600, pad_x=2, pad_y=1)
    assert is_span is True
    assert len(rects) == 1
    # Should redact ONLY seg2 (x ~ 163..327), NOT seg1 (x=10..160)!
    assert rects[0].x >= 160
    assert rects[0].width < line.box.width * 0.6


@pytest.mark.macos_only
def test_live_apple_vision_word_level_bounding_box_precision():
    """Render a crisp synthetic image and prove Apple Vision boundingBoxForRange_error_
    isolates ONLY the secret token rather than blurring the full line.
    """
    from airlock.ocr.apple_vision import AppleVisionOCR

    img = Image.new("RGB", (1100, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = _load_font(28)

    line1 = "Please email support at alice@example.com before Friday afternoon"
    line2 = "OPENAI_API_KEY=sk-proj-AbCdEf1234567890XyZ"
    draw.text((40, 50), line1, fill=(15, 20, 30), font=font)
    draw.text((40, 140), line2, fill=(15, 20, 30), font=font)

    ocr = AppleVisionOCR(accurate=True, uses_language_correction=False)
    lines = ocr.recognize_pil(img, frame_id=1)
    assert len(lines) >= 2

    email_line = next((ln for ln in lines if "alice@example.com" in ln.text), None)
    key_line = next((ln for ln in lines if "sk-proj-" in ln.text), None)
    assert email_line is not None, f"Email line not found in {[l.text for l in lines]}"
    assert key_line is not None, f"API key line not found in {[l.text for l in lines]}"

    # 1. Email sits in the middle of line 1: span box must be much narrower than full line!
    e_start = email_line.text.index("alice@example.com")
    e_end = e_start + len("alice@example.com")
    e_rects, e_is_span = resolve_span_boxes(
        email_line, e_start, e_end, region_width=1100, region_height=260, pad_x=3, pad_y=2
    )
    assert e_is_span is True
    assert len(e_rects) == 1
    e_box = e_rects[0]
    assert e_box.width < email_line.box.width * 0.45, (
        f"Expected span width << line width, got span={e_box.width:.1f} vs line={email_line.box.width:.1f}"
    )
    # Email is NOT at the start of the line ("Please email support at " comes before it)
    assert e_box.x > email_line.box.x + 180

    # 2. API key value sits to the right of "OPENAI_API_KEY=": key name stays readable!
    k_start = key_line.text.index("sk-proj-")
    k_end = len(key_line.text)
    k_rects, k_is_span = resolve_span_boxes(
        key_line, k_start, k_end, region_width=1100, region_height=260, pad_x=3, pad_y=2
    )
    assert k_is_span is True
    assert len(k_rects) == 1
    k_box = k_rects[0]
    assert k_box.x > key_line.box.x + 150, (
        f"Expected OPENAI_API_KEY= to remain unredacted on left, got k_box.x={k_box.x:.1f} vs line.x={key_line.box.x:.1f}"
    )
    assert k_box.width < key_line.box.width * 0.72

    # Verify ObjC candidate cleanup releases references cleanly
    release_line_candidates(lines)
    assert all(seg.candidate is None for ln in lines for seg in ln.segments)
