"""One-shot desktop capture, including GPU-rendered windowed games."""

import ctypes
import re
import time
from PIL import Image, ImageGrab


def capture_desktop(bounds, report=lambda message: None):
    """Capture before showing UI; release GPU resources after every snapshot."""
    left, top, right, bottom = bounds
    # GDI supplies disconnected/unsupported outputs if DXGI cannot capture them.
    image = None
    try:
        image = ImageGrab.grab(bbox=bounds, all_screens=True).convert("RGB")
    except Exception as error:
        report(f"OCR GDI capture failed: {error}")
    captured = 0
    try:
        import dxcam

        outputs = re.findall(r"Device\[(\d+)\] Output\[(\d+)\]", dxcam.output_info())
        for device, output in outputs:
            camera = None
            try:
                camera = dxcam.create(device_idx=int(device), output_idx=int(output),
                                      output_color="RGB", backend="dxgi")
                # Pinned DXcam 0.3.0: DXGI coordinates include negative origins
                # and avoid guessing the ordering of Windows monitor handles.
                rect = camera._output.desc.DesktopCoordinates
                deadline = time.monotonic() + 0.5
                frame = camera.grab(new_frame_only=False)
                while frame is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                    frame = camera.grab(new_frame_only=False)
                if frame is None:
                    raise RuntimeError("no desktop frame received")
                tile = Image.fromarray(frame).copy()
                if tile.size != (rect.right - rect.left, rect.bottom - rect.top):
                    raise RuntimeError("monitor geometry changed during capture")
                if image is None:
                    image = Image.new("RGB", (right - left, bottom - top))
                image.paste(tile, (rect.left - left, rect.top - top))
                captured += 1
            except Exception as error:
                report(f"OCR DXGI output {device}/{output} failed: {error}")
            finally:
                if camera is not None:
                    try:
                        camera.release()
                    except Exception:
                        pass
    except Exception as error:
        report(f"OCR DXGI unavailable: {error}")
    if image is None:
        raise RuntimeError("Не удалось получить кадр экрана")
    report(f"OCR snapshot: DXGI outputs={captured}, size={image.size}")
    return image


def raise_selection_window(window):
    """Make the mapped selector foreground above a borderless game."""
    window.update_idletasks()
    window.lift()
    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.GetAncestor.restype = ctypes.c_void_p
    user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_uint]
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    hwnd = user32.GetAncestor(window.winfo_id(), 2) or window.winfo_id()
    user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x43)
    user32.SetForegroundWindow(hwnd)
    window.focus_force()
