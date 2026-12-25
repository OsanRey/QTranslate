"""Reliable Windows global hotkeys backed by RegisterHotKey."""

from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes


WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000
PM_REMOVE = 0x0001

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

MAPVK_VSC_TO_VK_EX = 3

HOTKEY_IDS = {
    "translation": 0x5151,
    "ocr": 0x5152,
}

MODIFIER_NAMES = {
    "alt": MOD_ALT,
    "left alt": MOD_ALT,
    "right alt": MOD_ALT,
    "alt gr": MOD_ALT | MOD_CONTROL,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "left ctrl": MOD_CONTROL,
    "right ctrl": MOD_CONTROL,
    "left control": MOD_CONTROL,
    "right control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "left shift": MOD_SHIFT,
    "right shift": MOD_SHIFT,
    "windows": MOD_WIN,
    "win": MOD_WIN,
    "left windows": MOD_WIN,
    "right windows": MOD_WIN,
}

VIRTUAL_KEYS = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "pause": 0x13,
    "caps lock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "page up": 0x21,
    "page down": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "print screen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "num lock": 0x90,
    "scroll lock": 0x91,
}


def _keys_from_spec(spec):
    if isinstance(spec, str):
        return [key.strip() for key in spec.split("+") if key.strip()]
    if isinstance(spec, (tuple, list)):
        return list(spec)
    raise ValueError("Неподдерживаемый формат горячей клавиши")


def hotkey_to_win32(spec):
    if os.name != "nt":
        raise OSError("Глобальные горячие клавиши доступны только в Windows")
    modifiers = MOD_NOREPEAT
    trigger = None
    for key in _keys_from_spec(spec):
        normalized = key.strip().casefold() if isinstance(key, str) else key
        if isinstance(normalized, str) and normalized in MODIFIER_NAMES:
            modifiers |= MODIFIER_NAMES[normalized]
            continue
        if trigger is not None:
            raise ValueError("Горячая клавиша должна содержать одну основную клавишу")
        trigger = key
    if trigger is None:
        raise ValueError("Не указана основная клавиша")

    user32 = ctypes.windll.user32
    if isinstance(trigger, int):
        virtual_key = user32.MapVirtualKeyW(trigger, MAPVK_VSC_TO_VK_EX)
    else:
        name = trigger.strip().casefold()
        virtual_key = VIRTUAL_KEYS.get(name, 0)
        if not virtual_key and name.startswith("f") and name[1:].isdigit():
            number = int(name[1:])
            if 1 <= number <= 24:
                virtual_key = 0x6F + number
        if (
            not virtual_key
            and len(name) == 1
            and name.isascii()
            and name.isalnum()
        ):
            virtual_key = ord(name.upper())
        if not virtual_key and len(trigger.strip()) == 1:
            mapped = user32.VkKeyScanW(trigger.strip())
            if mapped != -1:
                virtual_key = mapped & 0xFF
        if not virtual_key:
            try:
                import keyboard

                scan_codes = keyboard.key_to_scan_codes(name)
                if scan_codes:
                    virtual_key = user32.MapVirtualKeyW(
                        scan_codes[0], MAPVK_VSC_TO_VK_EX
                    )
            except (ImportError, TypeError, ValueError):
                pass
    if not virtual_key:
        raise ValueError(f"Windows не распознала клавишу: {trigger}")
    return modifiers, virtual_key


class HotkeyPressGate:
    """Merge native messages and sampled presses without repeating a hold."""

    def __init__(self, initially_down=False):
        self.down = initially_down
        self.blocked = initially_down
        self.last_fire = float("-inf")

    def update(self, down, native=False, now=None):
        now = time.monotonic() if now is None else now
        rising = down and not self.down
        self.down = down
        if not down:
            self.blocked = False
        if not (native or rising) or self.blocked:
            return False
        if down:
            self.blocked = True
        # A delayed WM_HOTKEY can arrive after the polled key was released.
        if now - self.last_fire < 0.25:
            return False
        self.last_fire = now
        return True


def chord_is_down(user32, modifiers, virtual_key):
    down = lambda key: bool(user32.GetAsyncKeyState(key) & 0x8000)
    actual = ((MOD_CONTROL if down(0x11) else 0)
              | (MOD_SHIFT if down(0x10) else 0)
              | (MOD_ALT if down(0x12) else 0)
              | (MOD_WIN if down(0x5B) or down(0x5C) else 0))
    return actual == (modifiers & ~MOD_NOREPEAT) and down(virtual_key)


