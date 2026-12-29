"""Privacy-safe local JSONL audit & OCR latency loggers (never logs plaintext secrets)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from airlock.types import FrameTelemetry, RedactionBox


def default_log_dir() -> Path:
    d = Path.home() / ".airlock" / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


class SanitizedAuditLogger:
    """Logs redacted event summaries only — raw sensitive values are never written to disk."""

    def __init__(self, log_dir: str | Path | None = None, enabled: bool = True) -> None:
        self.enabled = enabled
        self.log_dir = Path(log_dir) if log_dir is not None else default_log_dir()
        self.path = self.log_dir / "audit.jsonl"
        self._last_signature: tuple[tuple[str, str, str], ...] = ()

    def log_boxes(self, frame_id: int, boxes: list[RedactionBox]) -> None:
        if not self.enabled or not boxes:
            return
        sig = tuple(sorted((b.category, b.rule_name, b.masked_preview) for b in boxes if not b.is_persisted))
        if not sig or sig == self._last_signature:
            return
        self._last_signature = sig

        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            record = {
                "ts": round(time.time(), 3),
                "frame_id": frame_id,
                "count": len(sig),
                "detections": [
                    {
                        "category": b.category,
                        "rule": b.rule_name,
                        "source": b.source,
                        "confidence": round(b.confidence, 3),
                        "preview": b.masked_preview,
                        "span_level": b.is_span_level,
                    }
                    for b in boxes
                    if not b.is_persisted
                ],
            }
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass


class OcrTimingLogger:
    """Appends lightweight frame latency telemetry for performance profiling."""

    def __init__(self, log_dir: str | Path | None = None, enabled: bool = True) -> None:
        self.enabled = enabled
        self.log_dir = Path(log_dir) if log_dir is not None else default_log_dir()
        self.path = self.log_dir / "ocr_timing.jsonl"

    def log(self, telemetry: FrameTelemetry) -> None:
        if not self.enabled:
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            record = {
                "ts": round(time.time(), 3),
                "frame_id": telemetry.frame_id,
                "ocr_frame_id": telemetry.ocr_frame_id,
                "capture_ms": round(telemetry.capture_ms, 2),
                "ocr_ms": round(telemetry.ocr_ms, 2),
                "analysis_ms": round(telemetry.analysis_ms, 2),
                "line_count": telemetry.line_count,
                "box_count": telemetry.active_box_count,
                "shield_reason": telemetry.shield_reason.value,
                "backend": telemetry.capture_backend,
                "error": telemetry.error,
            }
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass
