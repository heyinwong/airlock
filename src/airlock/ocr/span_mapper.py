"""Word/character-span coordinate mapping using Apple Vision boundingBoxForRange_error_."""

from __future__ import annotations

import hashlib
import re

from airlock.coords import merge_overlapping_rects, vision_norm_to_local_top_left
from airlock.types import OCRLine, OCRSegment, Rect


def normalize_ocr_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def build_line_cache_key(normalized_text: str, box: Rect) -> str:
    coarse = f"{int(box.x / 20)}:{int(box.y / 20)}:{int(box.width / 20)}:{int(box.height / 20)}"
    return hashlib.md5(f"{normalized_text}|{coarse}".encode("utf-8")).hexdigest()[:16]


def python_span_to_utf16_nsrange(text: str, start: int, end: int) -> tuple[int, int]:
    """Convert Python character slice [start, end) to Objective-C UTF-16 NSRange (loc, len).

    Apple Foundation's ``NSString`` indexes by UTF-16 code units; surrogate-pair characters
    such as emojis occupy 2 UTF-16 units in Objective-C even though Python ``len()`` is 1.
    """
    n = len(text)
    s = min(max(int(start), 0), n)
    e = min(max(int(end), s), n)
    utf16_loc = len(text[:s].encode("utf-16-le")) // 2
    utf16_len = len(text[s:e].encode("utf-16-le")) // 2
    return utf16_loc, utf16_len


def _interpolate_subrect(seg_box: Rect, text_len: int, local_start: int, local_end: int) -> Rect:
    """Fallback proportional horizontal slice when VNRecognizedText candidate is unavailable."""
    if text_len <= 0 or local_end <= local_start:
        return seg_box
    frac_start = max(0.0, min(1.0, local_start / text_len))
    frac_end = max(frac_start, min(1.0, local_end / text_len))
    x = seg_box.x + seg_box.width * frac_start
    w = max(seg_box.width * (frac_end - frac_start), 2.0)
    return Rect(x=x, y=seg_box.y, width=w, height=seg_box.height)


