"""Zero-Accessibility-permission global hotkeys on macOS via Carbon HIToolbox RegisterEventHotKey.

Why Carbon HIToolbox instead of CGEventTap / pynput?
- ``RegisterEventHotKey`` works system-wide across all apps & full-screen Spaces WITHOUT
  requiring macOS Accessibility or Input Monitoring permissions.
- It integrates directly into the native AppKit ``NSApplication`` main-thread runloop so
  the emergency Panic Curtain (default ``⌘⇧X``) responds in <16 ms.
"""

from __future__ import annotations

import ctypes
from typing import Callable

# Carbon modifier masks (from Carbon/HIToolbox Events.h)
MOD_CMD = 0x0100      # cmdKey
MOD_SHIFT = 0x0200    # shiftKey
MOD_OPT = 0x0800      # optionKey
MOD_CTRL = 0x1000     # controlKey

# Common macOS virtual keycodes (ANSI US layout)
KEYCODE_MAP: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "p": 35, "l": 37, "k": 40, "space": 49, "esc": 53,
}

_K_EVENT_CLASS_KEYBOARD = int.from_bytes(b"keyb", "big")
_K_EVENT_HOT_KEY_PRESSED = 5
_K_EVENT_PARAM_DIRECT_OBJECT = int.from_bytes(b"----", "big")
_TYPE_EVENT_HOT_KEY_ID = int.from_bytes(b"hkid", "big")
_HOTKEY_SIGNATURE = int.from_bytes(b"ARLK", "big")


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_EVENT_HANDLER_PROC = ctypes.CFUNCTYPE(
    ctypes.c_int32,   # OSStatus
    ctypes.c_void_p,  # EventHandlerCallRef
    ctypes.c_void_p,  # EventRef
    ctypes.c_void_p,  # userData
)


class CarbonHotkeyManager:
    """Registers system-wide macOS hotkeys on the AppKit main runloop."""

    def __init__(self) -> None:
        self._hitoolbox = ctypes.CDLL(
            "/System/Library/Frameworks/Carbon.framework/Versions/A/Frameworks/HIToolbox.framework/HIToolbox"
        )
        self._configure_signatures()
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._hotkey_refs: dict[int, ctypes.c_void_p] = {}
        self._handler_ref = ctypes.c_void_p()
        self._handler_proc: ctypes._FuncPointer | None = None
        self._next_id = 1
        self._installed = False
        self.error: str | None = None

    def _configure_signatures(self) -> None:
        ht = self._hitoolbox
        ht.GetApplicationEventTarget.restype = ctypes.c_void_p
        ht.GetApplicationEventTarget.argtypes = []

        ht.InstallEventHandler.restype = ctypes.c_int32
        ht.InstallEventHandler.argtypes = [
            ctypes.c_void_p,
            _EVENT_HANDLER_PROC,
            ctypes.c_uint32,
            ctypes.POINTER(_EventTypeSpec),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]

        ht.RemoveEventHandler.restype = ctypes.c_int32
        ht.RemoveEventHandler.argtypes = [ctypes.c_void_p]

        ht.RegisterEventHotKey.restype = ctypes.c_int32
        ht.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            _EventHotKeyID,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]

        ht.UnregisterEventHotKey.restype = ctypes.c_int32
        ht.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]

        ht.GetEventParameter.restype = ctypes.c_int32
        ht.GetEventParameter.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]

    def _ensure_handler_installed(self) -> bool:
        if self._installed:
            return True

        def _on_hotkey_event(_call_ref, event_ref, _user_data):
            hk_id = _EventHotKeyID()
            status = self._hitoolbox.GetEventParameter(
                event_ref,
                _K_EVENT_PARAM_DIRECT_OBJECT,
                _TYPE_EVENT_HOT_KEY_ID,
                None,
                ctypes.sizeof(hk_id),
                None,
                ctypes.byref(hk_id),
            )
            if status == 0 and hk_id.signature == _HOTKEY_SIGNATURE:
                cb = self._callbacks.get(int(hk_id.id))
                if cb is not None:
                    try:
                        cb()
                    except Exception:
                        pass
            return 0

        self._handler_proc = _EVENT_HANDLER_PROC(_on_hotkey_event)
        spec = _EventTypeSpec(_K_EVENT_CLASS_KEYBOARD, _K_EVENT_HOT_KEY_PRESSED)
        target = self._hitoolbox.GetApplicationEventTarget()
        status = self._hitoolbox.InstallEventHandler(
            target,
            self._handler_proc,
            1,
            ctypes.byref(spec),
            None,
            ctypes.byref(self._handler_ref),
        )
        if status != 0:
            self.error = f"InstallEventHandler failed with OSStatus={status}"
            return False
        self._installed = True
        return True

    def register(
        self,
        key: str | int,
        modifiers: int,
        callback: Callable[[], None],
    ) -> int | None:
        """Register a global hotkey (e.g. key='x', modifiers=MOD_CMD|MOD_SHIFT)."""
        if not self._ensure_handler_installed():
            return None

        keycode = KEYCODE_MAP[key.lower()] if isinstance(key, str) else int(key)
        hotkey_id_num = self._next_id
        self._next_id += 1

        hk_id = _EventHotKeyID(_HOTKEY_SIGNATURE, hotkey_id_num)
        hk_ref = ctypes.c_void_p()
        target = self._hitoolbox.GetApplicationEventTarget()
        status = self._hitoolbox.RegisterEventHotKey(
            keycode,
            int(modifiers),
            hk_id,
            target,
            0,
            ctypes.byref(hk_ref),
        )
        if status != 0:
            self.error = f"RegisterEventHotKey failed for key={key} with OSStatus={status}"
            return None

        self._callbacks[hotkey_id_num] = callback
        self._hotkey_refs[hotkey_id_num] = hk_ref
        return hotkey_id_num

    def unregister_all(self) -> None:
        for hk_ref in list(self._hotkey_refs.values()):
            try:
                self._hitoolbox.UnregisterEventHotKey(hk_ref)
            except Exception:
                pass
        self._hotkey_refs.clear()
        self._callbacks.clear()
        if self._installed and self._handler_ref.value:
            try:
                self._hitoolbox.RemoveEventHandler(self._handler_ref)
            except Exception:
                pass
            self._installed = False
