"""Small non-activating status toast displayed above the Windows tray."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

import customtkinter as ctk


class StatusToast(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.hide_job = None
        self.overrideredirect(True)
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.configure(fg_color="#17191f")

        self.content = ctk.CTkFrame(
            self,
            fg_color="#17191f",
            border_width=1,
            border_color="#3e444e",
            corner_radius=6,
        )
        self.content.pack(fill="both", expand=True)
        self.label = ctk.CTkLabel(
            self.content,
            text="",
            height=34,
            anchor="w",
            font=("Arial", 11),
            text_color="#d6dbe2",
        )
        self.label.pack(fill="both", expand=True, padx=12, pady=2)
        self.withdraw()
        self.update_idletasks()
        self._make_non_activating()

    def _make_non_activating(self):
        if os.name != "nt":
            return
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(self.winfo_id()) or self.winfo_id()
        style = user32.GetWindowLongW(hwnd, -20)
        user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0013)

    def _position_above_tray(
        self, width: int, height: int, bottom_offset: int = 0
    ):
        margin = 8
        left = top = 0
        right = self.winfo_screenwidth()
        bottom = self.winfo_screenheight()
        if os.name == "nt":
            work_area = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(
                48, 0, ctypes.byref(work_area), 0
            ):
                left, top = work_area.left, work_area.top
                right, bottom = work_area.right, work_area.bottom
        x = max(left + margin, right - width - margin)
        y = max(top + margin, bottom - height - margin - bottom_offset)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def show_message(
        self,
        message: str,
        duration_ms: int = 1600,
        bottom_offset: int = 0,
    ):
        if self.hide_job is not None:
            self.after_cancel(self.hide_job)
            self.hide_job = None
        self.label.configure(text=message)
        self.update_idletasks()
        width = max(190, min(380, self.label.winfo_reqwidth() + 28))
        self._position_above_tray(width, 40, bottom_offset)
        self.deiconify()
        self.lift()
        self._make_non_activating()
        self.hide_job = self.after(duration_ms, self.hide_message)

    def hide_message(self):
        self.hide_job = None
        self.withdraw()