def _enclosing_word_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Find the whitespace-delimited token enclosing [start, end) inside text."""
    n = len(text)
    s = min(max(start, 0), n)
    e = min(max(end, s), n)
    ws = s
    while ws > 0 and not text[ws - 1].isspace():
        ws -= 1
    we = e
    while we < n and not text[we].isspace():
        we += 1
    return ws, we


def _vision_range_rect(
    candidate,
    seg_text: str,
    local_start: int,
    local_end: int,
    region_width: float,
    region_height: float,
) -> Rect | None:
    """Query Apple Vision VNRecognizedText.boundingBoxForRange_error_ safely.

    Apple Vision sometimes snaps ``boundingBoxForRange_error_`` to whitespace-delimited
    word boundaries for space-less tokens (e.g., ``OPENAI_API_KEY=sk-proj-...`` or
    ``postgres://user:pass@host``). When the requested span is a strict sub-slice of a
    single space-less word and Vision returns the full enclosing word box, we refine the
    horizontal slice proportionally *inside* Vision's exact word box so the key name
    remains readable while the secret value is surgically masked.
    """
    if candidate is None or local_end <= local_start:
        return None

    from Foundation import NSMakeRange

    def _query_raw(s: int, e: int) -> Rect | None:
        utf16_loc, utf16_len = python_span_to_utf16_nsrange(seg_text, s, e)
        if utf16_len <= 0:
            return None
        try:
            ns_range = NSMakeRange(utf16_loc, utf16_len)
            rect_obs, error = candidate.boundingBoxForRange_error_(ns_range, None)
            if error is not None or rect_obs is None:
                return None
            bbox = rect_obs.boundingBox()
            r = vision_norm_to_local_top_left(
                float(bbox.origin.x),
                float(bbox.origin.y),
                float(bbox.size.width),
                float(bbox.size.height),
                region_width,
                region_height,
            )
            if r.width < 1.0 or r.height < 1.0:
                return None
            return r
        except Exception:
            return None

    span_rect = _query_raw(local_start, local_end)
    if span_rect is None:
        return None

    # Check if [local_start, local_end) is a strict sub-slice of a single whitespace-free word
    word_start, word_end = _enclosing_word_bounds(seg_text, local_start, local_end)
    word_len = word_end - word_start
    span_len = local_end - local_start
    if word_len > span_len and not any(ch.isspace() for ch in seg_text[word_start:word_end]):
        word_rect = _query_raw(word_start, word_end)
        if word_rect is not None and word_rect.width > 0:
            # If Vision snapped back to the whole enclosing word (>= 92% of word width),
            # proportionally slice within Vision's exact word box.
            expected_ratio = span_len / word_len
            actual_ratio = span_rect.width / word_rect.width
            if actual_ratio >= 0.92 and expected_ratio <= 0.85:
                return _interpolate_subrect(
                    word_rect,
                    word_len,
                    local_start - word_start,
                    local_end - word_start,
                )

    return span_rect


def resolve_span_boxes(
    line: OCRLine,
    span_start: int,
    span_end: int,
    region_width: float,
    region_height: float,
    pad_x: float = 3.0,
    pad_y: float = 2.0,
) -> tuple[list[Rect], bool]:
    """Resolve a character span [span_start, span_end) in OCRLine.text to screen-local rects.

    Returns ``(rects, is_span_level)``. Uses Apple Vision's native ``boundingBoxForRange_error_``
    when the transient ``VNRecognizedText`` candidate is attached, falling back to proportional
    horizontal interpolation if unavailable.
    """
    if span_end <= span_start or not line.segments:
        fallback = line.box.expanded(pad_x, pad_y).clamped(region_width, region_height)
        return ([fallback], False)

    resolved: list[Rect] = []
    used_vision_exact = False

    for seg in line.segments:
        overlap_start = max(span_start, seg.char_start)
        overlap_end = min(span_end, seg.char_end)
        if overlap_end <= overlap_start:
            continue

        local_start = overlap_start - seg.char_start
        local_end = overlap_end - seg.char_start

        exact_rect = _vision_range_rect(
            seg.candidate,
            seg.text,
            local_start,
            local_end,
            region_width,
            region_height,
        )
        if exact_rect is not None:
            used_vision_exact = True
            r = exact_rect
        else:
            r = _interpolate_subrect(seg.box, len(seg.text), local_start, local_end)

        padded = r.expanded(pad_x, pad_y).clamped(region_width, region_height)
        if padded.width >= 1.0 and padded.height >= 1.0:
            resolved.append(padded)

    if not resolved:
        fallback = line.box.expanded(pad_x, pad_y).clamped(region_width, region_height)
        return ([fallback], False)

    merged = merge_overlapping_rects(resolved, margin=max(pad_x + 2.0, 4.0))
    return (merged, used_vision_exact or len(merged) > 0)


def merge_segments_into_lines(segments: list[OCRSegment], frame_id: int) -> list[OCRLine]:
    """Group horizontally adjacent same-row OCRSegments into OCRLines while preserving span offsets."""
    if not segments:
        return []

    ordered = sorted(
        segments,
        key=lambda seg: (seg.box.y + seg.box.height * 0.5, seg.box.x),
    )

    groups: list[OCRLine] = []
    for seg in ordered:
        text = seg.text.strip()
        if not text:
            continue
        seg_cy = seg.box.y + seg.box.height * 0.5

        placed = False
        for grp in groups:
            g_cy = grp.box.y + grp.box.height * 0.5
            horizontal_gap = seg.box.x - grp.box.x2
            same_row = abs(seg_cy - g_cy) <= max(seg.box.height, grp.box.height) * 0.65
            # Merge adjacent tokens on the same visual row (avoid swallowing far-right columns)
            mergeable_gap = -max(seg.box.height, 8.0) <= horizontal_gap <= max(
                40.0, min(seg.box.width, grp.box.width) * 1.5
            )
            if same_row and mergeable_gap:
                sep = " " if grp.text else ""
                char_start = len(grp.text) + len(sep)
                char_end = char_start + len(text)
                grp.text = f"{grp.text}{sep}{text}"
                grp.normalized_text = normalize_ocr_text(grp.text)
                grp.box = grp.box.union(seg.box)
                grp.segments.append(
                    OCRSegment(
                        text=text,
                        char_start=char_start,
                        char_end=char_end,
                        box=seg.box,
                        candidate=seg.candidate,
                        confidence=seg.confidence,
                    )
                )
                placed = True
                break

        if not placed:
            norm = normalize_ocr_text(text)
            if not norm:
                continue
            groups.append(
                OCRLine(
                    frame_id=frame_id,
                    text=text,
                    normalized_text=norm,
                    box=seg.box,
                    segments=[
                        OCRSegment(
                            text=text,
                            char_start=0,
                            char_end=len(text),
                            box=seg.box,
                            candidate=seg.candidate,
                            confidence=seg.confidence,
                        )
                    ],
                )
            )

    # Deduplicate near-identical overlapping observations (e.g., from OCR retry pass)
    deduped: list[OCRLine] = []
    seen_buckets: dict[str, list[OCRLine]] = {}
    for line in groups:
        bucket = seen_buckets.setdefault(line.normalized_text, [])
        duplicate = False
        for other in bucket:
            if (
                abs(line.box.x - other.box.x) <= 18.0
                and abs(line.box.y - other.box.y) <= 18.0
                and abs(line.box.width - other.box.width) <= 20.0
                and abs(line.box.height - other.box.height) <= 20.0
            ):
                duplicate = True
                break
        if not duplicate:
            line.cache_key = build_line_cache_key(line.normalized_text, line.box)
            bucket.append(line)
            deduped.append(line)

    return deduped


def release_line_candidates(lines: list[OCRLine]) -> None:
    """Release transient Objective-C VNRecognizedText references after span mapping."""
    for line in lines:
        for seg in line.segments:
            seg.candidate = None
