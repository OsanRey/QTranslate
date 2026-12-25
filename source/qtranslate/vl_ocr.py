"""Optional local PaddleOCR-VL worker. No user-managed LLM server required."""
from __future__ import annotations

import atexit
import base64
import hashlib
import os
from pathlib import Path, PurePosixPath
import secrets
import socket
import subprocess
import threading
import time
import zipfile

import requests

from .ocr_layout import OCRText

VL_PACK_ID = 'paddleocr_vl_1_6'
OCR_ENGINES = {'rapidocr': 'Быстрый · PP-OCR',
               'paddleocr_vl': 'Многоязычный · PaddleOCR-VL (экспериментальный)'}


def prepare_runtime(pack_dir: Path) -> Path:
    """Extract only a previously verified runtime archive; reject unsafe paths."""
    runtime = pack_dir / 'runtime'
    runtime.mkdir(exist_ok=True)
    with zipfile.ZipFile(pack_dir / 'runtime.zip') as archive:
        entries = archive.infolist()
        if sum(info.file_size for info in entries) > 250 * 1024 * 1024:
            raise RuntimeError('Слишком большой архив движка OCR')
        for info in entries:
            name = PurePosixPath(info.filename.replace('\\', '/'))
            if (name.is_absolute() or '..' in name.parts or ':' in str(name)
                    or (info.external_attr >> 16) & 0o170000 == 0o120000):
                raise RuntimeError('Небезопасный путь в архиве OCR')
        for info in entries:
            if info.is_dir():
                continue
            target = runtime.joinpath(*PurePosixPath(info.filename.replace('\\', '/')).parts)
            if runtime.resolve() not in target.resolve().parents:
                raise RuntimeError('Небезопасный каталог движка OCR')
            payload = archive.read(info)
            if target.is_file() and hashlib.sha256(target.read_bytes()).digest() == hashlib.sha256(payload).digest():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + '.part')
            part.write_bytes(payload)
            os.replace(part, target)
    executables = list(runtime.rglob('llama-server.exe'))
    if len(executables) != 1:
        raise RuntimeError('В пакете отсутствует движок PaddleOCR-VL')
    return executables[0]


def parse_ocr_response(payload: dict) -> OCRText:
    try:
        choice = payload['choices'][0]
        if choice.get('finish_reason') != 'stop':
            raise RuntimeError('PaddleOCR-VL не завершил текст. Выделите меньшую область.')
        text = choice['message']['content']
        if not isinstance(text, str):
            raise ValueError()
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise RuntimeError('PaddleOCR-VL вернул некорректный ответ') from error
    text = text.strip()
    # Remove only a complete Markdown code wrapper, never modify recognized words.
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0].startswith('```') and lines[-1] == '```':
        text = '\n'.join(lines[1:-1]).strip()
    return OCRText(text, preserve_lines=True)


