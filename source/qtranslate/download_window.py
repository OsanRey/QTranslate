"""Minimal progress-only window used by all downloadable model packs."""

from __future__ import annotations

import ctypes
import queue
import threading
from ctypes import wintypes
from typing import Callable

import customtkinter as ctk

from .model_packs import DownloadCancelled, ModelPackManager


def _megabytes(value: int) -> int:
    return round(value / (1024 * 1024))


class ModelDownloadWindow(ctk.CTkToplevel):
    def __init__(
        self,
        parent,
        manager: ModelPackManager,
        pack_id: str,
        on_success: Callable[[str], None],
        on_cancel=None,
    ):
        super().__init__(parent)
        self.manager = manager
        self.pack_id = pack_id
        self.download_label = "OCR VL" if manager.definition(pack_id).get("category") == "ocr" else "Загрузка"
        self.on_success = on_success
        self.on_cancel = on_cancel
        self.cancel_event = threading.Event()
        self.worker = None
        self.events = queue.SimpleQueue()

        self.overrideredirect(True)
        self.geometry("340x40")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.configure(fg_color="#17191f")

        self.content = ctk.CTkFrame(
            self,
            fg_color="#17191f",
            border_width=1,
            border_color="#3e444e",
            corner_radius=6,
        )
        self.content.pack(fill="both", expand=True)
        self.content.grid_columnconfigure(1, weight=1)

        self.status_label = ctk.CTkLabel(
            self.content,
            text="Загрузка",
            width=54,
            height=28,
            anchor="w",
            font=("Arial", 10),
            text_color="#aeb6c2",
        )
        self.progress_bar = ctk.CTkProgressBar(
            self.content,
            width=120,
            height=7,
        )
        self.progress_bar.set(0)
        self.percent_label = ctk.CTkLabel(
            self.content,
            text="0%",
            width=32,
            height=28,
            font=("Arial", 10),
            text_color="#d6dbe2",
        )
        self.size_label = ctk.CTkLabel(
            self.content,
            text="0 / 0 МБ",
            width=76,
            height=28,
            anchor="e",
            font=("Arial", 10),
            text_color="#d6dbe2",
        )
        self.action_button = ctk.CTkButton(
            self.content,
            text="×",
            width=26,
            height=26,
            corner_radius=5,
            fg_color="transparent",
            hover_color="#30343d",
            border_width=1,
            border_color="#454b55",
            font=("Arial", 15),
            text_color="#d6dbe2",
            command=self.cancel,
        )
        self._show_normal_layout()
        self.after(10, self._position_above_tray)
        self.after(50, self._poll_events)
        self.start()

    def _position_above_tray(self):
        self.update_idletasks()
        margin = 8
        left = top = 0
        right = self.winfo_screenwidth()
        bottom = self.winfo_screenheight()
        if hasattr(ctypes, "windll"):
            work_area = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(
                48,  # SPI_GETWORKAREA
                0,
                ctypes.byref(work_area),
                0,
            ):
                left, top = work_area.left, work_area.top
                right, bottom = work_area.right, work_area.bottom
        x = max(left + margin, right - self.winfo_width() - margin)
        y = max(top + margin, bottom - self.winfo_height() - margin)
        self.geometry(f"+{x}+{y}")

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        self.cancel_event = threading.Event()
        self._show_normal_layout()

        def progress(downloaded, total, status):
            self.events.put(("progress", downloaded, total, status))

        def worker():
            try:
                self.manager.download(
                    self.pack_id,
                    progress,
                    self.cancel_event,
                )
            except DownloadCancelled:
                self.events.put(("cancelled",))
            except Exception as error:
                self.events.put(("error", str(error)))
            else:
                self.events.put(("complete",))

        self.worker = threading.Thread(target=worker, daemon=True)
        self.worker.start()

    def _poll_events(self):
        if not self.winfo_exists():
            return
        while not self.events.empty():
            event = self.events.get()
            if event[0] == "progress":
                self._apply_progress(*event[1:])
            elif event[0] == "error":
                if self.cancel_event.is_set():
                    self._cancelled()
                    return
                self._show_error(event[1])
            elif event[0] == "complete":
                if self.cancel_event.is_set():
                    self._cancelled()
                    return
                self._complete()
                return
            elif event[0] == "cancelled":
                self._cancelled()
                return
        self.after(50, self._poll_events)

    def _apply_progress(self, downloaded: int, total: int, status: str):
        if not self.winfo_exists():
            return
        fraction = min(1.0, downloaded / total) if total else 0.0
        self.progress_bar.set(fraction)
        self.percent_label.configure(text=f"{round(fraction * 100)}%")
        self.size_label.configure(
            text=f"{_megabytes(downloaded)} / {_megabytes(total)} МБ"
        )

    def _show_error(self, message: str):
        if not self.winfo_exists():
            return
        short_message = message.strip() or "Не удалось загрузить модель"
        if len(short_message) > 42:
            short_message = short_message[:39] + "…"
        self.progress_bar.grid_remove()
        self.percent_label.grid_remove()
        self.size_label.grid_remove()
        self.status_label.grid_configure(column=0, columnspan=4, sticky="ew")
        self.status_label.configure(
            text=short_message,
            text_color="#d98b8b",
        )
        self.action_button.configure(
            text="Повторить",
            width=72,
            font=("Arial", 10),
            command=self.start,
        )

    def _show_normal_layout(self):
        self.status_label.grid(
            row=0,
            column=0,
            padx=(8, 4),
            pady=6,
            sticky="w",
        )
        self.status_label.grid_configure(columnspan=1)
        self.status_label.configure(text=self.download_label, text_color="#aeb6c2")
        self.progress_bar.grid(
            row=0,
            column=1,
            padx=3,
            pady=6,
            sticky="ew",
        )
        self.percent_label.grid(row=0, column=2, padx=(4, 1), pady=6)
        self.size_label.grid(row=0, column=3, padx=(1, 5), pady=6)
        self.action_button.grid(row=0, column=4, padx=(0, 6), pady=6)
        self.action_button.configure(
            text="×",
            width=26,
            font=("Arial", 15),
            command=self.cancel,
        )

    def _complete(self):
        if not self.winfo_exists():
            return
        self.destroy()
        self.on_success(self.pack_id)

    def cancel(self):
        self.cancel_event.set()
        if self.worker and self.worker.is_alive():
            self.action_button.configure(state="disabled")
            self.status_label.configure(text="Отмена…")
            return
        self._cancelled()

    def _cancelled(self):
        self.destroy()
        if self.on_cancel:
            self.on_cancel()


