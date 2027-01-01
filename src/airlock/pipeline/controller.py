"""Real-time ShieldController coordinating capture, adaptive OCR, fail-closed, and overlay."""

from __future__ import annotations

import queue
import threading
import time
from typing import Any, Callable

from airlock.capture.adaptive import AdaptiveMacCapture
from airlock.capture.base import (
    CaptureBackend,
    CapturedFrame,
    analyze_spatial_motion,
    cgimage_to_gray_thumbnail,
    compute_boxes_motion_score,
)
from airlock.capture.window_tracker import (
    DEFAULT_SENSITIVE_APPS,
    WindowRecord,
    compute_protected_window_regions,
    list_onscreen_windows,
)
from airlock.input.typing_monitor import TypingActivityMonitor
from airlock.ocr.apple_vision import AppleVisionOCR
from airlock.overlay.renderer import OverlayState
from airlock.pipeline.logger import OcrTimingLogger, SanitizedAuditLogger
from airlock.privacy.engine import PrivacyEngine
from airlock.types import (
    FrameTelemetry,
    PrecisionMode,
    Rect,
    RedactionBox,
    RedactionStyle,
    ShieldReason,
)


class ShieldController:
    """Thread-safe orchestrator for Airlock.

    Main-thread methods (``tick_ui``, ``toggle_panic``, ``set_active``, ``set_region``)
    interact safely with ``ClickThroughOverlayWindow``. Heavy Apple Vision OCR and
    privacy scanning run asynchronously on a dedicated daemon worker thread.
    """

    def __init__(
        self,
        overlay: Any,  # ClickThroughOverlayWindow or mock in tests
        capture_backend: CaptureBackend | None = None,
        ocr_engine: AppleVisionOCR | None = None,
        privacy_engine: PrivacyEngine | None = None,
        typing_monitor: TypingActivityMonitor | None = None,
        audit_logger: SanitizedAuditLogger | None = None,
        timing_logger: OcrTimingLogger | None = None,
        motion_threshold: float = 1.8,
        motion_cell_threshold: float = 2.4,
        motion_scene_ratio: float = 0.25,
        masked_box_motion_threshold: float = 1.6,
        static_diff_threshold: float = 0.08,
        local_cell_ocr_threshold: float = 1.5,
        static_heartbeat_seconds: float = 1.2,
        motion_hold_seconds: float = 0.16,
        stale_lag_frames: int = 16,
        ignored_bundle_ids: set[str] | None = None,
        frontmost_app_provider: Callable[[], str | None] | None = None,
        window_list_provider: Callable[[], list[WindowRecord]] | None = None,
    ) -> None:
        self.overlay = overlay
        self.capture = capture_backend or AdaptiveMacCapture()
        self.ocr = ocr_engine or AppleVisionOCR(accurate=True, uses_language_correction=True)
        self.privacy = privacy_engine or PrivacyEngine(profile="developer")
        self.typing_monitor = typing_monitor or TypingActivityMonitor(hold_seconds=1.2)
        self.audit_logger = audit_logger or SanitizedAuditLogger(enabled=True)
        self.timing_logger = timing_logger or OcrTimingLogger(enabled=True)

        self.motion_threshold = motion_threshold
        self.motion_cell_threshold = motion_cell_threshold
        self.motion_scene_ratio = motion_scene_ratio
        self.masked_box_motion_threshold = masked_box_motion_threshold
        self.static_diff_threshold = static_diff_threshold
        self.local_cell_ocr_threshold = local_cell_ocr_threshold
        self.static_heartbeat_seconds = static_heartbeat_seconds
        self.motion_hold_seconds = motion_hold_seconds
        self.stale_lag_frames = stale_lag_frames
        self.ignored_bundle_ids: set[str] = set(ignored_bundle_ids or ())
        self._frontmost_app_provider = frontmost_app_provider
        self._window_list_provider = window_list_provider
        self.curtain_top_inset: float = 0.0

        # User-togglable runtime flags
        self.active: bool = False
        self.panic_active: bool = False
        # Fail-closed live frosted blur while windows drag or scroll (prevents secrets
        # from slipping out from under stationary masks during the ~150ms OCR interval).
        self.motion_shield_enabled: bool = bool(
            self.privacy.settings.get("motion_shield_enabled", True)
        )
        self.hide_notifications: bool = bool(
            self.privacy.settings.get("hide_notifications", True)
        )
        self.sensitive_app_shield_enabled: bool = bool(
            self.privacy.settings.get("sensitive_app_shield_enabled", True)
        )
        self.sensitive_app_names: set[str] = set(
            self.privacy.settings.get("sensitive_app_names", DEFAULT_SENSITIVE_APPS)
        )
        self.typing_shield_enabled: bool = False
        self.style: RedactionStyle = RedactionStyle(
            self.privacy.settings.get("redaction_style", RedactionStyle.FROSTED.value)
        )
        self.show_badges: bool = bool(self.privacy.settings.get("show_badges", True))
        self.show_hud: bool = bool(self.privacy.settings.get("show_hud", True))

        # Internal state
        self._frame_id: int = 0
        self._last_motion_frame_id: int = 0
        self._last_motion_at: float = 0.0
        self._motion_shield_until: float = 0.0
        self._needs_post_motion_ocr: bool = False
        self._last_ocr_submit_at: float = 0.0
        self._prev_thumb = None
        self._latest_frame: CapturedFrame | None = None
        self._last_rendered_boxes: list[RedactionBox] = []
        self._telemetry = FrameTelemetry(capture_backend=self.capture.name)

        self._ocr_queue: queue.Queue[tuple[int, CapturedFrame] | None] = queue.Queue(maxsize=1)
        self._nlp_queue: queue.Queue[list[tuple[str, str]] | None] = queue.Queue(maxsize=1)
        self._results_lock = threading.Lock()
        self._ocr_result: dict[str, Any] = {
            "frame_id": 0,
            "boxes": [],
            "ocr_ms": 0.0,
            "analysis_ms": 0.0,
            "line_count": 0,
            "nlp_box_count": 0,
            "error": None,
        }
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._nlp_thread: threading.Thread | None = None
        self.privacy.semantic_detector.on_ready = self._on_nlp_model_ready
        self.privacy.toxicity_detector.on_ready = self._on_nlp_model_ready

    @property
    def telemetry(self) -> FrameTelemetry:
        return self._telemetry

    def start_worker(self) -> None:
        self._stop_event.clear()
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._worker_thread = threading.Thread(
                target=self._ocr_worker_loop, name="airlock-ocr-worker", daemon=True
            )
            self._worker_thread.start()
        if self._nlp_thread is None or not self._nlp_thread.is_alive():
            self._nlp_thread = threading.Thread(
                target=self._nlp_worker_loop, name="airlock-nlp-worker", daemon=True
            )
            self._nlp_thread.start()

    def stop(self) -> None:
        self.active = False
        self.panic_active = False
        self._stop_event.set()
        for q in (self._ocr_queue, self._nlp_queue):
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except Exception:
                    pass
        if self.overlay is not None:
            self.overlay.hide()

    def set_active(self, enabled: bool) -> None:
        self.active = bool(enabled)
        if self.active:
            self.start_worker()
            self._prev_thumb = None
            with self._results_lock:
                self._ocr_result["frame_id"] = 0
                self._ocr_result["boxes"] = []
                self._ocr_result["error"] = None
            self.privacy.clear_temporal_cache()
            self.overlay.show()
            if self.typing_shield_enabled:
                self.typing_monitor.start()
            # Paint fail-closed warmup immediately before first OCR completes
            self.tick_ui()
        else:
            self.privacy.clear_temporal_cache()
            if not self.panic_active:
                self.overlay.hide()
            else:
                self._paint_panic_immediately()

    def toggle_active(self) -> bool:
        self.set_active(not self.active)
        return self.active

    def set_panic(self, enabled: bool) -> None:
        self.panic_active = bool(enabled)
        if self.panic_active:
            self.overlay.show()
            self._paint_panic_immediately()
        else:
            if self.active:
                self.tick_ui()
            else:
                self.overlay.hide()

    def toggle_panic(self) -> bool:
        self.set_panic(not self.panic_active)
        return self.panic_active

    def set_region(self, quartz_rect: Rect) -> None:
        self.overlay.set_region(quartz_rect)
        self._prev_thumb = None
        self.privacy.clear_temporal_cache()
        with self._results_lock:
            self._ocr_result["frame_id"] = 0
            self._ocr_result["boxes"] = []
        if self.active or self.panic_active:
            self.tick_ui()

    def set_style(self, style: RedactionStyle) -> None:
        self.style = style
        self.privacy.settings["redaction_style"] = style.value
        if self.active:
            self.tick_ui()

    def set_precision_mode(self, mode: PrecisionMode) -> None:
        self.privacy.set_precision_mode(mode)
        self.privacy.clear_temporal_cache()
        self._last_ocr_submit_at = 0.0  # force immediate re-scan

    def set_typing_shield(self, enabled: bool) -> None:
        self.typing_shield_enabled = bool(enabled)
        if enabled:
            self.typing_monitor.start()

    def set_nlp_enabled(self, enabled: bool) -> None:
        self.privacy.set_nlp_enabled(bool(enabled))
        if enabled:
            self.start_worker()
        else:
            self.privacy.clear_temporal_cache()
        self._last_ocr_submit_at = 0.0  # force immediate re-scan

    def set_toxicity_enabled(self, enabled: bool, threshold: float | None = None) -> None:
        self.privacy.set_toxicity_enabled(bool(enabled), threshold=threshold)
        if not enabled:
            self.privacy.clear_temporal_cache()
        self._last_ocr_submit_at = 0.0

    def _on_nlp_model_ready(self) -> None:
        # Trigger an immediate re-scan once GLiNER2 finishes loading in the background
        self._last_ocr_submit_at = 0.0

    def force_rescan(self) -> None:
        self.privacy.clear_temporal_cache()
        self.privacy.clear_semantic_cache()
        self._last_ocr_submit_at = 0.0

    def _frontmost_bundle_id(self) -> str | None:
        if self._frontmost_app_provider is not None:
            return self._frontmost_app_provider()
        try:
            import AppKit

            app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            return str(app.bundleIdentifier()) if app and app.bundleIdentifier() else None
        except Exception:
            return None

    def _should_suppress_unpermitted_ghosting(self) -> bool:
        """Return True when Airlock lacks Screen Recording permission and another app is in front."""
        # Skip when using a mock/fake capture backend in unit tests
        if self.capture.name not in {"quartz_below_window", "screencapturekit"}:
            return False
        from airlock.capture.quartz_capture import has_screen_recording_permission

        if has_screen_recording_permission():
            return False
        try:
            import AppKit

            own_bid = str(AppKit.NSRunningApplication.currentApplication().bundleIdentifier() or "")
            front_bid = self._frontmost_bundle_id() or ""
            # Only allow scanning our own Demo window while Airlock itself is active in front
            return bool(own_bid and front_bid and front_bid != own_bid)
        except Exception:
            return False

    def _paint_panic_immediately(self) -> None:
        self._telemetry.shield_reason = ShieldReason.PANIC
        self.overlay.update_state(
            OverlayState(
                boxes=[],
                style=self.style,
                shield_reason=ShieldReason.PANIC,
                show_badges=self.show_badges,
                show_hud=self.show_hud,
                telemetry=self._telemetry,
                top_inset=self.curtain_top_inset,
            )
        )

    def _submit_latest_frame(self, frame_id: int, frame: CapturedFrame) -> None:
        if self._ocr_queue.full():
            try:
                self._ocr_queue.get_nowait()
            except queue.Empty:
                pass
        try:
            self._ocr_queue.put_nowait((frame_id, frame))
        except queue.Full:
            pass

    def _submit_nlp_candidates(self, candidates: list[tuple[str, str]]) -> None:
        if not candidates or not self.privacy.semantic_detector.enabled:
            return
        if self._nlp_queue.full():
            try:
                self._nlp_queue.get_nowait()
            except queue.Empty:
                pass
        try:
            self._nlp_queue.put_nowait(candidates)
        except queue.Full:
            pass

    def _nlp_worker_loop(self) -> None:
        """Dedicated background worker running local GLiNER2 without ever blocking live OCR/Regex."""
        while not self._stop_event.is_set():
            try:
                candidates = self._nlp_queue.get(timeout=0.3)
            except queue.Empty:
                continue
            if candidates is None:
                break
            if not self.privacy.semantic_detector.enabled:
                continue
            try:
                new_spans = self.privacy.analyze_semantic_candidates(
                    candidates, block_on_load=True
                )
                if new_spans > 0:
                    # Re-scan latest frame immediately so newly discovered NLP masks pop in
                    self._last_ocr_submit_at = 0.0
            except Exception:
                continue

    def _ocr_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._ocr_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if item is None:
                break

            frame_id, frame = item
            try:
                t0 = time.perf_counter()
                lines = self.ocr.recognize_cgimage(
                    frame.cg_image,
                    logical_width=frame.logical_width,
                    logical_height=frame.logical_height,
                    frame_id=frame_id,
                )
                ocr_ms = (time.perf_counter() - t0) * 1000.0

                t1 = time.perf_counter()
                boxes, stats = self.privacy.scan_lines(
                    lines,
                    region_width=frame.logical_width,
                    region_height=frame.logical_height,
                    allow_semantic_inference=False,
                )
                analysis_ms = (time.perf_counter() - t1) * 1000.0

                uncached_sem = stats.get("uncached_semantic_lines") or []
                if uncached_sem and self.privacy.semantic_detector.enabled:
                    self._submit_nlp_candidates(uncached_sem)

                with self._results_lock:
                    self._ocr_result = {
                        "frame_id": frame_id,
                        "boxes": boxes,
                        "ocr_ms": ocr_ms,
                        "analysis_ms": analysis_ms,
                        "line_count": stats.get("line_count", len(lines)),
                        "nlp_box_count": int(stats.get("nlp_span_count", 0)),
                        "error": None,
                    }
                self.audit_logger.log_boxes(frame_id, boxes)
            except Exception as exc:
                with self._results_lock:
                    self._ocr_result["frame_id"] = frame_id
                    self._ocr_result["boxes"] = []
                    self._ocr_result["error"] = str(exc)

    def tick_ui(self) -> FrameTelemetry:
        """Main-thread periodic tick (call at ~15–20 Hz via NSTimer)."""
        now = time.time()

        if self.panic_active:
            self._paint_panic_immediately()
            return self._telemetry

        if not self.active:
            self._telemetry.shield_reason = ShieldReason.PAUSED
            self._telemetry.active_box_count = 0
            return self._telemetry

        # Pause cleanly when frontmost application is explicitly allow-listed (e.g., video player)
        front_bid = self._frontmost_bundle_id()
        if front_bid and front_bid in self.ignored_bundle_ids:
            self._telemetry.shield_reason = ShieldReason.PAUSED
            self._telemetry.active_box_count = 0
            self.overlay.update_state(
                OverlayState(
                    boxes=[],
                    style=self.style,
                    shield_reason=ShieldReason.PAUSED,
                    show_badges=self.show_badges,
                    show_hud=False,
                    telemetry=self._telemetry,
                    top_inset=self.curtain_top_inset,
                )
            )
            return self._telemetry

        # CRITICAL macOS TCC GUARD:
        # Without Screen Recording permission, CGWindowListCreateImage silently omits all other
        # apps (Chrome, VS Code, Zoom) and sees straight through them to Airlock's own Demo window
        # behind them, which would ghost Demo masks on top of Chrome! Detect that and suppress
        # stale self-window masks whenever another app is frontmost without Screen Recording access.
        if self._should_suppress_unpermitted_ghosting():
            self.privacy.clear_temporal_cache()
            with self._results_lock:
                self._ocr_result["boxes"] = []
            self._telemetry.shield_reason = ShieldReason.NONE
            self._telemetry.active_box_count = 0
            self._telemetry.line_count = 0
            self.overlay.update_state(
                OverlayState(
                    boxes=[],
                    style=self.style,
                    shield_reason=ShieldReason.NONE,
                    show_badges=self.show_badges,
                    show_hud=self.show_hud,
                    telemetry=self._telemetry,
                    top_inset=self.curtain_top_inset,
                )
            )
            return self._telemetry

        t_cap = time.perf_counter()
        frame = self.capture.grab(
            self.overlay.quartz_rect,
            exclude_window_id=self.overlay.window_number,
        )
        capture_ms = (time.perf_counter() - t_cap) * 1000.0

        motion_score = 0.0
        if frame is not None:
            self._frame_id += 1
            self._latest_frame = frame
            thumb = cgimage_to_gray_thumbnail(frame.cg_image)
            motion = analyze_spatial_motion(
                self._prev_thumb,
                thumb,
                cell_threshold=self.motion_cell_threshold,
                scene_ratio_threshold=self.motion_scene_ratio,
                overall_threshold=self.motion_threshold,
            )
            box_motion = compute_boxes_motion_score(
                self._prev_thumb,
                thumb,
                [b.rect for b in self._last_rendered_boxes],
                frame.logical_width,
                frame.logical_height,
            )
            motion_score = max(motion.overall_mean, box_motion)
            self._prev_thumb = thumb

            masked_moved = box_motion >= self.masked_box_motion_threshold
            already_shielding_motion = (
                self.motion_shield_enabled
                and (now < self._motion_shield_until or self._needs_post_motion_ocr)
            )
            # While already blurred from a drag/scroll, keep the blur smoothly held as long as
            # >=2 grid cells (>=12.5% of region) are still moving (so slow drags never flicker,
            # while an unrelated single-corner video <=6.25% still lets the blur lift cleanly).
            continuing_drag = (
                already_shielding_motion
                and motion.active_cell_ratio >= 0.125
                and motion.overall_mean >= 0.8
            )
            motion_triggered = motion.is_scene_transition or masked_moved or continuing_drag

            if motion_triggered:
                # Immediately drop stale mask boxes so old masks never ghost at old coordinates
                self.privacy.clear_temporal_cache()
                with self._results_lock:
                    self._ocr_result["boxes"] = []
                if self.motion_shield_enabled:
                    self._last_motion_frame_id = self._frame_id
                    self._last_motion_at = now
                    self._motion_shield_until = now + self.motion_hold_seconds
                    self._needs_post_motion_ocr = True

            # Adaptive OCR submission:
            # - While actively dragging/scrolling under blur, throttle OCR slightly (0.25s) so the
            #   worker stays free to immediately scan the first sharp settled frame on release.
            # - On the very first calm frame after motion stops, submit immediately!
            with self._results_lock:
                last_ocr_fid = int(self._ocr_result["frame_id"])
            if self._needs_post_motion_ocr and not motion_triggered:
                self._submit_latest_frame(self._frame_id, frame)
                self._last_ocr_submit_at = now
                self._needs_post_motion_ocr = False
            elif motion_triggered and self.motion_shield_enabled:
                if (now - self._last_ocr_submit_at) >= 0.25:
                    self._submit_latest_frame(self._frame_id, frame)
                    self._last_ocr_submit_at = now
            else:
                needs_scan = (
                    last_ocr_fid == 0
                    or motion.overall_mean >= self.static_diff_threshold
                    or motion.max_cell_mean >= self.local_cell_ocr_threshold
                    or (now - self._last_ocr_submit_at) >= self.static_heartbeat_seconds
                )
                if needs_scan:
                    self._submit_latest_frame(self._frame_id, frame)
                    self._last_ocr_submit_at = now

        with self._results_lock:
            ocr_fid = int(self._ocr_result["frame_id"])
            boxes: list[RedactionBox] = list(self._ocr_result["boxes"])
            ocr_ms = float(self._ocr_result["ocr_ms"])
            analysis_ms = float(self._ocr_result["analysis_ms"])
            line_count = int(self._ocr_result["line_count"])
            nlp_box_count = int(self._ocr_result.get("nlp_box_count", 0))
            ocr_error = self._ocr_result["error"]

        ocr_warming = ocr_fid == 0
        # Keep fail-closed blur up until Apple Vision finishes scanning a frame at or after
        # the last detected movement (capped at 1.8s so it can never get stuck).
        ocr_stale = (
            self.motion_shield_enabled
            and self._last_motion_frame_id > 0
            and ocr_fid < self._last_motion_frame_id
            and (now - self._last_motion_at) < 1.8
        )
        motion_active = self.motion_shield_enabled and now < self._motion_shield_until
        typing_active = self.typing_shield_enabled and self.typing_monitor.is_active(now)

        if ocr_error:
            reason = ShieldReason.OCR_ERROR
        elif ocr_warming:
            reason = ShieldReason.WARMUP
        elif typing_active:
            reason = ShieldReason.TYPING
        elif motion_active:
            reason = ShieldReason.MOTION
        elif ocr_stale:
            reason = ShieldReason.SYNC_LAG
        else:
            reason = ShieldReason.NONE

        if reason == ShieldReason.NONE:
            self._last_rendered_boxes = list(boxes)
        elif reason not in (ShieldReason.MOTION, ShieldReason.SYNC_LAG):
            self._last_rendered_boxes = []

        # Sub-millisecond zero-OCR window & notification banner blackout (30 Hz)
        window_blur_rects: list[tuple[Rect, str]] = []
        if reason == ShieldReason.NONE and (
            self.hide_notifications or self.sensitive_app_shield_enabled
        ):
            # Only query real macOS WindowServer when using a real capture backend or injected mock
            if self._window_list_provider is not None:
                win_list = self._window_list_provider()
            elif self.capture.name in {"quartz_below_window", "screencapturekit"}:
                win_list = list_onscreen_windows()
            else:
                win_list = []

            if win_list:
                exclude_ids = {int(getattr(self.overlay, "window_number", 0))}
                window_blur_rects = compute_protected_window_regions(
                    win_list,
                    self.overlay.quartz_rect,
                    hide_notifications=self.hide_notifications,
                    sensitive_app_names=(
                        self.sensitive_app_names if self.sensitive_app_shield_enabled else set()
                    ),
                    exclude_window_ids=exclude_ids,
                )

        self._telemetry = FrameTelemetry(
            frame_id=self._frame_id,
            ocr_frame_id=ocr_fid,
            capture_ms=capture_ms,
            ocr_ms=ocr_ms,
            analysis_ms=analysis_ms,
            motion_score=motion_score,
            active_box_count=len(boxes) + len(window_blur_rects),
            line_count=line_count,
            shield_reason=reason,
            capture_backend=self.capture.name,
            nlp_status=self.privacy.semantic_detector.status,
            nlp_box_count=nlp_box_count,
            error=ocr_error,
        )

        # Pass below-window CGImage for MOSAIC boxes, window blackout blur, OR live frosted curtains
        needs_src_img = self._latest_frame is not None and (
            self.style == RedactionStyle.MOSAIC
            or bool(window_blur_rects)
            or reason
            in (
                ShieldReason.MOTION,
                ShieldReason.SYNC_LAG,
                ShieldReason.WARMUP,
                ShieldReason.TYPING,
            )
        )
        src_img = self._latest_frame.cg_image if needs_src_img else None
        src_w = self._latest_frame.pixel_width if self._latest_frame is not None else 0
        src_h = self._latest_frame.pixel_height if self._latest_frame is not None else 0

        self.overlay.update_state(
            OverlayState(
                boxes=[] if reason != ShieldReason.NONE else boxes,
                window_blur_rects=[] if reason != ShieldReason.NONE else window_blur_rects,
                style=self.style,
                shield_reason=reason,
                show_badges=self.show_badges,
                show_hud=self.show_hud,
                source_cg_image=src_img,
                source_pixel_width=src_w,
                source_pixel_height=src_h,
                telemetry=self._telemetry,
                top_inset=self.curtain_top_inset,
            )
        )
        if ocr_fid > 0 and self._frame_id % 20 == 0:
            self.timing_logger.log(self._telemetry)

        return self._telemetry
