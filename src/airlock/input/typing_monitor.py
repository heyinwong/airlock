"""Optional listen-only Quartz typing activity monitor with graceful fallback."""

from __future__ import annotations

import threading
import time


class TypingActivityMonitor:
    """Tracks recent keyboard typing bursts without intercepting or logging any key content."""

    def __init__(self, hold_seconds: float = 1.4) -> None:
        self.hold_seconds = float(hold_seconds)
        self.available = False
        self.error: str | None = None
        self._last_activity = 0.0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._callback = None

    def mark_activity(self, timestamp: float | None = None) -> None:
        with self._lock:
            self._last_activity = time.time() if timestamp is None else timestamp

    def is_active(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        with self._lock:
            last = self._last_activity
        return last > 0.0 and (ts - last) <= self.hold_seconds

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_event_tap, daemon=True)
        self._thread.start()

    def _run_event_tap(self) -> None:
        try:
            import Quartz
        except Exception as exc:
            self.error = f"Quartz unavailable: {exc}"
            return

        def callback(proxy, event_type, event, refcon):
            if event_type == Quartz.kCGEventKeyDown:
                self.mark_activity()
            return event

        self._callback = callback
        event_mask = 1 << Quartz.kCGEventKeyDown

        try:
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionListenOnly,
                event_mask,
                self._callback,
                None,
            )
            if tap is None:
                self.error = "Input Monitoring permission not granted; using visual motion fallback."
                return

            source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
            Quartz.CFRunLoopAddSource(
                Quartz.CFRunLoopGetCurrent(),
                source,
                Quartz.kCFRunLoopCommonModes,
            )
            Quartz.CGEventTapEnable(tap, True)
            self.available = True
            Quartz.CFRunLoopRun()
        except Exception as exc:
            self.error = f"Keyboard monitor stopped: {exc}"
