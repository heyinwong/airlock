"""Screen capture backends for Airlock."""

from airlock.capture.adaptive import AdaptiveMacCapture
from airlock.capture.base import (
    CaptureBackend,
    CapturedFrame,
    MotionAnalysis,
    analyze_spatial_motion,
)
from airlock.capture.quartz_capture import (
    QuartzBelowWindowCapture,
    has_screen_recording_permission,
    request_screen_recording_permission,
)
from airlock.capture.sck_capture import ScreenCaptureKitCapture

__all__ = [
    "AdaptiveMacCapture",
    "CaptureBackend",
    "CapturedFrame",
    "MotionAnalysis",
    "QuartzBelowWindowCapture",
    "ScreenCaptureKitCapture",
    "analyze_spatial_motion",
    "has_screen_recording_permission",
    "request_screen_recording_permission",
]
