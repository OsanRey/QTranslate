import queue
import threading
import time
import os
import ctypes
import re
import json
import sys
import tempfile
import webbrowser
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox
from ctypes import wintypes

try:
    import winreg
except ImportError:
    winreg = None

import customtkinter as ctk
import keyboard
import pyperclip
import pystray
import requests
from deep_translator import GoogleTranslator
from PIL import (
    Image,
    ImageDraw,
    ImageGrab,
    ImageTk,
)
from qtranslate import yandex_tags, yandex_web
from qtranslate.download_window import ModelDownloadWindow, ModelMoveWindow
from qtranslate.toast_window import StatusToast
from qtranslate.text_processing import ocr_text_for_translation, translate_ocr_units, is_bracket_list
from qtranslate.popup_layout import ocr_overlay_popup_width
from qtranslate.ocr_layout import assemble_ocr_groups
from qtranslate.ppocr import PPOCR
from qtranslate.screen_capture import capture_desktop, raise_selection_window
from qtranslate.win32_hotkeys import Win32HotkeyManager, instant_hotkey_to_win32, instant_hotkey_is_down
from qtranslate.model_packs import (
    ModelPackManager,
    application_directory,
    models_storage_has_data,
    move_models_storage,
)
from qtranslate.offline_translator import OfflineTranslator, detect_language_local
from qtranslate.vl_ocr import PaddleVLOCR, VL_PACK_ID, OCR_ENGINES
from qtranslate.local_llm import translate as translate_local_llm
from qtranslate.llm_settings_window import LLMSettingsWindow

ctk.set_appearance_mode("dark")

if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


class CursorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", wintypes.POINT),
    ]


def cursor_is_text_ibeam():
    """Return True only while Windows displays the standard text cursor."""
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    cursor_info = CursorInfo()
    cursor_info.cbSize = ctypes.sizeof(cursor_info)
    if not user32.GetCursorInfo(ctypes.byref(cursor_info)):
        return False
    load_cursor = user32.LoadCursorW
    load_cursor.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    load_cursor.restype = ctypes.c_void_p
    text_cursor = load_cursor(None, ctypes.c_void_p(32513))  # IDC_IBEAM
    return bool(text_cursor) and cursor_info.hCursor == text_cursor


def double_click_limits():
    if os.name != "nt":
        return 0.5, 4, 4
    user32 = ctypes.windll.user32
    return (
        max(0.2, user32.GetDoubleClickTime() / 1000.0),
        max(2, user32.GetSystemMetrics(36)),  # SM_CXDOUBLECLK
        max(2, user32.GetSystemMetrics(37)),  # SM_CYDOUBLECLK
    )

LANGUAGES = {
    "Русский": "ru",
    "Английский": "en",
    "Немецкий": "de",
    "Французский": "fr",
    "Испанский": "es",
    "Украинский": "uk",
}
translation_lock = threading.Lock()
ocr_lock = threading.Lock()
rapidocr_engine = None
rapidocr_engine_lock = threading.Lock()
AUTOSTART_NAME = "SimpleQTranslate"
AUTOSTART_REGISTRY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_DATA_DIRECTORY_NAME = "SimpleQTranslate"
DEFAULT_HOTKEY_SPEC = ("ctrl", 41)
DEFAULT_HOTKEY_LABEL = "Ctrl + ` / Ё"
DEFAULT_OCR_HOTKEY_SPEC = ("ctrl", "shift", 41)
DEFAULT_OCR_HOTKEY_LABEL = "Ctrl + Shift + ` / Ё"

model_pack_manager = ModelPackManager()
offline_translator = OfflineTranslator(model_pack_manager)
vl_ocr = PaddleVLOCR(model_pack_manager)


def resource_path(relative_path):
    """Resolve bundled files both from source and from a PyInstaller build."""
    base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, relative_path)


def normalize_hotkey_spec(spec):
    if isinstance(spec, str):
        keys = spec.split("+")
        if not any(
            key.strip().casefold()
            in {"ё", "`", "~", "grave", "grave accent"}
            for key in keys
        ):
            return spec
    else:
        keys = spec
    if not isinstance(keys, (list, tuple)):
        return spec
    normalized = []
    for key in keys:
        if (
            isinstance(key, str)
            and key.strip().casefold()
            in {"ё", "`", "~", "grave", "grave accent"}
        ):
            normalized.append(41)
        else:
            normalized.append(key.strip() if isinstance(key, str) else key)
    return tuple(normalized)


def modifier_keys_pressed():
    if os.name == "nt":
        return any(
            ctypes.windll.user32.GetAsyncKeyState(virtual_key) & 0x8000
            for virtual_key in (0x10, 0x11, 0x12, 0x5B, 0x5C)
        )
    return any(
        keyboard.is_pressed(key)
        for key in ("ctrl", "alt", "shift", "windows")
    )


def get_rapidocr_engine():
    """One modular detector/recognizer pipeline, created on first OCR request."""
    global rapidocr_engine
    with rapidocr_engine_lock:
        if rapidocr_engine is None:
            rapidocr_engine = PPOCR(resource_path("models"), arrange_detected_ocr_lines)
        return rapidocr_engine


def merge_adjacent_ocr_fragments(fragments):
    merged = ""
    previous_right = None
    for text, left, right in fragments:
        text = text.strip()
        if not text:
            continue
        overlap = 0
        if merged and previous_right is not None and left < previous_right:
            folded_merged = merged.casefold()
            folded_text = text.casefold()
            for size in range(min(12, len(merged), len(text)), 0, -1):
                if folded_merged.endswith(folded_text[:size]):
                    overlap = size
                    break
        remaining = text[overlap:]
        if not remaining:
            previous_right = max(previous_right or right, right)
            continue
        cjk_boundary = bool(
            merged
            and re.search(r"[぀-ヿ㐀-鿿]$", merged)
            and re.match(r"[぀-ヿ㐀-鿿]", remaining)
        )
        separator = "" if not merged or overlap or cjk_boundary else " "
        merged += separator + remaining
        previous_right = max(previous_right or right, right)
    return merged.strip()


def arrange_detected_ocr_lines(selected_texts, boxes):
    """Restore visual lines when the detector split one line into fragments."""
    if not selected_texts or boxes is None:
        return "\n".join(text for text in selected_texts if text).strip()
    items = []
    for text, box in zip(selected_texts, boxes):
        if not text:
            continue
        points = list(box)
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
        top, bottom = min(ys), max(ys)
        items.append(
            {
                "text": text,
                "left": min(xs),
                "right": max(xs),
                "top": top,
                "bottom": bottom,
                "center_y": (top + bottom) / 2,
                "height": max(1.0, bottom - top),
            }
        )
    items.sort(key=lambda item: (item["center_y"], item["left"]))
    groups = []
    for item in items:
        matching_group = None
        for group in groups:
            tolerance = max(item["height"], group["height"]) * 0.55
            if abs(item["center_y"] - group["center_y"]) <= tolerance:
                matching_group = group
                break
        if matching_group is None:
            groups.append(
                {
                    "items": [item],
                    "center_y": item["center_y"],
                    "height": item["height"],
                }
            )
        else:
            matching_group["items"].append(item)
            count = len(matching_group["items"])
            matching_group["center_y"] = (
                matching_group["center_y"] * (count - 1) + item["center_y"]
            ) / count
            matching_group["height"] = max(matching_group["height"], item["height"])
    groups.sort(key=lambda group: group["center_y"])
    return assemble_ocr_groups(groups, merge_adjacent_ocr_fragments)


def rapidocr_recognize(image_path):
    return get_rapidocr_engine().recognize(image_path)


def detect_language_fallback(text):
    lowered = text.lower()
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh-CN"
    if re.search(r"[\u0590-\u05ff]", text):
        return "he"
    if re.search(r"[\u0600-\u06ff]", text):
        return "ar"
    if re.search(r"[\u0900-\u097f]", text):
        return "hi"
    if re.search(r"[\u0e00-\u0e7f]", text):
        return "th"
    if re.search(r"[\u0370-\u03ff]", text):
        return "el"
    if re.search(r"[іїєґ]", lowered):
        return "uk"
    if re.search(r"[а-яё]", lowered):
        return "ru"
    if re.search(r"[äöüß]", lowered):
        return "de"
    if re.search(r"[ñ¿¡]", lowered):
        return "es"
    if re.search(r"[àâçéèêëîïôùûüÿœ]", lowered):
        return "fr"
    if re.search(r"[a-z]", lowered):
        return "en"
    return ""


def looks_like_russian_text(text):
    lowered = text.casefold()
    if re.search(r"[іїєґјљњќѓ]", lowered):
        return False
    words = re.findall(r"[а-яё]+", lowered)
    if not words:
        return False
    score = 0
    if re.search(r"[ыэё]", lowered):
        score += 2
    russian_function_words = {
        "без", "бы", "был", "была", "были", "в", "во", "для", "до",
        "его", "ее", "ещё", "за", "и", "из", "или", "как", "к", "на",
        "не", "но", "мы", "он", "она", "они", "от", "по", "при", "с",
        "со", "у", "что", "это", "я",
    }
    score += min(2, sum(word in russian_function_words for word in words))
    russian_endings = re.compile(
        r"(?:ах|ях|ами|ями|ого|его|ому|ему|ыми|ими|ую|ью|ться|ешь|ёшь)$"
    )
    score += min(3, sum(bool(russian_endings.search(word)) for word in words))
    return score >= 3


def correct_detected_language(text, detected_language):
    language = comparable_language_code(detected_language or "")
    # Короткие русские фразы Yandex Detect иногда помечает как болгарские
    # или македонские. Исправляем только эти близкие ложные срабатывания.
    if language in {"bg", "mk"} and looks_like_russian_text(text):
        return "ru"
    return detected_language or ""


def resolve_translation_direction(text, configured_target):
    try:
        source_language = yandex_detect_language(text)
    except Exception:
        source_language = detect_language_fallback(text)
    source_language = correct_detected_language(text, source_language)
    if comparable_language_code(source_language) == comparable_language_code(
        configured_target
    ):
        target_language = "ru" if configured_target == "en" else "en"
    else:
        target_language = configured_target
    return source_language, target_language


def language_direction_text(source_language, target_language, provider=""):
    language_names = {
        code: name.lower()
        for name, code in LANGUAGES.items()
    }
    source_name = language_names.get(
        source_language,
        source_language or "авто",
    )
    target_name = language_names.get(
        target_language,
        target_language,
    )
    direction = f"{source_name}  →  {target_name}"
    return f"{direction} · {provider}" if provider else direction


def config_path():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = os.path.join(
            os.path.expanduser("~"),
            "AppData",
            "Local",
        )
    return os.path.join(
        local_app_data,
        APP_DATA_DIRECTORY_NAME,
        "config.json",
    )


def autostart_command():
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'

    python_executable = os.path.abspath(sys.executable)
    if os.path.basename(python_executable).lower() == "python.exe":
        pythonw_executable = os.path.join(
            os.path.dirname(python_executable),
            "pythonw.exe",
        )
        if os.path.exists(pythonw_executable):
            python_executable = pythonw_executable
    script_path = os.path.abspath(__file__)
    return f'"{python_executable}" "{script_path}"'


def autostart_is_enabled():
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            AUTOSTART_REGISTRY_PATH,
        ) as registry_key:
            value, _value_type = winreg.QueryValueEx(
                registry_key,
                AUTOSTART_NAME,
            )
        return value == autostart_command()
    except OSError:
        return False


def set_autostart(enabled):
    if winreg is None:
        raise RuntimeError("Автозапуск поддерживается только в Windows")
    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER,
        AUTOSTART_REGISTRY_PATH,
    ) as registry_key:
        if enabled:
            winreg.SetValueEx(
                registry_key,
                AUTOSTART_NAME,
                0,
                winreg.REG_SZ,
                autostart_command(),
            )
        else:
            try:
                winreg.DeleteValue(registry_key, AUTOSTART_NAME)
            except FileNotFoundError:
                pass


