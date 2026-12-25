"""Versioned, resumable model-pack downloads with integrity checks."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
from pathlib import Path
from typing import Callable

import requests


ProgressCallback = Callable[[int, int, str], None]


class ModelPackError(RuntimeError):
    """A model pack could not be installed or verified."""


class DownloadCancelled(ModelPackError):
    """The user cancelled a download; partial files are kept for resume."""


def models_storage_has_data(
    models_root: str | os.PathLike[str],
) -> bool:
    """Return whether a directory contains QTranslate model-pack data."""
    root = Path(models_root)
    try:
        for category in ("translate", "ocr"):
            category_root = root / category
            if category_root.is_dir() and any(
                item.is_file() for item in category_root.rglob("*")
            ):
                return True
    except OSError:
        return False
    return False


def move_models_storage(
    source_root: str | os.PathLike[str],
    target_root: str | os.PathLike[str],
) -> Path:
    """Move all model-pack data after validating roots and conflicts."""
    source = Path(source_root).resolve()
    target = Path(target_root).resolve()
    if source == target:
        return target
    if source in target.parents or target in source.parents:
        raise ModelPackError(
            "Новая папка не должна находиться внутри текущей и наоборот"
        )
    target.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        return target
    entries = list(source.iterdir())
    conflicts = [entry.name for entry in entries if (target / entry.name).exists()]
    if conflicts:
        raise ModelPackError(
            "В новой папке уже есть: " + ", ".join(conflicts[:3])
        )
    for entry in entries:
        shutil.move(str(entry), str(target / entry.name))
    return target


def application_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


class ModelPackManager:
    def __init__(self, models_root: str | os.PathLike[str] | None = None):
        manifest_path = Path(__file__).with_name("model_packs.json")
        with manifest_path.open("r", encoding="utf-8") as manifest_file:
            manifest = json.load(manifest_file)
        if manifest.get("schema_version") != 1:
            raise ModelPackError("Неподдерживаемая версия manifest model packs")
        self.packs = manifest["packs"]
        self.models_root = Path(models_root or application_directory() / "models")

    def set_models_root(self, models_root: str | os.PathLike[str]):
        self.models_root = Path(models_root).expanduser().resolve()

    def definitions(self, category: str | None = None):
        items = self.packs.items()
        if category is not None:
            items = (
                (pack_id, pack)
                for pack_id, pack in items
                if pack.get("category") == category
            )
        return sorted(
            items,
            key=lambda item: (
                item[1].get("menu_order", 1000),
                item[0],
            ),
        )

    def definition(self, pack_id: str) -> dict:
        try:
            return self.packs[pack_id]
        except KeyError as error:
            raise ModelPackError(f"Неизвестный пакет модели: {pack_id}") from error

    def pack_directory(self, pack_id: str) -> Path:
        pack = self.definition(pack_id)
        return self.models_root / pack["category"] / pack_id

    def marker_path(self, pack_id: str) -> Path:
        return self.pack_directory(pack_id) / ".installed.json"

    def is_installed(self, pack_id: str) -> bool:
        pack = self.definition(pack_id)
        marker_path = self.marker_path(pack_id)
        try:
            with marker_path.open("r", encoding="utf-8") as marker_file:
                marker = json.load(marker_file)
        except (OSError, ValueError):
            return False
        if not isinstance(marker, dict) or marker.get("pack_id") != pack_id or marker.get("version") != pack["version"]:
            return False
        pack_dir = self.pack_directory(pack_id)
        try:
            return all(
                (pack_dir / file_info["path"]).is_file()
                and (pack_dir / file_info["path"]).stat().st_size == file_info["size"]
                for file_info in pack["files"]
            )
        except OSError:
            return False

    @staticmethod
    def _sha256(path: Path, cancel_event: threading.Event | None = None) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("Загрузка отменена")
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    def verify_pack(self, pack_id: str) -> bool:
        pack = self.definition(pack_id)
        pack_dir = self.pack_directory(pack_id)
        for file_info in pack["files"]:
            path = pack_dir / file_info["path"]
            if not path.is_file() or path.stat().st_size != file_info["size"]:
                return False
            if self._sha256(path) != file_info["sha256"]:
                return False
        return True

    def download(
        self,
        pack_id: str,
        progress: ProgressCallback,
        cancel_event: threading.Event,
    ) -> Path:
        pack = self.definition(pack_id)
        pack_dir = self.pack_directory(pack_id)
        pack_dir.mkdir(parents=True, exist_ok=True)
        total = int(pack["total_bytes"])
        completed = 0

        for file_info in pack["files"]:
            if cancel_event.is_set():
                raise DownloadCancelled("Загрузка отменена")
            final_path = pack_dir / file_info["path"]
            part_path = final_path.with_name(final_path.name + ".part")
            final_path.parent.mkdir(parents=True, exist_ok=True)

            if final_path.is_file():
                if (
                    final_path.stat().st_size == file_info["size"]
                    and self._sha256(final_path, cancel_event) == file_info["sha256"]
                ):
                    part_path.unlink(missing_ok=True)
                    completed += file_info["size"]
                    progress(completed, total, "Проверка файлов")
                    continue
                final_path.unlink()

            self._download_file(
                file_info,
                part_path,
                completed,
                total,
                progress,
                cancel_event,
            )
            if part_path.stat().st_size != file_info["size"]:
                raise ModelPackError(f"Неверный размер файла {file_info['path']}")
            progress(completed + file_info["size"], total, "Проверка SHA-256")
            if self._sha256(part_path, cancel_event) != file_info["sha256"]:
                part_path.unlink(missing_ok=True)
                raise ModelPackError(f"Не совпал SHA-256 файла {file_info['path']}")
            os.replace(part_path, final_path)
            completed += file_info["size"]
            progress(completed, total, "Установка модели")

        marker = {
            "pack_id": pack_id,
            "version": pack["version"],
            "files": {
                item["path"]: item["sha256"] for item in pack["files"]
            },
        }
        temporary_marker = self.marker_path(pack_id).with_suffix(".json.part")
        with temporary_marker.open("w", encoding="utf-8") as marker_file:
            json.dump(marker, marker_file, ensure_ascii=False, indent=2)
        os.replace(temporary_marker, self.marker_path(pack_id))
        return pack_dir

    def _download_file(
        self,
        file_info: dict,
        part_path: Path,
        completed: int,
        total: int,
        progress: ProgressCallback,
        cancel_event: threading.Event,
    ) -> None:
        expected_size = int(file_info["size"])
        last_error: Exception | None = None
        for source_url in file_info["sources"]:
            if cancel_event.is_set():
                raise DownloadCancelled("Загрузка отменена")
            existing = part_path.stat().st_size if part_path.exists() else 0
            if existing > expected_size:
                part_path.unlink()
                existing = 0
            headers = {"User-Agent": "SimpleQTranslate/1.0"}
            if existing:
                headers["Range"] = f"bytes={existing}-"
            try:
                with requests.get(
                    source_url,
                    headers=headers,
                    stream=True,
                    timeout=(15, 90),
                ) as response:
                    if response.status_code == 416 and existing == expected_size:
                        return
                    response.raise_for_status()
                    append = existing > 0 and response.status_code == 206
                    if not append:
                        existing = 0
                    mode = "ab" if append else "wb"
                    with part_path.open(mode) as destination:
                        for chunk in response.iter_content(chunk_size=1024 * 1024):
                            if cancel_event.is_set():
                                raise DownloadCancelled("Загрузка отменена")
                            if not chunk:
                                continue
                            destination.write(chunk)
                            existing += len(chunk)
                            progress(
                                min(completed + existing, total),
                                total,
                                "Загрузка офлайн-модели",
                            )
                if part_path.stat().st_size == expected_size:
                    return
                last_error = ModelPackError(
                    f"Недокачан файл {file_info['path']}"
                )
            except DownloadCancelled:
                raise
            except (OSError, requests.RequestException) as error:
                last_error = error
        error_name = type(last_error).__name__ if last_error else "UnknownError"
        raise ModelPackError(
            f"Не удалось скачать {file_info['path']} ({error_name})"
        )