class _KillOnCloseJob:
    """Windows owns cleanup even if the parent is terminated unexpectedly."""
    def __init__(self, process):
        self.handle = None
        if os.name != 'nt':
            return
        import ctypes as c
        from ctypes import wintypes as w
        class Basic(c.Structure):
            _fields_ = [('PerProcessUserTimeLimit', c.c_int64), ('PerJobUserTimeLimit', c.c_int64),
                        ('LimitFlags', w.DWORD), ('MinimumWorkingSetSize', c.c_size_t),
                        ('MaximumWorkingSetSize', c.c_size_t), ('ActiveProcessLimit', w.DWORD),
                        ('Affinity', c.c_size_t), ('PriorityClass', w.DWORD), ('SchedulingClass', w.DWORD)]
        class IO(c.Structure):
            _fields_ = [(name, c.c_uint64) for name in ('ReadOperationCount', 'WriteOperationCount',
                        'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]
        class Extended(c.Structure):
            _fields_ = [('BasicLimitInformation', Basic), ('IoInfo', IO),
                        ('ProcessMemoryLimit', c.c_size_t), ('JobMemoryLimit', c.c_size_t),
                        ('PeakProcessMemoryUsed', c.c_size_t), ('PeakJobMemoryUsed', c.c_size_t)]
        kernel = c.WinDLL('kernel32', use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
        kernel.CreateJobObjectW.restype = w.HANDLE
        kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        kernel.CloseHandle.argtypes = [w.HANDLE]
        handle = kernel.CreateJobObjectW(None, None)
        limits = Extended()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if not handle or not kernel.SetInformationJobObject(handle, 9, c.byref(limits), c.sizeof(limits)):
            if handle:
                kernel.CloseHandle(handle)
            raise RuntimeError('Не удалось создать изолированный процесс OCR')
        if not kernel.AssignProcessToJobObject(handle, w.HANDLE(int(process._handle))):
            kernel.CloseHandle(handle)
            raise RuntimeError('Не удалось привязать процесс OCR к программе')
        self.kernel, self.handle = kernel, handle

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class PaddleVLOCR:
    def __init__(self, manager, idle_seconds=180, request_seconds=180):
        self.manager = manager
        self.idle_seconds = idle_seconds
        self.request_seconds = request_seconds
        self._state = threading.RLock()
        self._operation = threading.Lock()
        self._process = None
        self._job = None
        self._cancel = threading.Event()
        self._timer = None
        self._root = None
        self._url = None
        self._key = None
        atexit.register(self.stop)

    def stop(self):
        """Nonblocking for Tk; cancels in-flight work and releases model memory."""
        with self._state:
            self._cancel.set()
            if self._timer:
                self._timer.cancel()
                self._timer = None
            process, job = self._process, self._job
            self._process = self._job = None
            self._root = None
            if process and process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
            if job:
                job.close()

    def _stop_if_current(self, token):
        with self._state:
            if self._cancel is token:
                self.stop()

    def _start(self, session, token):
        root = self.manager.pack_directory(VL_PACK_ID).resolve()
        with self._state:
            if self._process and self._process.poll() is None and self._root == root:
                return self._url
        installed = self.manager.is_installed(VL_PACK_ID)
        if installed and not self.manager.verify_pack(VL_PACK_ID):
            # Let the next menu selection repair the package, rather than staying
            # stuck on a size-only installation marker after same-size corruption.
            self.manager.marker_path(VL_PACK_ID).unlink(missing_ok=True)
            installed = False
        if not installed:
            raise RuntimeError('Пакет PaddleOCR-VL отсутствует или повреждён. Выберите его в меню OCR для загрузки.')
        executable = prepare_runtime(root)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        key = secrets.token_hex(24)
        command = [str(executable), '-m', str(root / 'model.gguf'), '--mmproj', str(root / 'mmproj.gguf'),
                   '--host', '127.0.0.1', '--port', str(port), '--api-key', key,
                   '--ctx-size', '8192', '--parallel', '1', '--threads', str(min(4, os.cpu_count() or 1)),
                   '--n-gpu-layers', '0', '--no-mmproj-offload', '--no-warmup', '--no-webui',
                   '--image-max-tokens', '2048']
        # Do not inherit user/global server settings, prompts or remote model URLs.
        environment = {k: v for k, v in os.environ.items() if not k.startswith('LLAMA_')}
        with self._state:
            if token.is_set():
                raise RuntimeError('Распознавание отменено')
            process = subprocess.Popen(command, cwd=str(executable.parent), env=environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self._process = process
            try:
                self._job = _KillOnCloseJob(process)
            except Exception:
                process.terminate()
                self._process = None
                raise
            self._root, self._key, self._url = root, key, f'http://127.0.0.1:{port}'
        session.headers['Authorization'] = f'Bearer {key}'
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and not token.is_set():
            if process.poll() is not None:
                raise RuntimeError('Движок PaddleOCR-VL завершился при запуске. Можно вернуться на быстрый OCR.')
            try:
                response = session.get(self._url + '/health', timeout=(1, 2))
                if response.status_code == 200:
                    return self._url
            except requests.RequestException:
                pass
            token.wait(0.2)
        raise RuntimeError('PaddleOCR-VL: запуск отменён или превышено время ожидания')

    def recognize(self, image_path, cancel_event=None):
        if not self._operation.acquire(blocking=False):
            raise RuntimeError('PaddleOCR-VL уже распознаёт другую область')
        token = cancel_event if cancel_event is not None else threading.Event()
        watchdog = None
        try:
            with self._state:
                if token.is_set():
                    raise RuntimeError('Распознавание отменено')
                if self._process and self._root != self.manager.pack_directory(VL_PACK_ID).resolve():
                    self.stop()
                if self._timer:
                    self._timer.cancel()
                self._cancel = token
            with requests.Session() as session:
                session.trust_env = False  # image must never go through an HTTP proxy
                url = self._start(session, token)
                session.headers['Authorization'] = f'Bearer {self._key}'
                data = base64.b64encode(Path(image_path).read_bytes()).decode('ascii')
                watchdog = threading.Timer(self.request_seconds, self._stop_if_current, args=(token,))
                watchdog.daemon = True
                watchdog.start()
                response = session.post(url + '/v1/chat/completions', json={
                    'messages': [{'role': 'user', 'content': [
                        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + data}},
                        {'type': 'text', 'text': 'OCR:'}]}],
                    'temperature': 0, 'max_tokens': 4096, 'stream': False,
                }, timeout=(5, self.request_seconds))
                response.raise_for_status()
                result = parse_ocr_response(response.json())
                if token.is_set():
                    raise RuntimeError('Распознавание отменено или превышено время ожидания')
                return result
        except requests.RequestException as error:
            self._stop_if_current(token)
            raise RuntimeError('PaddleOCR-VL не ответил, отменён или превысил время ожидания. Попробуйте меньшую область.') from error
        except Exception:
            self._stop_if_current(token)
            raise
        finally:
            if watchdog:
                watchdog.cancel()
            with self._state:
                if not token.is_set() and self._process:
                    self._timer = threading.Timer(self.idle_seconds, self._stop_if_current, args=(token,))
                    self._timer.daemon = True
                    self._timer.start()
            self._operation.release()