def comparable_language_code(language_code):
    return (language_code or "").lower().split("-")[0]


def yandex_web_url(text, source, target):
    url = yandex_web.page_url(text, source, target)
    return url if len(url) <= 2000 else ""


def split_yandex_text(text):
    limit = 1500
    start = 0
    while len(text) - start > limit:
        sample = text[start:start + limit]
        # Prefer complete sentences to a later space in the next sentence.
        for pattern in (r'[.!?。！？][»”")]*\s+|\n+', r'[;,:]\s+', r'\s+'):
            ends = [match.end() for match in re.finditer(pattern, sample)]
            if ends:
                break
        end = start + (ends[-1] if ends else limit)
        yield text[start:end]
        start = end
    if start < len(text):
        yield text[start:]


def yandex_detect_language(text):
    base_url = "https://translate.yandex.net"
    headers = {
        "Referer": "https://translate.yandex.com/",
        "User-Agent": "Mozilla/5.0",
    }
    detected = requests.get(
        f"{base_url}/api/v1/tr.json/detect",
        params={
            "srv": "browser_video_translation",
            "text": text[:256],
        },
        headers=headers,
        timeout=15,
    )
    detected.raise_for_status()
    source_language = detected.json().get("lang")
    if not source_language:
        raise RuntimeError("Yandex не смог определить язык")
    return source_language


def yandex_translate(text, target_language, source_language=None):
    base_url = "https://translate.yandex.net"
    headers = {
        "Referer": "https://translate.yandex.com/",
        "User-Agent": "Mozilla/5.0",
    }
    source_language = source_language or yandex_detect_language(text)
    # A copied prose sentence can include a trailing tag separator.
    text = re.sub(r"(?<=\w)\.,(?=\s*\Z)", ".", text)

    def request_translation(body):
        response = requests.post(
            f"{base_url}/api/v1/tr.json/translate",
            params={
                "srv": "browser_video_translation",
                "lang": f"{source_language}-{target_language}",
            },
            data={"text": body},
            headers=headers,
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 200 or not payload.get("text"):
            raise RuntimeError("Yandex вернул ошибку перевода")
        values = payload["text"]
        expected = len(body) if isinstance(body, list) else 1
        if not isinstance(values, list) or len(values) != expected or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise RuntimeError("Yandex вернул пустой перевод")
        return [value.strip() for value in values]

    translated_parts = []
    prefix, text = yandex_tags.translate_prefix(
        text, request_translation, (source_language, target_language) == ("en", "ru")
    )
    translated_parts.append(prefix)

    for text_part in split_yandex_text(text):
        body = text_part.strip()
        if not body:
            translated_parts.append(text_part)
            continue
        translation = yandex_tags.translate_caption(body, request_translation)
        translated_parts.extend((
            text_part[:len(text_part) - len(text_part.lstrip())],
            translation,
            text_part[len(text_part.rstrip()):],
        ))
    return "".join(translated_parts)


def llm_translate(
    text,
    target_language,
    provider,
    settings,
    auto_reverse=False,
):
    target_name = next(
        name for name, code in LANGUAGES.items() if code == target_language
    )
    if auto_reverse:
        fallback_code = "ru" if target_language == "en" else "en"
        fallback_name = next(
            name for name, code in LANGUAGES.items() if code == fallback_code
        )
        direction = (
            f"Detect the source language. If it is {target_name}, translate "
            f"into {fallback_name}; otherwise translate into {target_name}."
        )
    else:
        direction = f"Translate the user's text into {target_name}."
    system_prompt = (
        f"{direction} Preserve formatting, meaning and punctuation. "
        "Do not explain or show reasoning. Return only the translation."
    )

    return translate_local_llm(text, system_prompt, provider, settings)


def send_native_ctrl_key(key):
    if os.name != "nt":
        keyboard.press_and_release(f"ctrl+{key}")
        return
    user32 = ctypes.windll.user32
    user32.keybd_event(0x11, 0, 0, 0)
    virtual_key = ord(key.upper())
    user32.keybd_event(virtual_key, 0, 0, 0)
    user32.keybd_event(virtual_key, 0, 2, 0)
    user32.keybd_event(0x11, 0, 2, 0)


def monitor_work_area(x, y):
    if os.name != "nt":
        return None

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(MonitorInfo),
    ]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    monitor = user32.MonitorFromPoint(wintypes.POINT(x, y), 2)
    info = MonitorInfo()
    info.cbSize = ctypes.sizeof(info)
    if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    return (
        info.rcWork.left,
        info.rcWork.top,
        info.rcWork.right,
        info.rcWork.bottom,
    )


def cursor_position():
    if os.name != "nt":
        return None
    point = wintypes.POINT()
    if not ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
        return None
    return point.x, point.y


def foreground_text_anchor():
    if os.name != "nt":
        return None

    class GuiThreadInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        ]

    user32 = ctypes.windll.user32
    user32.GetGUIThreadInfo.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(GuiThreadInfo),
    ]
    user32.GetGUIThreadInfo.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.POINT),
    ]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.RECT),
    ]
    user32.GetWindowRect.restype = wintypes.BOOL
    info = GuiThreadInfo()
    info.cbSize = ctypes.sizeof(info)
    if user32.GetGUIThreadInfo(0, ctypes.byref(info)) and info.hwndCaret:
        top_left = wintypes.POINT(info.rcCaret.left, info.rcCaret.top)
        bottom_right = wintypes.POINT(info.rcCaret.right, info.rcCaret.bottom)
        if (
            user32.ClientToScreen(info.hwndCaret, ctypes.byref(top_left))
            and user32.ClientToScreen(info.hwndCaret, ctypes.byref(bottom_right))
        ):
            return (
                top_left.x,
                top_left.y,
                max(top_left.x + 2, bottom_right.x),
                max(top_left.y + 18, bottom_right.y),
            )

    hwnd = user32.GetForegroundWindow()
    window_rect = wintypes.RECT()
    if hwnd and user32.GetWindowRect(hwnd, ctypes.byref(window_rect)):
        center_x = (window_rect.left + window_rect.right) // 2
        center_y = (window_rect.top + window_rect.bottom) // 2
        return center_x, center_y, center_x, center_y
    return None