def instant_hotkey_to_win32(spec):
    keys = _keys_from_spec(spec)
    if keys and all(isinstance(key, str) and key.casefold() in MODIFIER_NAMES for key in keys):
        modifiers = 0
        for key in keys:
            modifiers |= MODIFIER_NAMES[key.casefold()]
        return modifiers, None
    return hotkey_to_win32(spec)


def instant_hotkey_is_down(spec):
    modifiers, key = instant_hotkey_to_win32(spec)
    user32 = ctypes.windll.user32
    if key is not None:
        return chord_is_down(user32, modifiers, key)
    groups = ((MOD_CONTROL, (0x11,)), (MOD_SHIFT, (0x10,)),
              (MOD_ALT, (0x12,)), (MOD_WIN, (0x5B, 0x5C)))
    return all(any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in keys)
               for mask, keys in groups if modifiers & mask)


class Win32HotkeyManager:
    def __init__(self):
        self._registrations = {}
        self._lock = threading.RLock()

    def register(self, name, spec, callback):
        hotkey_id = HOTKEY_IDS[name]
        modifiers, virtual_key = hotkey_to_win32(spec)
        self.unregister(name)

        state = {
            "ready": threading.Event(),
            "registered": False,
            "error": None,
            "thread_id": None,
            "stop": threading.Event(),
        }

        def listener():
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            state["thread_id"] = kernel32.GetCurrentThreadId()
            message = wintypes.MSG()
            # Force creation of this thread's message queue before another
            # thread may attempt to post WM_QUIT during unregister().
            user32.PeekMessageW(
                ctypes.byref(message), None, 0, 0, PM_NOREMOVE
            )
            if not user32.RegisterHotKey(
                None, hotkey_id, modifiers, virtual_key
            ):
                state["error"] = ctypes.WinError(kernel32.GetLastError())
                state["ready"].set()
                return
            state["registered"] = True
            gate = HotkeyPressGate(chord_is_down(user32, modifiers, virtual_key))
            state["ready"].set()
            try:
                while not state["stop"].is_set():
                    native = False
                    while user32.PeekMessageW(
                        ctypes.byref(message), None, 0, 0, PM_REMOVE
                    ):
                        if message.message == WM_QUIT:
                            state["stop"].set()
                            break
                        if message.message == WM_HOTKEY and message.wParam == hotkey_id:
                            native = True
                    if state["stop"].is_set():
                        break
                    down = chord_is_down(user32, modifiers, virtual_key)
                    # OCR gets an independent fallback when a foreground game
                    # prevents delivery of WM_HOTKEY. Both paths share a gate.
                    fire = gate.update(down, native) if name == "ocr" else native
                    if fire:
                        try:
                            callback()
                        except Exception:
                            pass
                    state["stop"].wait(0.015)
            finally:
                user32.UnregisterHotKey(None, hotkey_id)
                state["registered"] = False

        thread = threading.Thread(
            target=listener,
            name=f"QTranslateHotkey-{name}",
            daemon=True,
        )
        state["thread"] = thread
        with self._lock:
            self._registrations[name] = state
        thread.start()
        if not state["ready"].wait(2):
            self.unregister(name)
            raise RuntimeError("Windows не ответила при регистрации хоткея")
        if state["error"] is not None:
            with self._lock:
                self._registrations.pop(name, None)
            raise RuntimeError(
                f"Не удалось зарегистрировать {name}: {state['error']}"
            )
        return name

    def unregister(self, name):
        with self._lock:
            state = self._registrations.pop(name, None)
        if state is None:
            return
        state["stop"].set()
        thread_id = state.get("thread_id")
        thread = state.get("thread")
        if thread_id and thread and thread.is_alive():
            ctypes.windll.user32.PostThreadMessageW(
                thread_id, WM_QUIT, 0, 0
            )
            thread.join(timeout=1)

    def is_alive(self, name):
        with self._lock:
            state = self._registrations.get(name)
        return bool(
            state
            and state.get("registered")
            and state.get("thread")
            and state["thread"].is_alive()
        )

    def close(self):
        for name in tuple(HOTKEY_IDS):
            self.unregister(name)
