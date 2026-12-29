"""Core domain types for Airlock."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class RedactionStyle(str, Enum):
    """Visual mask style painted by the native click-through overlay."""

    FROSTED = "frosted"
    MOSAIC = "mosaic"
    SOLID = "solid"


class PrecisionMode(str, Enum):
    """Granularity of redaction bounding boxes."""

    SPAN = "span"
    LINE = "line"


class ShieldReason(str, Enum):
    """Reasons why the fail-closed full-region privacy curtain is active."""

    NONE = "none"
    PANIC = "panic"
    WARMUP = "warmup"
    MOTION = "motion"
    TYPING = "typing"
    SYNC_LAG = "sync_lag"
    OCR_ERROR = "ocr_error"
    PAUSED = "paused"


@dataclass(frozen=True, slots=True)
class Rect:
    """2D rectangle in a clearly documented coordinate space."""

    x: float
    y: float
    width: float
    height: float

    @property
    def x2(self) -> float:
        return self.x + self.width

    @property
    def y2(self) -> float:
        return self.y + self.height

    @property
    def area(self) -> float:
        return max(self.width, 0.0) * max(self.height, 0.0)

    def expanded(self, pad_x: float, pad_y: float | None = None) -> Rect:
        py = pad_x if pad_y is None else pad_y
        return Rect(
            x=self.x - pad_x,
            y=self.y - py,
            width=self.width + 2.0 * pad_x,
            height=self.height + 2.0 * py,
        )

    def clamped(self, max_width: float, max_height: float) -> Rect:
        x1 = min(max(self.x, 0.0), max_width)
        y1 = min(max(self.y, 0.0), max_height)
        x2 = min(max(self.x2, x1), max_width)
        y2 = min(max(self.y2, y1), max_height)
        return Rect(x=x1, y=y1, width=x2 - x1, height=y2 - y1)

    def intersects(self, other: Rect, margin: float = 0.0) -> bool:
        return not (
            self.x2 + margin < other.x
            or other.x2 + margin < self.x
            or self.y2 + margin < other.y
            or other.y2 + margin < self.y
        )

    def union(self, other: Rect) -> Rect:
        x1 = min(self.x, other.x)
        y1 = min(self.y, other.y)
        x2 = max(self.x2, other.x2)
        y2 = max(self.y2, other.y2)
        return Rect(x=x1, y=y1, width=x2 - x1, height=y2 - y1)


@dataclass(frozen=True, slots=True)
class DisplayInfo:
    """Geometry for a macOS display."""

    display_id: int
    appkit_frame: Rect
    quartz_frame: Rect
    backing_scale: float
    is_primary: bool = False


@dataclass(slots=True)
class OCRSegment:
    """Single Apple Vision observation segment preserved through line merging."""

    text: str
    char_start: int
    char_end: int
    box: Rect  # Overlay-local top-left logical points (or image pixel coords offline)
    candidate: Any = None  # Transient VNRecognizedText reference (cleared after frame scan)
    confidence: float = 1.0


@dataclass(slots=True)
class OCRLine:
    """Normalized OCR line with original segment references for span-level mapping."""

    frame_id: int
    text: str
    normalized_text: str
    box: Rect
    segments: list[OCRSegment] = field(default_factory=list)
    cache_key: str = ""


@dataclass(frozen=True, slots=True)
class DetectionSpan:
    """Character-level sensitive match inside an OCRLine."""

    start: int  # Inclusive Python char index into OCRLine.text
    end: int  # Exclusive Python char index into OCRLine.text
    category: str
    rule_name: str
    source: str  # "deterministic", "semantic_model", etc.
    confidence: float
    matched_text: str = ""
    is_value_only: bool = False


@dataclass(slots=True)
class RedactionBox:
    """Concrete screen-local rectangle ready for overlay rendering."""

    rect: Rect  # Top-left logical points relative to the overlay view
    category: str
    rule_name: str
    source: str
    confidence: float
    cache_key: str = ""
    masked_preview: str = ""
    is_span_level: bool = True
    is_persisted: bool = False


@dataclass(slots=True)
class FrameTelemetry:
    """Per-frame diagnostics for HUD, menu bar, and audit logs."""

    frame_id: int = 0
    ocr_frame_id: int = 0
    capture_ms: float = 0.0
    ocr_ms: float = 0.0
    analysis_ms: float = 0.0
    motion_score: float = 0.0
    active_box_count: int = 0
    line_count: int = 0
    shield_reason: ShieldReason = ShieldReason.NONE
    capture_backend: str = "quartz_below_window"
    nlp_status: str = "off"  # "off" | "loading" | "ready" | "unavailable" | "error"
    nlp_box_count: int = 0
    error: str | None = None