class SimpleQTranslate(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.withdraw()
        self.results = queue.SimpleQueue()
        self.commands = queue.SimpleQueue()
        self.enabled = True
        self.selection_button_enabled = True
        self.autostart_enabled = autostart_is_enabled()
        self.target_language = "ru"
        self.translator_engine = "Google"
        self.offline_model_id = "nllb_200_600m_int8"
        self.ocr_engine = "rapidocr"
        self.ocr_request_id = 0
        self.ocr_cancel_event = threading.Event()
        self.ocr_result_label = "OCR · PP-OCR"
        self.pending_vl_ocr = False
        self.llm_settings = {
            "LM Studio": {
                "url": "http://127.0.0.1:1234/v1",
                "model": "",
                "disable_thinking": True,
            },
            "Ollama": {
                "url": "http://127.0.0.1:11434",
                "model": "",
                "disable_thinking": True,
            },
        }
        self.hotkey_spec = DEFAULT_HOTKEY_SPEC
        self.hotkey_label = DEFAULT_HOTKEY_LABEL
        self.hotkey_handle = None
        self.ocr_hotkey_spec = DEFAULT_OCR_HOTKEY_SPEC
        self.ocr_hotkey_label = DEFAULT_OCR_HOTKEY_LABEL
        self.ocr_hotkey_handle = None
        self.instant_ocr_key = "alt"
        self.instant_ocr_label = "Alt"
        self.instant_ocr_over_source = False
        self.ocr_preserve_lines = False
        self.hotkey_dialog = None
        self.hotkey_capture_kind = None
        self.settings_lock = threading.Lock()
        self.hotkey_lock = threading.RLock()
        self.hotkey_manager = Win32HotkeyManager()
        self.hotkeys_suspended = False
        self.hotkeys_suspended_since = None
        self.hotkey_watchdog_last_check = time.monotonic()
        self.hotkey_last_rebind = time.monotonic()
        self.llm_dialog = None
        self.llm_provider_widget = None
        self.llm_model_widget = None
        self.llm_model_status = None
        self.llm_think_widget = None
        self.model_download_window = None
        self.model_move_window = None
        self.status_toast = None
        self.tray = None
        self.tray_active_image = None
        self.tray_paused_image = None
        self.popup_visible = False
        self.popup_mode = "translation"
        self.popup_anchor = None
        self.ocr_overlay_mode = False
        self.popup_manually_moved = False
        self.popup_drag_offset = None
        self.mouse_was_down = False
        self.left_mouse_was_down = False
        self.mouse_drag_start = None
        self.mouse_drag_started_as_text = False
        self.last_text_click_time = 0.0
        self.last_text_click_point = None
        self.last_selection_anchor = None
        self.last_selection_time = 0.0
        self.selection_button_window = None
        self.selection_button_anchor = None
        self.selection_button_show_job = None
        self.selection_button_hide_job = None
        self.current_translation = ""
        self.ocr_source_text = ""
        self.ocr_overlay = None
        self.ocr_canvas = None
        self.ocr_frozen_screen = None
        self.ocr_screen_photo = None
        self.ocr_rectangle = None
        self.ocr_start = None
        self.ocr_progress_job = None
        self.ocr_progress_started = 0.0
        self.ocr_progress_frame = 0
        self.virtual_screen = (0, 0, 0, 0)
        self.load_settings()
        self.textbox = ctk.CTkTextbox(
            self,
            width=350,
            height=40,
            wrap="word",
            font=("Arial", 14),
            fg_color="#17191f",
            border_color="#d8dee9",
            border_width=1,
            corner_radius=6,
        )
        self.configure(fg_color="#17191f")
        self.textbox.pack(padx=2, pady=(2, 0), expand=True, fill="both")
        self.action_bar = ctk.CTkFrame(self, height=34, fg_color="transparent")
        self.action_bar.pack(fill="x", padx=5, pady=(1, 3))
        self.drag_handle = ctk.CTkLabel(
            self.action_bar,
            text="⠿",
            width=18,
            height=27,
            font=("Segoe UI Symbol", 12),
            text_color="#555d69",
            cursor="fleur",
        )
        self.drag_handle.pack(side="left", padx=(0, 3))
        self.direction_label = ctk.CTkLabel(
            self.action_bar,
            text="",
            height=27,
            anchor="w",
            font=("Arial", 9),
            text_color="#737b88",
            cursor="fleur",
        )
        self.yandex_button = ctk.CTkButton(
            self.action_bar, text="Яндекс ↗", width=68, height=25,
            font=("Arial", 12), fg_color="transparent", hover_color="#30343d",
            text_color="#9bc5ff",
        )
        for drag_widget in (
            self.action_bar,
            self.drag_handle,
            self.direction_label,
        ):
            drag_widget.bind("<ButtonPress-1>", self.start_popup_drag)
            drag_widget.bind("<B1-Motion>", self.move_popup_drag)
            drag_widget.bind("<ButtonRelease-1>", self.stop_popup_drag)
        self.replace_button = ctk.CTkButton(
            self.action_bar,
            text="Заменить",
            width=82,
            height=27,
            corner_radius=5,
            fg_color="transparent",
            hover_color="#30343d",
            text_color="#cbd2dc",
            border_width=1,
            border_color="#454b55",
            command=self.replace_translation,
        )
        self.replace_button.pack(side="right", padx=(4, 0))
        self.copy_button = ctk.CTkButton(
            self.action_bar,
            text="Копировать",
            width=92,
            height=27,
            corner_radius=5,
            fg_color="transparent",
            hover_color="#30343d",
            text_color="#cbd2dc",
            border_width=1,
            border_color="#454b55",
            command=self.copy_translation,
        )
        self.copy_button.pack(side="right")
        self.translate_button = ctk.CTkButton(
            self.action_bar,
            text="文",
            width=30,
            height=27,
            corner_radius=5,
            fg_color="transparent",
            hover_color="#30343d",
            text_color="#cbd2dc",
            border_width=1,
            border_color="#454b55",
            font=("Microsoft YaHei UI", 14),
            command=self.translate_popup_text,
        )
        self.update_idletasks()
        self.make_popup_non_activating()
        self.after(50, self.check_events)
        self.after(30, self.watch_outside_click)
        self.after(10000, self.hotkey_watchdog)

    def load_settings(self):
        try:
            with open(config_path(), "r", encoding="utf-8") as config_file:
                settings = json.load(config_file)
        except FileNotFoundError:
            self.save_settings()
            return
        except (OSError, json.JSONDecodeError) as error:
            self.results.put(f"Не удалось прочитать config.json: {error}")
            return

        engine = settings.get("translator_engine")
        if engine in ("Google", "Yandex", "Yandex API", "Офлайн", "LM Studio", "Ollama"):
            self.translator_engine = engine

        offline_model_id = settings.get("offline_model_id")
        if offline_model_id in dict(model_pack_manager.definitions("translate")):
            self.offline_model_id = offline_model_id
        if settings.get("ocr_engine") in OCR_ENGINES:
            self.ocr_engine = settings["ocr_engine"]

        models_directory = settings.get("models_directory")
        if isinstance(models_directory, str) and models_directory.strip():
            try:
                model_pack_manager.set_models_root(models_directory.strip())
            except OSError:
                pass

        language = settings.get("target_language")
        if language in LANGUAGES.values():
            self.target_language = language

        if isinstance(settings.get("enabled"), bool):
            self.enabled = settings["enabled"]

        if isinstance(settings.get("selection_button_enabled"), bool):
            self.selection_button_enabled = settings[
                "selection_button_enabled"
            ]

        hotkey = settings.get("hotkey", {})
        spec = hotkey.get("spec")
        label = hotkey.get("label")
        if (
            isinstance(spec, (list, tuple))
            and spec
            and all(isinstance(key, int) for key in spec)
            and isinstance(label, str)
            and label
        ):
            spec = label.replace(" ", "").casefold()
        if isinstance(spec, (str, list, tuple)) and spec:
            self.hotkey_spec = normalize_hotkey_spec(spec)
        if isinstance(label, str) and label:
            self.hotkey_label = label

        ocr_hotkey = settings.get("ocr_hotkey", {})
        ocr_spec = ocr_hotkey.get("spec")
        if isinstance(ocr_spec, (str, list, tuple)) and ocr_spec:
            self.ocr_hotkey_spec = normalize_hotkey_spec(ocr_spec)
        ocr_label = ocr_hotkey.get("label")
        if isinstance(ocr_label, str) and ocr_label:
            self.ocr_hotkey_label = ocr_label

        saved_llm = settings.get("llm_settings", {})
        instant = settings.get("instant_ocr_key", {})
        if not isinstance(instant, dict):
            instant = {}
        self.instant_ocr_over_source = settings.get("instant_ocr_over_source") is True
        self.ocr_preserve_lines = settings.get("ocr_preserve_lines") is True
        try:
            instant_hotkey_to_win32(instant.get("spec", "alt"))
            self.instant_ocr_key = instant.get("spec", "alt")
            self.instant_ocr_label = str(instant.get("label") or self.instant_ocr_key).upper()
        except (TypeError, ValueError, OSError):
            pass
        for provider in ("LM Studio", "Ollama"):
            provider_settings = saved_llm.get(provider)
            if not isinstance(provider_settings, dict):
                continue
            url = provider_settings.get("url")
            model = provider_settings.get("model")
            disable_thinking = provider_settings.get("disable_thinking")
            if isinstance(url, str) and url.strip():
                self.llm_settings[provider]["url"] = url.strip()
            if isinstance(model, str):
                self.llm_settings[provider]["model"] = model
            if isinstance(disable_thinking, bool):
                self.llm_settings[provider]["disable_thinking"] = disable_thinking

    def save_settings(self):
        settings = {
            "enabled": self.enabled,
            "selection_button_enabled": self.selection_button_enabled,
            "target_language": self.target_language,
            "translator_engine": self.translator_engine,
            "offline_model_id": self.offline_model_id,
            "ocr_engine": self.ocr_engine,
            "models_directory": str(model_pack_manager.models_root),
            "hotkey": {
                "spec": self.hotkey_spec,
                "label": self.hotkey_label,
            },
            "ocr_hotkey": {
                "spec": self.ocr_hotkey_spec,
                "label": self.ocr_hotkey_label,
            },
            "llm_settings": self.llm_settings,
            "instant_ocr_key": {"spec": self.instant_ocr_key, "label": self.instant_ocr_label},
            "instant_ocr_over_source": self.instant_ocr_over_source,
            "ocr_preserve_lines": self.ocr_preserve_lines,
        }
        path = config_path()
        temporary_path = f"{path}.tmp"
        try:
            with self.settings_lock:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(temporary_path, "w", encoding="utf-8") as config_file:
                    json.dump(
                        settings,
                        config_file,
                        ensure_ascii=False,
                        indent=2,
                    )
                os.replace(temporary_path, path)
        except OSError as error:
            self.results.put(f"Не удалось сохранить config.json: {error}")

    def check_events(self):
        while not self.results.empty():
            result = self.results.get()
            if self.enabled:
                if (
                    isinstance(result, tuple)
                    and result[0] == "translation_result"
                ):
                    self.show_translation(
                        result[1],
                        web_url=result[5] if len(result) > 5 else "",
                        direction=language_direction_text(
                            result[2],
                            result[3],
                            result[4] if len(result) > 4 else "",
                        ),
                    )
                else:
                    self.show_translation(result)
        while not self.commands.empty():
            command = self.commands.get()
            if command == "exit":
                self.close_app()
                return
            if command == "toggle":
                self.toggle_enabled()
            if command == "toggle_autostart":
                self.toggle_autostart()
            if command == "toggle_selection_button":
                self.toggle_selection_button()
            if command == "hotkey":
                self.open_hotkey_capture("translation")
            if command == "ocr_hotkey":
                self.open_hotkey_capture("ocr")
            if command == "instant_ocr_key":
                self.open_hotkey_capture("instant_ocr")
            if command == "ocr_preserve_lines":
                self.ocr_preserve_lines = not self.ocr_preserve_lines
                self.save_settings()
                if self.tray:
                    self.tray.update_menu()
            if command == "instant_ocr_placement":
                self.instant_ocr_over_source = not self.instant_ocr_over_source
                self.save_settings()
                if self.tray:
                    self.tray.update_menu()
            if command == "ocr":
                self.open_ocr_overlay()
            if command == "resume_hotkeys":
                self.resume_hotkey()
            if command == "llm_settings":
                self.open_llm_settings()
            if command == "models_directory":
                self.choose_models_directory()
            if command == "open_models_directory":
                self.open_models_directory()
            if isinstance(command, tuple) and command[0] == "status_toast":
                self.show_status_toast(command[1])
            if isinstance(command, tuple) and command[0] == "offline_model":
                self.select_offline_model(command[1])
            if isinstance(command, tuple) and command[0] == "ocr_engine":
                self.select_ocr_engine(command[1])
            if isinstance(command, tuple) and command[0] == "captured":
                self.apply_captured_hotkey(command[1], command[2])
            if isinstance(command, tuple) and command[0] == "capture_failed":
                self.cancel_hotkey_capture(command[1])
            if isinstance(command, tuple) and command[0] == "llm_models":
                self.apply_llm_models(*command[1:])
            if isinstance(command, tuple) and command[0] == "ocr_result":
                if len(command) < 4 or command[3] == self.ocr_request_id:
                    self.apply_ocr_result(command[1], command[2])
            if isinstance(command, tuple) and command[0] == "popup_translation":
                popup_mode = command[4]
                self.show_translation(
                    command[1],
                    popup_mode=popup_mode,
                    web_url=command[6] if len(command) > 6 else "",
                    # Reposition the final instant result using the chosen mode.
                    reposition=(
                        self.ocr_overlay_mode
                        and popup_mode in {"ocr_translated", "ocr_error"}
                    ),
                    direction=(
                        language_direction_text(
                            command[2],
                            command[3],
                            command[5] if len(command) > 5 else "",
                        )
                        if command[2] and command[3]
                        else ""
                    ),
                )
        self.after(50, self.check_events)

    def show_translation(
        self,
        text,
        popup_mode="translation",
        reposition=True,
        direction="",
        web_url="",
    ):
        self.hide_selection_button()
        work_area = self.popup_layout_work_area()
        work_width = max(320, work_area[2] - work_area[0])
        work_height = max(200, work_area[3] - work_area[1])
        maximum_width = max(330, min(900, int(work_width * 0.55)))
        maximum_height = max(108, min(760, int(work_height * 0.75)))
        width = self.calculate_popup_width(text, maximum_width)
        if (self.ocr_overlay_mode and self.instant_ocr_over_source
                and popup_mode in {"ocr_translate_wait", "ocr_translated"}):
            width = ocr_overlay_popup_width(self.popup_anchor, maximum_width)
        elif popup_mode.startswith("ocr"):
            width = max(width, 330)
        elif direction:
            width = max(width, 365)
        if web_url:
            width = min(maximum_width, max(width, 515))
        self.textbox.delete("1.0", "end")
        self.textbox.insert("1.0", text)
        height = self.popup_text_height(width, maximum_height)
        if self.popup_visible and self.popup_manually_moved:
            reposition = False
        if reposition or not self.popup_visible:
            anchor = self.popup_anchor
            if anchor is None:
                anchor = foreground_text_anchor()
            if anchor is None:
                anchor = (
                    self.winfo_screenwidth() // 2,
                    self.winfo_screenheight() // 2,
                ) * 2
            if (self.ocr_overlay_mode and self.instant_ocr_over_source
                    and popup_mode.startswith("ocr") and popup_mode != "ocr_wait"):
                x, y = self.popup_overlay_position(width, height, anchor)
            else:
                x, y = self.popup_position(width, height, anchor)
        else:
            x, y = self.winfo_x(), self.winfo_y()
            x, y = self.clamp_popup_position(x, y, width, height)
        self.current_translation = text
        self.popup_mode = popup_mode
        unavailable = (
            text == "Перевод..."
            or text == "Распознавание..."
            or text.startswith("Ошибка")
            or text.startswith("Не удалось")
        )
        state = "disabled" if unavailable else "normal"
        self.direction_label.pack_forget()
        self.yandex_button.pack_forget()
        self.yandex_button.configure(command=None)
        self.translate_button.pack_forget()
        self.copy_button.pack_forget()
        self.replace_button.pack_forget()
        if direction:
            self.direction_label.configure(
                text=direction.replace(" · Yandex · ", " · ") if web_url else direction
            )
            self.direction_label.pack(side="left", padx=(3, 8))
        if web_url:
            self.yandex_button.configure(command=lambda: webbrowser.open(web_url))
            self.yandex_button.pack(side="left")
        if popup_mode.startswith("ocr"):
            self.copy_button.pack(side="right")
        else:
            self.replace_button.pack(side="right", padx=(4, 0))
            self.copy_button.pack(side="right")
        if not unavailable and popup_mode != "ocr_translated":
            self.translate_button.pack(side="right", padx=(0, 4))
            if popup_mode.startswith("ocr"):
                self.translate_button.configure(
                    text="Перевести",
                    width=92,
                    font=("Arial", 12),
                    state=state,
                )
            else:
                self.translate_button.configure(
                    text="文",
                    width=30,
                    font=("Microsoft YaHei UI", 14),
                    state=state,
                )
        self.copy_button.configure(text="Копировать", state=state)
        self.replace_button.configure(state=state)
        self.geometry(f"{width}x{height}{x:+d}{y:+d}")
        self.deiconify()
        self.make_popup_non_activating()
        self.popup_visible = True
        self.mouse_was_down = self.mouse_is_down()
        if getattr(self, "popup_fit_job", None) is not None:
            self.after_cancel(self.popup_fit_job)
        self.popup_fit_job = self.after(
            40, lambda: self.fit_visible_popup(width, maximum_height)
        )

    def fit_visible_popup(self, width, maximum_height):
        self.popup_fit_job = None
        if not self.popup_visible:
            return
        if len(self.current_translation.splitlines()) > 1:
            widget = self.textbox._textbox
            counted = widget.count("1.0", "end-1c", "update", "displaylines")
            value = counted[0] if isinstance(counted, (tuple, list)) else counted
            visual_lines = int(value or 0) + 1
            logical_lines = int(widget.index("end-1c").split(".")[0])
            area = self.popup_layout_work_area()
            limit = max(330, min(900, int((area[2] - area[0]) * 0.55)))
            if visual_lines > logical_lines and width < limit:
                # Preserve any explicit row, not only bracketed list entries.
                # Verify actual wrapping, including fonts and CTk padding.
                width = min(limit, max(width + 32,
                    self.calculate_popup_width(self.current_translation, limit)))
                height = int(self._reverse_window_scaling(float(self.winfo_height())))
                x, y = self.clamp_popup_position(self.winfo_x(), self.winfo_y(), width, height)
                self.geometry(f"{width}x{height}{x:+d}{y:+d}")
                self.popup_fit_job = self.after(
                    40, lambda: self.fit_visible_popup(width, maximum_height)
                )
                return
        # Window-manager Configure events must run before querying text layout.
        # update_idletasks alone cannot guarantee this for an existing popup.
        height = self.popup_text_height(width, maximum_height, layout_ready=True)
        x, y = self.clamp_popup_position(self.winfo_x(), self.winfo_y(), width, height)
        if (self.ocr_overlay_mode and self.popup_mode.startswith("ocr")
                and not self.popup_manually_moved and self.popup_anchor):
            position = (self.popup_overlay_position
                        if self.instant_ocr_over_source and self.popup_mode != "ocr_wait"
                        else self.popup_position)
            x, y = position(width, height, self.popup_anchor)
        self.geometry(f"{width}x{height}{x:+d}{y:+d}")
        self.textbox.yview_moveto(0)

    def popup_position(self, width, height, anchor):
        left, top, right, bottom = anchor
        work_area = monitor_work_area((left + right) // 2, (top + bottom) // 2)
        if work_area is None:
            work_area = (0, 0, self.winfo_screenwidth(), self.winfo_screenheight())
        work_left, work_top, work_right, work_bottom = work_area
        margin = 8
        gap = 12

        point_anchor = left == right and top == bottom
        preferred_x = right + gap if point_anchor else left
        if preferred_x + width <= work_right - margin:
            x = preferred_x
        elif left - width - gap >= work_left + margin:
            x = left - width - gap
        else:
            x = min(
                max(preferred_x, work_left + margin),
                max(work_left + margin, work_right - width - margin),
            )

        if bottom + gap + height <= work_bottom - margin:
            y = bottom + gap
        elif top - height - gap >= work_top + margin:
            y = top - height - gap
        else:
            y = min(
                max(bottom + gap, work_top + margin),
                max(work_top + margin, work_bottom - height - margin),
            )
        return x, y

    def popup_layout_work_area(self):
        if self.popup_visible and self.popup_manually_moved:
            point = (
                self.winfo_x() + max(1, self.winfo_width()) // 2,
                self.winfo_y() + max(1, self.winfo_height()) // 2,
            )
        elif self.popup_anchor is not None:
            left, top, right, bottom = self.popup_anchor
            point = ((left + right) // 2, (top + bottom) // 2)
        else:
            point = (self.winfo_pointerx(), self.winfo_pointery())
        work_area = monitor_work_area(*point)
        if work_area is None:
            return (0, 0, self.winfo_screenwidth(), self.winfo_screenheight())
        return work_area

    def popup_overlay_position(self, width, height, anchor):
        """Center the popup over the OCR selection and keep it on-screen."""
        left, top, right, bottom = anchor
        center_x = (left + right) // 2
        center_y = (top + bottom) // 2
        x = center_x - width // 2
        y = center_y - height // 2
        return self.clamp_popup_position(x, y, width, height)

    def clamp_popup_position(self, x, y, width, height):
        work_area = monitor_work_area(x + width // 2, y + height // 2)
        if work_area is None:
            work_area = (0, 0, self.winfo_screenwidth(), self.winfo_screenheight())
        left, top, right, bottom = work_area
        margin = 8
        x = min(max(x, left + margin), max(left + margin, right - width - margin))
        y = min(max(y, top + margin), max(top + margin, bottom - height - margin))
        return x, y

    def start_popup_drag(self, event):
        self.popup_drag_offset = (
            event.x_root - self.winfo_x(),
            event.y_root - self.winfo_y(),
        )
        self.popup_manually_moved = True

    def move_popup_drag(self, event):
        if self.popup_drag_offset is None:
            return
        x = event.x_root - self.popup_drag_offset[0]
        y = event.y_root - self.popup_drag_offset[1]
        x, y = self.clamp_popup_position(
            x,
            y,
            self.winfo_width(),
            self.winfo_height(),
        )
        self.geometry(f"{x:+d}{y:+d}")

    def stop_popup_drag(self, _event):
        self.popup_drag_offset = None

    def calculate_popup_width(self, text, maximum_width=620):
        """Size the popup from the actual rendered text width, not char counts."""
        clean_text = text.strip() or " "
        lines = clean_text.splitlines() or [" "]
        try:
            widget = self.textbox._textbox
            font = tkfont.Font(root=self, font=widget.cget("font"))
            longest_pixels = max(font.measure(line or " ") for line in lines)
        except (AttributeError, TypeError, ValueError, tk.TclError):
            # Conservative fallback if Tk font metrics are temporarily unavailable.
            longest_pixels = max(len(line) for line in lines) * 7

        # CTkTextbox loses part of the popup width to its inner padding, border
        # and vertical scrollbar. Keep enough chrome allowance so an existing
        # logical line is not wrapped a second time, without the old huge +180.
        return max(260, min(maximum_width, longest_pixels + 52))

    def popup_text_height(self, width, maximum_height=470, layout_ready=False):
        """Ask Tk for the real wrapped-line count instead of estimating it."""
        was_viewable = bool(self.winfo_viewable())
        previous_alpha = 1.0
        if not was_viewable:
            try:
                previous_alpha = float(self.attributes("-alpha"))
            except (TypeError, ValueError, tk.TclError):
                previous_alpha = 1.0
            self.attributes("-alpha", 0.0)
            self.deiconify()
            self.make_popup_non_activating()
        if not layout_ready:
            self.geometry(f"{width}x108")
        self.update_idletasks()
        widget = self.textbox._textbox
        try:
            counted = widget.count(
                "1.0",
                "end-1c",
                "update",
                "displaylines",
            )
            # With -update Tkinter returns a scalar, unlike the usual tuple.
            # Indexing it used to enter the fallback and ignore wrapped lines.
            count_value = counted[0] if isinstance(counted, (tuple, list)) else counted
            display_lines = int(count_value or 0) + 1
        except (AttributeError, IndexError, TypeError, ValueError, tk.TclError):
            try:
                display_lines = int(widget.index("end-1c").split(".")[0])
            except (AttributeError, IndexError, TypeError, ValueError, tk.TclError):
                display_lines = 1
        try:
            font = tkfont.Font(root=self, font=widget.cget("font"))
            line_height = max(1, int(font.metrics("linespace")))
        except (TypeError, ValueError, tk.TclError):
            line_height = 17
        text_pixels = display_lines * line_height
        try:
            # Includes actual fallback-font heights (CJK) and the final line.
            text_pixels = max(text_pixels, int(widget.tk.call(
                widget._w, "count", "-update", "-ypixels", "1.0", "end"
            )))
        except (TypeError, ValueError, tk.TclError):
            pass
        chrome_pixels = self.winfo_height() - widget.winfo_height()
        inner_padding = sum(widget.winfo_pixels(widget.cget(option))
                            for option in ("pady", "borderwidth", "highlightthickness")) * 2
        required_pixels = text_pixels + chrome_pixels + inner_padding + 2
        # Tk reports physical pixels; CTk.geometry expects unscaled units.
        required_height = int(self._reverse_window_scaling(float(required_pixels))) + 1
        if not was_viewable:
            self.withdraw()
            self.attributes("-alpha", previous_alpha)
        return max(108, min(maximum_height, required_height))

    def copy_translation(self):
        pyperclip.copy(self.current_translation)
        self.copy_button.configure(text="Скопировано")
        self.after(
            900,
            lambda: self.copy_button.configure(text="Копировать")
            if self.popup_visible
            else None,
        )

    def replace_translation(self):
        pyperclip.copy(self.current_translation)
        self.withdraw()
        self.popup_visible = False
        self.after(100, self.paste_translation)

    def paste_translation(self):
        send_native_ctrl_key("v")

    def translate_popup_text(self):
        if not self.popup_visible:
            return
        text = self.current_translation.strip()
        if self.popup_mode in ("ocr", "ocr_translated") and self.ocr_source_text:
            text = ocr_text_for_translation(self.ocr_source_text, self.ocr_preserve_lines)
        if not text:
            return
        if translation_lock.locked():
            self.translate_button.configure(
                text="Ожидание…",
                state="disabled",
            )
            self.after(150, self.translate_popup_text)
            return
        result_mode = (
            "ocr"
            if self.popup_mode.startswith("ocr")
            else "translation"
        )
        self.show_translation(
            "Перевод...",
            popup_mode=f"{result_mode}_wait",
            reposition=False,
        )

        def worker():
            if not translation_lock.acquire(blocking=False):
                return
            try:
                try:
                    result, source_language, target_language, provider = (
                        translate_ocr_units(text, perform_translation)
                        if result_mode == "ocr" else perform_translation(text)
                    )
                except Exception as error:
                    result = f"Ошибка перевода: {error}"
                    source_language = ""
                    target_language = ""
                    provider = ""
                self.commands.put(
                    (
                        "popup_translation",
                        result,
                        source_language,
                        target_language,
                        result_mode,
                        provider,
                        yandex_web_url(text, source_language, target_language)
                        if provider.startswith("Yandex · ") and result_mode == "translation" else "",
                    )
                )
            finally:
                translation_lock.release()

        threading.Thread(target=worker, daemon=True).start()

    def open_ocr_overlay(self):
        self.hide_selection_button()
        if (self.ocr_engine == "paddleocr_vl" and self.model_move_window is not None
                and self.model_move_window.winfo_exists()):
            self.show_status_toast("Дождитесь переноса моделей")
            return
        if self.ocr_engine == "paddleocr_vl" and not model_pack_manager.is_installed(VL_PACK_ID):
            self.pending_vl_ocr = True
            self.select_ocr_engine("paddleocr_vl")
            return
        if self.ocr_overlay and self.ocr_overlay.winfo_exists():
            return
        if ocr_lock.locked():
            return
        self.suspend_hotkey()
        self.ocr_overlay_mode = False

        if os.name == "nt":
            user32 = ctypes.windll.user32
            left = user32.GetSystemMetrics(76)
            top = user32.GetSystemMetrics(77)
            width = user32.GetSystemMetrics(78)
            height = user32.GetSystemMetrics(79)
        else:
            left, top = 0, 0
            width, height = self.winfo_screenwidth(), self.winfo_screenheight()
        self.virtual_screen = (left, top, width, height)

        # Capture before creating or focusing the selector. Transient menus,
        # tooltips and popups often disappear as soon as another window gains
        # focus; selecting from a frozen frame keeps them available to OCR.
        try:
            self.log_hotkey_event("OCR capture requested")
            self.ocr_frozen_screen = capture_desktop(
                (left, top, left + width, top + height), self.log_hotkey_event
            )
        except Exception as error:
            self.ocr_frozen_screen = None
            self.resume_hotkey()
            self.show_translation(
                f"Ошибка OCR: не удалось получить снимок экрана: {error}",
                popup_mode="ocr_error",
            )
            return

        self.withdraw()
        self.popup_visible = False

        window = ctk.CTkToplevel(self)
        self.ocr_overlay = window
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.geometry(f"{width}x{height}{left:+d}{top:+d}")
        window.configure(cursor="crosshair")

        canvas = tk.Canvas(
            window,
            bg="black",
            cursor="crosshair",
            highlightthickness=0,
        )
        canvas.pack(fill="both", expand=True)
        self.ocr_canvas = canvas
        darkened_screen = Image.blend(
            self.ocr_frozen_screen,
            Image.new("RGB", self.ocr_frozen_screen.size, "black"),
            0.32,
        )
        if darkened_screen.size != (width, height):
            darkened_screen = darkened_screen.resize(
                (width, height), Image.Resampling.LANCZOS
            )
        self.ocr_screen_photo = ImageTk.PhotoImage(darkened_screen)
        canvas.create_image(
            0,
            0,
            anchor="nw",
            image=self.ocr_screen_photo,
        )
        canvas.create_text(
            width // 2,
            42,
            text=(
                "Выделите область с текстом  •  "
                f"{self.instant_ocr_label} — сразу перевести  •  Esc — отмена"
            ),
            fill="white",
            font=("Arial", 16, "bold"),
        )
        canvas.bind("<ButtonPress-1>", self.ocr_selection_start)
        canvas.bind("<B1-Motion>", self.ocr_selection_move)
        canvas.bind("<ButtonRelease-1>", self.ocr_selection_finish)
        window.bind("<Escape>", lambda _event: self.cancel_ocr_overlay())
        if os.name == "nt":
            raise_selection_window(window)
        else:
            window.focus_force()

    def ocr_selection_start(self, event):
        self.ocr_start = (event.x, event.y)
        if self.ocr_rectangle:
            self.ocr_canvas.delete(self.ocr_rectangle)
        self.ocr_rectangle = self.ocr_canvas.create_rectangle(
            event.x,
            event.y,
            event.x,
            event.y,
            outline="#f3f4f6",
            width=3,
        )

    def ocr_selection_move(self, event):
        if self.ocr_start and self.ocr_rectangle:
            self.ocr_canvas.coords(
                self.ocr_rectangle,
                self.ocr_start[0],
                self.ocr_start[1],
                event.x,
                event.y,
            )

    def ocr_selection_finish(self, event):
        if not self.ocr_start:
            self.cancel_ocr_overlay()
            return
        start_x, start_y = self.ocr_start
        x1, x2 = sorted((start_x, event.x))
        y1, y2 = sorted((start_y, event.y))
        if x2 - x1 < 8 or y2 - y1 < 8:
            self.cancel_ocr_overlay()
            return
        left, top, _width, _height = self.virtual_screen
        bbox = (left + x1, top + y1, left + x2, top + y2)
        try:
            self.ocr_overlay_mode = bool(
                os.name == "nt"
                and instant_hotkey_is_down(self.instant_ocr_key)
            )
        except Exception:
            self.ocr_overlay_mode = False
        self.popup_anchor = bbox
        self.popup_manually_moved = False
        screen_width, screen_height = self.ocr_frozen_screen.size
        _left, _top, virtual_width, virtual_height = self.virtual_screen
        scale_x = screen_width / max(1, virtual_width)
        scale_y = screen_height / max(1, virtual_height)
        screenshot = self.ocr_frozen_screen.crop(
            (
                round(x1 * scale_x),
                round(y1 * scale_y),
                round(x2 * scale_x),
                round(y2 * scale_y),
            )
        )
        self.destroy_ocr_overlay()
        self.start_ocr_progress()
        self.after(120, lambda: self.capture_ocr_area(screenshot))

    def start_ocr_progress(self):
        self.stop_ocr_progress()
        self.ocr_progress_started = time.monotonic()
        self.ocr_progress_frame = 0
        self.show_translation("Распознавание...", popup_mode="ocr_wait")
        self.animate_ocr_progress()

    def animate_ocr_progress(self):
        self.ocr_progress_job = None
        if self.popup_mode != "ocr_wait":
            return
        elapsed = int(time.monotonic() - self.ocr_progress_started)
        dots = "." * (self.ocr_progress_frame % 3 + 1)
        suffix = f"  {elapsed} с" if elapsed >= 1 else ""
        progress_text = f"Распознавание{dots}{suffix}"
        try:
            self.textbox.delete("1.0", "end")
            self.textbox.insert("1.0", progress_text)
            self.current_translation = progress_text
        except tk.TclError:
            return
        self.ocr_progress_frame += 1
        self.ocr_progress_job = self.after(350, self.animate_ocr_progress)

    def stop_ocr_progress(self):
        if self.ocr_progress_job is not None:
            try:
                self.after_cancel(self.ocr_progress_job)
            except (tk.TclError, ValueError):
                pass
            self.ocr_progress_job = None

    def cancel_ocr_overlay(self):
        self.ocr_overlay_mode = False
        self.destroy_ocr_overlay()
        self.resume_hotkey()

    def destroy_ocr_overlay(self):
        if self.ocr_overlay:
            try:
                if os.name == "nt":
                    ctypes.windll.user32.ReleaseCapture()
                self.ocr_overlay.destroy()
            except tk.TclError:
                pass
        self.ocr_overlay = None
        self.ocr_canvas = None
        self.ocr_frozen_screen = None
        self.ocr_screen_photo = None
        self.ocr_rectangle = None
        self.ocr_start = None

    def capture_ocr_area(self, screenshot):
        engine = self.ocr_engine
        self.ocr_request_id += 1
        request_id = self.ocr_request_id
        self.ocr_cancel_event = threading.Event()
        cancel_event = self.ocr_cancel_event
        self.ocr_result_label = "OCR · PaddleOCR-VL" if engine == "paddleocr_vl" else "OCR · PP-OCR"
        def worker():
            if not ocr_lock.acquire(blocking=False):
                self.commands.put(
                    ("ocr_result", "", "Распознавание уже выполняется.")
                )
                self.commands.put("resume_hotkeys")
                return
            native_temporary_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    suffix=".png",
                    delete=False,
                ) as native_temporary_file:
                    native_temporary_path = native_temporary_file.name
                screenshot.save(native_temporary_path, "PNG")
                if cancel_event.is_set():
                    return
                text = (vl_ocr.recognize(native_temporary_path, cancel_event)
                        if engine == "paddleocr_vl" else rapidocr_recognize(native_temporary_path))
                self.commands.put(("ocr_result", text, "", request_id))
            except Exception as error:
                self.commands.put(("ocr_result", "", str(error), request_id))
            finally:
                if native_temporary_path:
                    try:
                        os.remove(native_temporary_path)
                    except OSError:
                        pass
                ocr_lock.release()
                self.commands.put("resume_hotkeys")

        threading.Thread(target=worker, daemon=True).start()

    def apply_ocr_result(self, text, error):
        self.stop_ocr_progress()
        if error:
            self.ocr_source_text = ""
            self.show_translation(
                f"Ошибка OCR: {error}",
                popup_mode="ocr_error",
                reposition=False,
            )
            return
        if not text.strip():
            self.ocr_source_text = ""
            self.show_translation(
                "Не удалось распознать текст в выбранной области.",
                popup_mode="ocr_error",
                reposition=False,
            )
            return
        self.ocr_source_text = text.strip()
        if self.ocr_overlay_mode:
            self.translate_ocr_to_russian(self.ocr_source_text)
            return
        self.show_translation(
            self.ocr_source_text,
            popup_mode="ocr",
            reposition=False,
            direction=self.ocr_result_label,
        )

    def translate_ocr_to_russian(self, text):
        """Translate immediately and display beside the OCR selection."""
        text = ocr_text_for_translation(text, self.ocr_preserve_lines)
        self.show_translation(
            "Перевод...",
            popup_mode="ocr_translate_wait",
            # Place progress and final result beside the source.
            reposition=True,
        )

        def worker():
            with translation_lock:
                try:
                    (
                        result,
                        source_language,
                        target_language,
                        provider,
                    ) = translate_ocr_units(text, perform_translation, target_language="ru")
                    self.commands.put(
                        (
                            "popup_translation",
                            result,
                            source_language,
                            target_language,
                            "ocr_translated",
                            provider,
                        )
                    )
                except Exception as error:
                    self.commands.put(
                        (
                            "popup_translation",
                            f"Ошибка перевода: {error}",
                            "",
                            "",
                            "ocr_error",
                            "",
                        )
                    )

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def make_window_non_activating(window):
        if os.name != "nt":
            return
        user32 = ctypes.windll.user32
        window.update_idletasks()
        hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
        style = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0013)

    def make_popup_non_activating(self):
        self.make_window_non_activating(self)

    def selection_button_contains(self, point):
        window = self.selection_button_window
        if point is None or window is None:
            return False
        try:
            if not window.winfo_exists() or not window.winfo_viewable():
                return False
            x, y = point
            return (
                window.winfo_rootx()
                <= x
                <= window.winfo_rootx() + window.winfo_width()
                and window.winfo_rooty()
                <= y
                <= window.winfo_rooty() + window.winfo_height()
            )
        except tk.TclError:
            return False

    def hide_selection_button(self):
        if self.selection_button_show_job is not None:
            try:
                self.after_cancel(self.selection_button_show_job)
            except (tk.TclError, ValueError):
                pass
            self.selection_button_show_job = None
        if self.selection_button_hide_job is not None:
            try:
                self.after_cancel(self.selection_button_hide_job)
            except (tk.TclError, ValueError):
                pass
            self.selection_button_hide_job = None
        window = self.selection_button_window
        self.selection_button_window = None
        if window is not None:
            try:
                window.destroy()
            except tk.TclError:
                pass

    def schedule_selection_button(self, anchor, release_point):
        self.hide_selection_button()

        def show_scheduled():
            self.selection_button_show_job = None
            self.show_selection_button(anchor, release_point)

        self.selection_button_show_job = self.after(90, show_scheduled)

    def show_selection_button(self, anchor, release_point):
        if (
            not self.enabled
            or not self.selection_button_enabled
            or self.popup_visible
            or self.ocr_overlay is not None
            or self.mouse_is_down()
        ):
            return
        self.hide_selection_button()
        self.selection_button_anchor = anchor
        width, height = 32, 30
        x, y = release_point
        work_area = monitor_work_area(x, y)
        if work_area is None:
            work_area = (
                0,
                0,
                self.winfo_screenwidth(),
                self.winfo_screenheight(),
            )
        left, top, right, bottom = work_area
        gap, margin = 8, 6
        button_x = x + gap
        button_y = y + gap
        if button_x + width > right - margin:
            button_x = x - width - gap
        if button_y + height > bottom - margin:
            button_y = y - height - gap
        button_x = min(max(button_x, left + margin), right - width - margin)
        button_y = min(max(button_y, top + margin), bottom - height - margin)

        window = ctk.CTkToplevel(self)
        self.selection_button_window = window
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.configure(fg_color="#17191f")
        window.geometry(
            f"{width}x{height}{int(button_x):+d}{int(button_y):+d}"
        )
        button = ctk.CTkButton(
            window,
            text="文",
            width=30,
            height=28,
            corner_radius=5,
            fg_color="#17191f",
            hover_color="#30343d",
            text_color="#d8dee9",
            border_width=1,
            border_color="#7f8794",
            font=("Microsoft YaHei UI", 14),
            command=self.translate_from_selection_button,
        )
        button.place(x=1, y=1)
        self.make_window_non_activating(window)
        window.deiconify()
        self.make_window_non_activating(window)
        self.selection_button_hide_job = self.after(
            2400,
            self.hide_selection_button,
        )

    def translate_from_selection_button(self):
        anchor = self.selection_button_anchor
        self.hide_selection_button()
        if not self.enabled or anchor is None or translation_lock.locked():
            return
        self.popup_anchor = anchor
        self.popup_manually_moved = False
        self.last_selection_anchor = anchor
        self.last_selection_time = time.monotonic()
        threading.Thread(target=translate_task, daemon=True).start()

    @staticmethod
    def mouse_is_down():
        if os.name != "nt":
            return False
        return any(
            ctypes.windll.user32.GetAsyncKeyState(button) & 0x8000
            for button in (1, 2, 4)
        )

    def watch_outside_click(self):
        mouse_down = self.mouse_is_down()
        left_mouse_down = bool(
            os.name == "nt"
            and ctypes.windll.user32.GetAsyncKeyState(1) & 0x8000
        )
        pointer = cursor_position()
        if left_mouse_down and not self.left_mouse_was_down:
            if self.selection_button_contains(pointer):
                self.mouse_drag_start = None
                self.mouse_drag_started_as_text = False
            else:
                self.hide_selection_button()
                self.mouse_drag_start = pointer
                self.mouse_drag_started_as_text = cursor_is_text_ibeam()
                if not self.popup_visible and self.ocr_overlay is None:
                    self.last_selection_anchor = None
                    self.last_selection_time = 0.0
        elif (
            not left_mouse_down
            and self.left_mouse_was_down
            and self.mouse_drag_start is not None
            and pointer is not None
        ):
            start_x, start_y = self.mouse_drag_start
            end_x, end_y = pointer
            if not self.popup_visible and self.ocr_overlay is None:
                ended_as_text = cursor_is_text_ibeam()
                text_gesture = self.mouse_drag_started_as_text or ended_as_text
                dragged = (
                    abs(end_x - start_x) >= 5
                    or abs(end_y - start_y) >= 5
                )
                double_clicked = False
                now = time.monotonic()
                if not dragged and text_gesture:
                    interval, max_dx, max_dy = double_click_limits()
                    previous = self.last_text_click_point
                    double_clicked = bool(
                        previous is not None
                        and now - self.last_text_click_time <= interval
                        and abs(end_x - previous[0]) <= max_dx
                        and abs(end_y - previous[1]) <= max_dy
                    )
                    self.last_text_click_time = now
                    self.last_text_click_point = (end_x, end_y)
                elif dragged or not text_gesture:
                    self.last_text_click_time = 0.0
                    self.last_text_click_point = None

                if dragged and text_gesture:
                    self.last_selection_anchor = (
                        min(start_x, end_x),
                        min(start_y, end_y),
                        max(start_x, end_x),
                        max(start_y, end_y),
                    )
                elif double_clicked:
                    self.last_selection_anchor = (
                        end_x,
                        end_y,
                        end_x,
                        end_y,
                    )
                if (dragged and text_gesture) or double_clicked:
                    self.last_selection_time = now
                if (
                    ((dragged and text_gesture) or double_clicked)
                    and self.selection_button_enabled
                    and self.enabled
                ):
                    self.schedule_selection_button(
                        self.last_selection_anchor,
                        (end_x, end_y),
                    )
            self.mouse_drag_start = None
            self.mouse_drag_started_as_text = False
        if self.popup_visible and mouse_down and not self.mouse_was_down:
            x, y = self.winfo_pointerx(), self.winfo_pointery()
            inside = (
                self.winfo_rootx() <= x <= self.winfo_rootx() + self.winfo_width()
                and self.winfo_rooty() <= y <= self.winfo_rooty() + self.winfo_height()
            )
            if not inside:
                self.withdraw()
                self.popup_visible = False
                self.last_selection_anchor = None
                self.last_selection_time = 0.0
        self.mouse_was_down = mouse_down
        self.left_mouse_was_down = left_mouse_down
        self.after(30, self.watch_outside_click)

    def start_tray(self):
        self.tray_active_image = self.create_tray_image(True)
        self.tray_paused_image = self.create_tray_image(False)
        language_menu = pystray.Menu(
            *[
                pystray.MenuItem(
                    name,
                    self.make_menu_action("language", code),
                    checked=self.make_menu_check("language", code),
                    radio=True,
                )
                for name, code in LANGUAGES.items()
            ]
        )
        offline_menu = pystray.Menu(
            *[
                pystray.MenuItem(
                    name,
                    self.make_menu_action("translator", name),
                    checked=self.make_menu_check("translator", name),
                    radio=True,
                )
                for name in ("LM Studio", "Ollama")
            ],
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Настройки…",
                lambda _icon, _item: self.commands.put("llm_settings"),
            ),
        )
        builtin_offline_menu = pystray.Menu(
            *[
                pystray.MenuItem(
                    self.make_offline_model_text(pack_id),
                    self.make_offline_model_action(pack_id),
                    checked=self.make_offline_model_check(pack_id),
                    radio=True,
                )
                for pack_id, _pack in model_pack_manager.definitions(
                    "translate"
                )
            ],
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                self.models_directory_menu_text,
                lambda: None,
                enabled=False,
            ),
            pystray.MenuItem(
                "Выбрать папку…",
                lambda _icon, _item: self.commands.put("models_directory"),
            ),
            pystray.MenuItem(
                "Открыть папку моделей",
                lambda _icon, _item: self.commands.put(
                    "open_models_directory"
                ),
            ),
        )
        translator_menu = pystray.Menu(
            *[
                pystray.MenuItem(
                    "Yandex (сайт)" if name == "Yandex" else name,
                    self.make_menu_action("translator", name),
                    checked=self.make_menu_check("translator", name),
                    radio=True,
                )
                for name in ("Google", "Yandex", "Yandex API")
            ],
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Встроенный офлайн",
                builtin_offline_menu,
                checked=self.make_menu_check("translator", "Офлайн"),
                radio=True,
            ),
            pystray.MenuItem("LM Studio / Ollama", offline_menu),
        )
        hotkeys_menu = pystray.Menu(
            pystray.MenuItem(
                lambda _item: f"Перевод: {self.hotkey_label}",
                lambda: None,
                enabled=False,
            ),
            pystray.MenuItem(
                "Изменить хоткей перевода…",
                lambda _icon, _item: self.commands.put("hotkey"),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _item: f"OCR: {self.ocr_hotkey_label}",
                lambda: None,
                enabled=False,
            ),
            pystray.MenuItem(
                "Изменить хоткей OCR…",
                lambda _icon, _item: self.commands.put("ocr_hotkey"),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _item: f"Мгновенный перевод OCR: {self.instant_ocr_label}…",
                lambda _icon, _item: self.commands.put("instant_ocr_key"),
            ),
            pystray.MenuItem(
                "Мгновенный перевод поверх текста",
                lambda _icon, _item: self.commands.put("instant_ocr_placement"),
                checked=lambda _item: self.instant_ocr_over_source,
            ),
        )
        ocr_menu = pystray.Menu(
            pystray.MenuItem(
                OCR_ENGINES["rapidocr"],
                lambda _icon, _item: self.commands.put(("ocr_engine", "rapidocr")),
                checked=lambda _item: self.ocr_engine == "rapidocr", radio=True,
            ),
            pystray.MenuItem(
                lambda _item: OCR_ENGINES["paddleocr_vl"] + (" ✓" if model_pack_manager.is_installed(VL_PACK_ID) else " · скачать 1,71 ГиБ"),
                lambda _icon, _item: self.commands.put(("ocr_engine", "paddleocr_vl")),
                checked=lambda _item: self.ocr_engine == "paddleocr_vl", radio=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выбрать папку моделей…", lambda _icon, _item: self.commands.put("models_directory")),
        )
        menu = pystray.Menu(
            pystray.MenuItem(lambda _item: "OCR: " + ("PP-OCR" if self.ocr_engine == "rapidocr" else "PaddleOCR-VL"), ocr_menu),
            pystray.MenuItem(
                "Сохранять строки OCR при переводе",
                lambda _icon, _item: self.commands.put("ocr_preserve_lines"),
                checked=lambda _item: self.ocr_preserve_lines,
            ),
            pystray.MenuItem(
                lambda _item: (
                    "Переводчик включён"
                    if self.enabled
                    else "Переводчик на паузе"
                ),
                lambda _icon, _item: self.commands.put("toggle"),
                default=True,
                checked=lambda _item: self.enabled,
            ),
            pystray.MenuItem(
                "Распознать область",
                lambda _icon, _item: self.commands.put("ocr"),
                enabled=lambda _item: self.enabled,
            ),
            pystray.MenuItem(
                "Кнопка рядом с выделением",
                lambda _icon, _item: self.commands.put(
                    "toggle_selection_button"
                ),
                checked=lambda _item: self.selection_button_enabled,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Сервис перевода", translator_menu),
            pystray.MenuItem(
                "Язык перевода",
                language_menu,
            ),
            pystray.MenuItem(
                "Горячие клавиши",
                hotkeys_menu,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Запускать вместе с Windows",
                lambda _icon, _item: self.commands.put("toggle_autostart"),
                checked=lambda _item: self.autostart_enabled,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Выход", lambda _icon, _item: self.commands.put("exit")
            ),
        )
        self.tray = pystray.Icon(
            "SimpleQTranslate",
            (
                self.tray_active_image
                if self.enabled
                else self.tray_paused_image
            ),
            (
                "Переводчик — включён"
                if self.enabled
                else "Переводчик — пауза"
            ),
            menu,
        )
        threading.Thread(target=self.tray.run, daemon=True).start()

    @staticmethod
    def create_tray_image(active):
        image = Image.new("RGB", (64, 64), "#2563eb" if active else "#555b65")
        draw = ImageDraw.Draw(image)
        color = "white" if active else "#a6abb3"
        draw.rounded_rectangle(
            (3, 3, 60, 60), 12, outline=color, width=4
        )
        draw.text((27, 23), "T", fill=color)
        return image

    def toggle_enabled(self):
        self.enabled = not self.enabled
        if self.enabled:
            self.resume_hotkey()
        else:
            self.suspend_hotkey()
            self.hide_selection_button()
            self.withdraw()
            self.popup_visible = False
        self.tray.icon = (
            self.tray_active_image if self.enabled else self.tray_paused_image
        )
        self.tray.title = (
            "Переводчик — включён" if self.enabled else "Переводчик — пауза"
        )
        self.save_settings()
        self.tray.update_menu()

    def toggle_selection_button(self):
        self.selection_button_enabled = not self.selection_button_enabled
        if not self.selection_button_enabled:
            self.hide_selection_button()
        self.save_settings()
        if self.tray:
            self.tray.update_menu()

    def toggle_autostart(self):
        enabled = not autostart_is_enabled()
        try:
            set_autostart(enabled)
            self.autostart_enabled = enabled
        except (OSError, RuntimeError) as error:
            self.results.put(f"Не удалось изменить автозапуск: {error}")
        if self.tray:
            self.tray.update_menu()

    def open_llm_settings(self):
        if self.llm_dialog and self.llm_dialog.winfo_exists():
            self.llm_dialog.lift()
            return
        self.llm_dialog = LLMSettingsWindow(self)

    def apply_llm_models(self, ticket, models, error):
        if self.llm_dialog and self.llm_dialog.winfo_exists():
            self.llm_dialog.apply_result(ticket, models, error)

    def register_hotkey(self, spec, label=None):
        spec = normalize_hotkey_spec(spec)
        keyboard.parse_hotkey_combinations(spec)
        with self.hotkey_lock:
            self._remove_hotkey_handle("hotkey_handle")
            self.hotkey_spec = spec
            if label:
                self.hotkey_label = label
            if self.enabled and not self.hotkeys_suspended:
                self.hotkey_handle = self.hotkey_manager.register(
                    "translation", spec, on_hotkey
                )

    def register_ocr_hotkey(self, spec, label=None):
        spec = normalize_hotkey_spec(spec)
        keyboard.parse_hotkey_combinations(spec)
        with self.hotkey_lock:
            self._remove_hotkey_handle("ocr_hotkey_handle")
            self.ocr_hotkey_spec = spec
            if label:
                self.ocr_hotkey_label = label
            if self.enabled and not self.hotkeys_suspended:
                self.ocr_hotkey_handle = self.hotkey_manager.register(
                    "ocr", spec, on_ocr_hotkey
                )

    def _remove_hotkey_handle(self, attribute):
        handle = getattr(self, attribute)
        setattr(self, attribute, None)
        if handle is None:
            return
        try:
            self.hotkey_manager.unregister(handle)
        except Exception:
            pass

    def suspend_hotkey(self):
        with self.hotkey_lock:
            if not self.hotkeys_suspended:
                self.hotkeys_suspended_since = time.monotonic()
            self.hotkeys_suspended = True
            self._remove_hotkey_handle("hotkey_handle")
            self._remove_hotkey_handle("ocr_hotkey_handle")

    def resume_hotkey(self):
        with self.hotkey_lock:
            self.hotkeys_suspended = False
            self.hotkeys_suspended_since = None
            if not self.enabled:
                return
            try:
                if self.hotkey_handle is None:
                    self.hotkey_handle = self.hotkey_manager.register(
                        "translation", self.hotkey_spec, on_hotkey
                    )
                if self.ocr_hotkey_handle is None:
                    self.ocr_hotkey_handle = self.hotkey_manager.register(
                        "ocr", self.ocr_hotkey_spec, on_ocr_hotkey
                    )
                self.hotkey_last_rebind = time.monotonic()
            except Exception as error:
                self._remove_hotkey_handle("hotkey_handle")
                self._remove_hotkey_handle("ocr_hotkey_handle")
                self.results.put(f"Не удалось восстановить хоткеи: {error}")

    def force_rebind_hotkeys(self, reason="watchdog"):
        with self.hotkey_lock:
            if not self.enabled or self.hotkeys_suspended:
                return
            self._remove_hotkey_handle("hotkey_handle")
            self._remove_hotkey_handle("ocr_hotkey_handle")
            self.resume_hotkey()
            self.log_hotkey_event(f"rebind: {reason}")

    @staticmethod
    def log_hotkey_event(message):
        try:
            path = Path(config_path()).with_name("hotkeys.log")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 65536:
                path.unlink()
            with path.open("a", encoding="utf-8") as log_file:
                timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
                log_file.write(f"{timestamp}  {message}\n")
        except OSError:
            pass

    def hotkey_watchdog(self):
        try:
            now = time.monotonic()
            elapsed = now - self.hotkey_watchdog_last_check
            self.hotkey_watchdog_last_check = now
            if self.enabled and self.hotkeys_suspended:
                intentionally_suspended = bool(
                    self.ocr_overlay is not None
                    or self.hotkey_dialog is not None
                    or ocr_lock.locked()
                )
                suspended_for = now - (self.hotkeys_suspended_since or now)
                if not intentionally_suspended and suspended_for >= 5:
                    self.log_hotkey_event("recovery: stale suspended state")
                    self.resume_hotkey()
            elif self.enabled:
                handles_healthy = bool(
                    self.hotkey_handle is not None
                    and self.ocr_hotkey_handle is not None
                    and self.hotkey_manager.is_alive("translation")
                    and self.hotkey_manager.is_alive("ocr")
                )
                wake_detected = elapsed >= 30
                periodic_due = now - self.hotkey_last_rebind >= 900
                if not modifier_keys_pressed():
                    if wake_detected:
                        self.force_rebind_hotkeys(
                            f"wake/time gap {elapsed:.1f}s"
                        )
                    elif not handles_healthy:
                        self.force_rebind_hotkeys("registration thread missing")
                    elif periodic_due:
                        self.force_rebind_hotkeys("periodic 15m refresh")
        except Exception as error:
            self.log_hotkey_event(f"watchdog error: {error}")
            self.results.put(f"Проверка хоткеев: {error}")
        finally:
            self.after(10000, self.hotkey_watchdog)

    def open_hotkey_capture(self, kind):
        if self.hotkey_dialog and self.hotkey_dialog.winfo_exists():
            return
        self.suspend_hotkey()
        self.hotkey_capture_kind = kind
        window = ctk.CTkToplevel(self)
        self.hotkey_dialog = window
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        width, height = 330, 125
        x = min(self.winfo_pointerx() - width, self.winfo_screenwidth() - width)
        y = min(self.winfo_pointery() - height, self.winfo_screenheight() - height)
        window.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        ctk.CTkLabel(
            window,
            text=(
                "Нажмите кнопку или сочетание"
                if kind == "instant_ocr" else
                "Нажмите хоткей OCR"
                if kind == "ocr"
                else "Нажмите хоткей перевода"
            ),
            font=("Arial", 18, "bold"),
        ).pack(pady=(22, 8))
        ctk.CTkLabel(window, text="Esc — отменить").pack()
        window.focus_force()
        threading.Thread(
            target=self.capture_hotkey,
            args=(kind,),
            daemon=True,
        ).start()

    def capture_hotkey(self, kind):
        try:
            captured = keyboard.read_hotkey(suppress=True)
            self.commands.put(("captured", kind, captured))
        except Exception as error:
            self.commands.put(("capture_failed", str(error)))

    def cancel_hotkey_capture(self, error=""):
        if self.hotkey_dialog:
            self.hotkey_dialog.destroy()
            self.hotkey_dialog = None
        self.hotkey_capture_kind = None
        self.resume_hotkey()
        if error:
            self.results.put(f"Не удалось считать хоткей: {error}")

    def apply_captured_hotkey(self, kind, captured):
        if self.hotkey_dialog:
            self.hotkey_dialog.destroy()
            self.hotkey_dialog = None
        self.hotkey_capture_kind = None
        if captured in ("esc", "escape"):
            self.resume_hotkey()
            return
        label = captured.upper()
        try:
            if kind == "instant_ocr":
                instant_hotkey_to_win32(captured)
                self.instant_ocr_key = captured
                self.instant_ocr_label = label
            elif kind == "ocr":
                self.register_ocr_hotkey(captured, label)
            else:
                self.register_hotkey(captured, label)
            self.save_settings()
        except Exception as error:
            self.results.put(f"Не удалось назначить хоткей: {error}")
        self.resume_hotkey()
        if self.tray:
            self.tray.update_menu()

    def make_menu_action(self, setting, value):
        def action(_icon, _item):
            if setting == "language":
                self.target_language = value
            else:
                self.set_translator_engine(value)
            self.save_settings()
            self.tray.update_menu()
        return action

    def set_translator_engine(self, value):
        previous = self.translator_engine
        self.translator_engine = value
        if value == "Yandex" and previous != value and self.enabled:
            yandex_web.warm_up(self.target_language)
        if previous == "Офлайн" and value != "Офлайн":
            offline_translator.unload()
        self.commands.put(("status_toast", self.translator_status_text()))

    def translator_status_text(self):
        if self.translator_engine == "Офлайн":
            pack = model_pack_manager.definition(self.offline_model_id)
            quality = pack["menu_label"].split(" · ", 1)[0]
            return f"Переводчик: Офлайн · {quality}"
        return f"Переводчик: {self.translator_engine}"

    def show_status_toast(self, message):
        if self.status_toast is None or not self.status_toast.winfo_exists():
            self.status_toast = StatusToast(self)
        bottom_offset = 48 if self.model_service_window_visible() else 0
        self.status_toast.show_message(message, bottom_offset=bottom_offset)

    def model_service_window_visible(self):
        for window in (self.model_download_window, self.model_move_window):
            if window is None:
                continue
            try:
                if window.winfo_exists() and window.winfo_viewable():
                    return True
            except tk.TclError:
                continue
        return False

    def make_menu_check(self, setting, value):
        def checked(_item):
            current = (
                self.target_language
                if setting == "language"
                else self.translator_engine
            )
            return current == value
        return checked

    def offline_model_label(self, pack_id):
        pack = model_pack_manager.definition(pack_id)
        installed = " ✓" if model_pack_manager.is_installed(pack_id) else ""
        return pack["menu_label"] + installed

    def models_directory_menu_text(self, _item):
        path = str(model_pack_manager.models_root)
        if len(path) > 44:
            path = "…" + path[-43:]
        return "Папка: " + path

    def apply_models_directory(self, selected_path):
        vl_ocr.stop()
        model_pack_manager.set_models_root(selected_path)
        self.save_settings()
        if self.tray:
            self.tray.update_menu()

    def finish_models_directory_move(self, selected_path):
        self.model_move_window = None
        self.apply_models_directory(selected_path)

    @staticmethod
    def models_directory_target(selected_path):
        selected_path = Path(selected_path).expanduser().resolve()
        if selected_path.name.casefold() == "qtranslate_models":
            return selected_path
        if models_storage_has_data(selected_path):
            return selected_path
        return selected_path / "QTranslate_models"

    @staticmethod
    def actual_models_source(configured_path):
        configured_path = Path(configured_path).expanduser().resolve()
        if models_storage_has_data(configured_path):
            return configured_path
        adjacent_path = (application_directory() / "models").resolve()
        if models_storage_has_data(adjacent_path):
            return adjacent_path
        return configured_path

    def choose_models_directory(self):
        if (
            self.model_download_window is not None
            and self.model_download_window.winfo_exists()
        ) or (
            self.model_move_window is not None
            and self.model_move_window.winfo_exists()
        ):
            messagebox.showinfo(
                "Папка моделей",
                "Дождитесь завершения текущей операции.",
                parent=self,
            )
            return
        configured = Path(model_pack_manager.models_root).resolve()
        current = self.actual_models_source(configured)
        initial = configured if configured.exists() else configured.parent
        selected = filedialog.askdirectory(
            title="Выберите место для папки QTranslate_models",
            initialdir=str(initial),
            parent=self,
            mustexist=False,
        )
        if not selected:
            return
        selected_path = self.models_directory_target(selected)
        if selected_path == current:
            return
        current_has_data = models_storage_has_data(current)
        if not current_has_data:
            self.apply_models_directory(selected_path)
            return
        decision = messagebox.askyesnocancel(
            "Папка моделей",
            "Перенести уже загруженные модели в новую папку?\n\n"
            "Да — перенести модели.\n"
            "Нет — использовать новую папку без переноса.",
            parent=self,
        )
        if decision is None:
            return
        offline_translator.unload()
        self.ocr_cancel_event.set()
        vl_ocr.stop()
        if not decision:
            self.apply_models_directory(selected_path)
            return
        self.model_move_window = ModelMoveWindow(
            self,
            lambda: move_models_storage(current, selected_path),
            self.finish_models_directory_move,
        )

    def open_models_directory(self):
        path = Path(model_pack_manager.models_root)
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(path)
        except OSError as error:
            messagebox.showerror(
                "Папка моделей",
                f"Не удалось открыть папку:\n{error}",
                parent=self,
            )

    def make_offline_model_text(self, pack_id):
        def text(_item):
            return self.offline_model_label(pack_id)
        return text

    def make_offline_model_action(self, pack_id):
        def action(_icon, _item):
            self.commands.put(("offline_model", pack_id))
        return action

    def make_offline_model_check(self, pack_id):
        def checked(_item):
            return (
                self.translator_engine == "Офлайн"
                and self.offline_model_id == pack_id
            )
        return checked

    def select_offline_model(self, pack_id):
        if self.model_move_window is not None and self.model_move_window.winfo_exists():
            self.show_status_toast("Дождитесь переноса моделей")
            return
        if model_pack_manager.is_installed(pack_id):
            self.finish_offline_model_install(pack_id)
            return
        if (
            self.model_download_window is not None
            and self.model_download_window.winfo_exists()
        ):
            self.model_download_window.lift()
            return
        self.model_download_window = ModelDownloadWindow(
            self,
            model_pack_manager,
            pack_id,
            self.finish_offline_model_install,
        )

    def finish_offline_model_install(self, pack_id):
        if self.model_download_window is not None and not self.model_download_window.winfo_exists():
            self.model_download_window = None
        if self.offline_model_id != pack_id:
            offline_translator.unload()
        self.offline_model_id = pack_id
        self.set_translator_engine("Офлайн")
        self.save_settings()
        if self.tray:
            self.tray.update_menu()

    def select_ocr_engine(self, engine):
        if engine not in OCR_ENGINES:
            return
        if engine == "rapidocr":
            self.pending_vl_ocr = False
            if (self.model_download_window is not None
                    and self.model_download_window.winfo_exists()
                    and self.model_download_window.pack_id == VL_PACK_ID):
                self.model_download_window.cancel()
            self.finish_ocr_engine_selection(engine)
            return
        if self.model_move_window is not None and self.model_move_window.winfo_exists():
            self.show_status_toast("Дождитесь переноса моделей")
            return
        if self.model_download_window is not None and self.model_download_window.winfo_exists():
            self.model_download_window.lift()
            return
        if model_pack_manager.is_installed(VL_PACK_ID):
            self.finish_ocr_engine_selection(engine)
            return
        self.show_status_toast("Загрузка OCR PaddleOCR-VL · 1,71 ГиБ")
        self.model_download_window = ModelDownloadWindow(
            self, model_pack_manager, VL_PACK_ID,
            lambda _pack: self.finish_ocr_engine_selection("paddleocr_vl"),
            on_cancel=self.cancel_vl_install,
        )

    def cancel_vl_install(self):
        self.model_download_window = None
        self.pending_vl_ocr = False
        if self.ocr_engine == "paddleocr_vl" and not model_pack_manager.is_installed(VL_PACK_ID):
            self.finish_ocr_engine_selection("rapidocr")

    def finish_ocr_engine_selection(self, engine):
        if self.model_download_window is not None and not self.model_download_window.winfo_exists():
            self.model_download_window = None
        if engine != self.ocr_engine:
            self.ocr_cancel_event.set()
            self.ocr_request_id += 1
            vl_ocr.stop()
            self.stop_ocr_progress()
            if self.popup_mode == "ocr_wait":
                self.withdraw()
                self.popup_visible = False
        self.ocr_engine = engine
        self.save_settings()
        if self.tray:
            self.tray.update_menu()
        self.show_status_toast("OCR: " + OCR_ENGINES[engine])
        if self.pending_vl_ocr:
            self.pending_vl_ocr = False
            self.after(100, self.open_ocr_overlay)

    def close_app(self):
        self.ocr_cancel_event.set()
        yandex_web.close()
        vl_ocr.stop()
        if self.model_download_window is not None and self.model_download_window.winfo_exists():
            self.model_download_window.cancel_event.set()
        self.save_settings()
        self.hide_selection_button()
        offline_translator.unload()
        self.hotkey_manager.close()
        keyboard.unhook_all()
        if self.tray:
            self.tray.stop()
        self.destroy()


def text_for_translation_service(text):
    stripped = text.strip()
    if re.fullmatch(
        r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+",
        stripped,
    ):
        return stripped.replace("_", " ")
    return text


def google_translate(text, target_language, source_language="auto"):
    source_language = source_language or "auto"
    request_params = {
        "client": "gtx",
        "sl": source_language,
        "tl": target_language,
        "dt": "t",
        "q": text,
    }
    headers = {"User-Agent": "Mozilla/5.0"}
    last_error = None
    for attempt, host in enumerate(
        ("translate.googleapis.com", "translate.google.com"),
    ):
        try:
            response = requests.get(
                f"https://{host}/translate_a/single",
                params=request_params,
                headers=headers,
                timeout=20,
            )
            response.raise_for_status()
            payload = response.json()
            translated = "".join(
                str(fragment[0])
                for fragment in payload[0]
                if fragment and fragment[0] is not None
            ).strip()
            if translated:
                return translated
            last_error = RuntimeError("Google вернул пустой перевод")
        except (
            requests.RequestException,
            ValueError,
            TypeError,
            IndexError,
        ) as error:
            last_error = error
        if attempt == 0:
            time.sleep(0.2)

    # Старый мобильный endpoint оставляем последним резервом: иногда он
    # доступен, когда JSON endpoint временно ограничивает запросы.
    try:
        result = GoogleTranslator(
            source=source_language,
            target=target_language,
        ).translate(text)
        if result:
            return result
    except Exception as error:
        last_error = error

    error_name = type(last_error).__name__ if last_error else "UnknownError"
    raise RuntimeError(
        "Google временно не отвечает после повторных попыток "
        f"({error_name}). Попробуйте ещё раз чуть позже."
    )


def perform_translation(text, target_language=None):
    automatic_direction = target_language is None
    configured_target = target_language or app.target_language
    service_text = text_for_translation_service(text)
    if app.translator_engine in ("LM Studio", "Ollama"):
        source_language = detect_language_fallback(text)
        display_target = configured_target
        if automatic_direction and source_language == configured_target:
            display_target = "ru" if configured_target == "en" else "en"
        result = llm_translate(
            service_text,
            configured_target,
            app.translator_engine,
            app.llm_settings[app.translator_engine],
            auto_reverse=automatic_direction,
        )
        return result, source_language, display_target, app.translator_engine

    if app.translator_engine == "Офлайн":
        source_language = detect_language_local(text)
        resolved_target = configured_target
        if automatic_direction and comparable_language_code(
            source_language
        ) == comparable_language_code(configured_target):
            resolved_target = "ru" if configured_target == "en" else "en"
        result = offline_translator.translate(
            service_text,
            source_language,
            resolved_target,
            app.offline_model_id,
        )
        model_name = model_pack_manager.definition(
            app.offline_model_id
        )["display_name"]
        return (
            result,
            source_language,
            resolved_target,
            f"Офлайн {model_name}",
        )

    if automatic_direction:
        source_language, resolved_target = resolve_translation_direction(
            text,
            configured_target,
        )
    else:
        try:
            source_language = yandex_detect_language(text)
        except Exception:
            source_language = detect_language_fallback(text)
        resolved_target = configured_target

    primary_provider = app.translator_engine
    try:
        if primary_provider in ("Yandex", "Yandex API"):
            if primary_provider == "Yandex":
                try:
                    result = yandex_web.translate(text, source_language, resolved_target)
                    return result, source_language, resolved_target, "Yandex · сайт"
                except yandex_web.SiteUnavailable:
                    pass
            result = yandex_translate(
                service_text,
                resolved_target,
                source_language,
            )
            label = "резерв API" if primary_provider == "Yandex" else "API"
            return result, source_language, resolved_target, f"Yandex · {label}"
        else:
            result = google_translate(
                service_text,
                resolved_target,
                source_language,
            )
        return result, source_language, resolved_target, primary_provider
    except Exception as primary_error:
        if not model_pack_manager.is_installed(app.offline_model_id):
            raise
        try:
            local_source = detect_language_local(text)
            local_target = configured_target
            if automatic_direction and comparable_language_code(
                local_source
            ) == comparable_language_code(configured_target):
                local_target = "ru" if configured_target == "en" else "en"
            result = offline_translator.translate(
                service_text,
                local_source,
                local_target,
                app.offline_model_id,
            )
        except Exception as offline_error:
            raise RuntimeError(
                f"{primary_error}; офлайн fallback: {offline_error}"
            ) from primary_error
        model_name = model_pack_manager.definition(
            app.offline_model_id
        )["display_name"]
        return (
            result,
            local_source,
            local_target,
            f"{primary_provider} → Офлайн {model_name}",
        )


def translate_task():
    if not translation_lock.acquire(blocking=False):
        return
    try:
        while modifier_keys_pressed():
            time.sleep(0.01)
        time.sleep(0.03)
        old_clipboard = pyperclip.paste()
        if old_clipboard.startswith("__qtranslate_"):
            old_clipboard = ""
        selected_text = ""
        try:
            pyperclip.copy("")
            send_native_ctrl_key("c")
            for _ in range(40):
                time.sleep(0.025)
                selected_text = pyperclip.paste()
                if selected_text:
                    break
        finally:
            pyperclip.copy(old_clipboard)
        if not selected_text:
            return
        app.results.put("Перевод...")
        try:
            (
                result,
                source_language,
                target_language,
                provider,
            ) = perform_translation(selected_text)
        except Exception as error:
            result = f"Ошибка перевода: {error}"
            app.results.put(result)
        else:
            app.results.put(
                (
                    "translation_result",
                    result,
                    source_language,
                    target_language,
                    provider,
                    yandex_web_url(selected_text, source_language, target_language)
                    if provider.startswith("Yandex · ") else "",
                )
            )
    finally:
        translation_lock.release()


def on_hotkey():
    if not app.enabled or translation_lock.locked():
        return
    if (
        app.last_selection_anchor is not None
        and time.monotonic() - app.last_selection_time <= 10
    ):
        app.popup_anchor = app.last_selection_anchor
    else:
        app.popup_anchor = foreground_text_anchor()
    app.popup_manually_moved = False
    threading.Thread(target=translate_task, daemon=True).start()


def on_ocr_hotkey():
    if not app.enabled or ocr_lock.locked():
        return
    app.commands.put("ocr")


if __name__ == "__main__":
    if sys.argv[1:] == ["--yandex-speed-self-test"]:
        # Only built-in neutral samples. Do not log user selections.
        try:
            samples = ("The train arrived on time.", "Two cats are sitting in the sunshine.",
                       "We walked across the bridge.")
            results = []
            timings = []
            for sample in samples:
                started = time.monotonic()
                results.append(yandex_web.translate(sample, "en", "ru"))
                timings.append(round(time.monotonic() - started, 3))
            print(json.dumps(timings))
            valid = len(set(results)) == len(samples) and all(
                re.search("[А-Яа-яЁё]", result) for result in results
            )
            raise SystemExit(0 if valid else 2)
        except yandex_web.SiteUnavailable:
            raise SystemExit(1)
        finally:
            yandex_web.close()
    if sys.argv[1:] == ["--yandex-web-self-test"]:
        try:
            result = yandex_web.translate("The train arrived on time.", "en", "ru")
            raise SystemExit(0 if re.search("[А-Яа-яЁё]", result) else 2)
        except yandex_web.SiteUnavailable:
            raise SystemExit(1)
        finally:
            yandex_web.close()
    if len(sys.argv) == 4 and sys.argv[1] == "--vl-ocr-self-test":
        try:
            model_pack_manager.set_models_root(sys.argv[2])
            result = vl_ocr.recognize(sys.argv[3])
            raise SystemExit(0 if result.strip() else 2)
        except Exception:
            raise SystemExit(1)
        finally:
            vl_ocr.stop()
    if len(sys.argv) == 3 and sys.argv[1] == "--ocr-self-test":
        try:
            raise SystemExit(0 if rapidocr_recognize(sys.argv[2]) else 2)
        except Exception:
            raise SystemExit(1)
    if len(sys.argv) >= 6 and sys.argv[1] == "--offline-self-test":
        try:
            self_test_result = offline_translator.translate(
                " ".join(sys.argv[5:]),
                sys.argv[3],
                sys.argv[4],
                sys.argv[2],
            )
            raise SystemExit(0 if self_test_result else 2)
        except Exception:
            raise SystemExit(1)

    app = SimpleQTranslate()
    try:
        app.register_hotkey(app.hotkey_spec, app.hotkey_label)
    except Exception as error:
        app.log_hotkey_event(f"translation registration failed: {error}")
        try:
            app.register_hotkey(DEFAULT_HOTKEY_SPEC, DEFAULT_HOTKEY_LABEL)
        except Exception as fallback_error:
            app.log_hotkey_event(
                f"translation fallback failed: {fallback_error}"
            )
    try:
        app.register_ocr_hotkey(
            app.ocr_hotkey_spec,
            app.ocr_hotkey_label,
        )
    except Exception as error:
        app.log_hotkey_event(f"ocr registration failed: {error}")
        try:
            app.register_ocr_hotkey(
                DEFAULT_OCR_HOTKEY_SPEC,
                DEFAULT_OCR_HOTKEY_LABEL,
            )
        except Exception as fallback_error:
            app.log_hotkey_event(f"ocr fallback failed: {fallback_error}")
    app.log_hotkey_event(
        "startup: "
        f"translation={app.hotkey_manager.is_alive('translation')}, "
        f"ocr={app.hotkey_manager.is_alive('ocr')}"
    )
    app.save_settings()
    app.start_tray()
    if app.enabled and app.translator_engine == "Yandex":
        yandex_web.warm_up(app.target_language)
    app.mainloop()
