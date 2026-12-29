"""Screen capture backends for Airlock."""

from airlock.capture.base import CaptureBackend, CapturedFrame
from airlock.capture.quartz_capture import (
    QuartzBelowWindowCapture,
    has_screen_recording_permission,
    request_screen_recording_permission,
)
from airlock.capture.sck_capture import ScreenCaptureKitCapture

__all__ = [
    "CaptureBackend",
    "CapturedFrame",
    "QuartzBelowWindowCapture",
    "ScreenCaptureKitCapture",
    "has_screen_recording_permission",
    "request_screen_recording_permission",
]