class ModelMoveWindow(ctk.CTkToplevel):
    """Tiny non-blocking indicator for moving model storage."""

    def __init__(self, parent, worker, on_success):
        super().__init__(parent)
        self.worker_function = worker
        self.on_success = on_success
        self.events = queue.SimpleQueue()

        self.overrideredirect(True)
        self.geometry("340x40")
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
        self.content.grid_columnconfigure(1, weight=1)
        self.status_label = ctk.CTkLabel(
            self.content,
            text="Перенос",
            width=54,
            height=28,
            anchor="w",
            font=("Arial", 10),
            text_color="#aeb6c2",
        )
        self.status_label.grid(row=0, column=0, padx=(8, 4), pady=6)
        self.progress_bar = ctk.CTkProgressBar(
            self.content,
            height=7,
            mode="indeterminate",
        )
        self.progress_bar.grid(
            row=0,
            column=1,
            padx=(3, 8),
            pady=6,
            sticky="ew",
        )
        self.close_button = ctk.CTkButton(
            self.content,
            text="Закрыть",
            width=58,
            height=26,
            corner_radius=5,
            fg_color="transparent",
            hover_color="#30343d",
            border_width=1,
            border_color="#454b55",
            font=("Arial", 10),
            command=self.destroy,
        )
        self.progress_bar.start()
        self.after(10, self._position_above_tray)
        self.after(50, self._poll_events)
        threading.Thread(target=self._worker, daemon=True).start()

    def _position_above_tray(self):
        self.update_idletasks()
        margin = 8
        left = top = 0
        right = self.winfo_screenwidth()
        bottom = self.winfo_screenheight()
        if hasattr(ctypes, "windll"):
            work_area = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(
                48, 0, ctypes.byref(work_area), 0
            ):
                left, top = work_area.left, work_area.top
                right, bottom = work_area.right, work_area.bottom
        x = max(left + margin, right - self.winfo_width() - margin)
        y = max(top + margin, bottom - self.winfo_height() - margin)
        self.geometry(f"+{x}+{y}")

    def _worker(self):
        try:
            result = self.worker_function()
        except Exception as error:
            self.events.put(("error", str(error)))
        else:
            self.events.put(("complete", result))

    def _poll_events(self):
        if not self.winfo_exists():
            return
        while not self.events.empty():
            event = self.events.get()
            if event[0] == "complete":
                self.progress_bar.stop()
                self.destroy()
                self.on_success(event[1])
                return
            if event[0] == "error":
                self.progress_bar.stop()
                self.progress_bar.grid_remove()
                self.status_label.grid_configure(columnspan=2, sticky="ew")
                message = event[1].strip() or "Ошибка переноса"
                if len(message) > 39:
                    message = message[:36] + "…"
                self.status_label.configure(
                    text=message,
                    text_color="#d98b8b",
                )
                self.close_button.grid(
                    row=0,
                    column=2,
                    padx=(4, 6),
                    pady=6,
                )
                return
        self.after(50, self._poll_events)
