"""Apple Vision OCR and character-span bounding box mapping."""

from airlock.ocr.apple_vision import AppleVisionOCR, numpy_bgr_to_cgimage, pil_to_cgimage
from airlock.ocr.span_mapper import (
    merge_segments_into_lines,
    python_span_to_utf16_nsrange,
    release_line_candidates,
    resolve_span_boxes,
)

__all__ = [
    "AppleVisionOCR",
    "merge_segments_into_lines",
    "numpy_bgr_to_cgimage",
    "pil_to_cgimage",
    "python_span_to_utf16_nsrange",
    "release_line_candidates",
    "resolve_span_boxes",
]
