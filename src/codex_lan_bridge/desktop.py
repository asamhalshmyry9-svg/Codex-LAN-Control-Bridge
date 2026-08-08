from __future__ import annotations

import asyncio
import base64
import ctypes
import os
import re
import threading
import time
from ctypes import wintypes
from pathlib import PureWindowsPath
from typing import Any

from . import __version__
from .config import load_settings, update_settings


class DesktopOperationError(RuntimeError):
    pass


if os.name == "nt":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    ULONG_PTR = wintypes.WPARAM

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", INPUTUNION)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetDesktopWindow.restype = wintypes.HWND
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindowAsync.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetActiveWindow.argtypes = [wintypes.HWND]
    user32.SetActiveWindow.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.SetThreadExecutionState.restype = wintypes.DWORD
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
        ctypes.POINTER(BITMAPINFO),
        wintypes.UINT,
    ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_CONTINUOUS = 0x80000000
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
BI_RGB = 0
SW_RESTORE = 9
PW_RENDERFULLCONTENT = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
HWND_TOPMOST = wintypes.HWND(-1)
HWND_NOTOPMOST = wintypes.HWND(-2)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_NOOWNERZORDER = 0x0200


VK: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
}
VK.update({f"f{number}": 0x6F + number for number in range(1, 25)})


class AvailabilityGuard:
    def __init__(self) -> None:
        settings = load_settings()
        self._persistent = bool(settings.get("keep_remote_available", False))
        self._leases: dict[str, float] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._active = False
        self._last_result = 0
        self._last_keepalive = 0.0
        self._thread = threading.Thread(
            target=self._run,
            name="CodexLanBridgeAvailabilityGuard",
            daemon=True,
        )
        self._thread.start()

    def acquire(self, owner: str, ttl_sec: int | float = 600) -> dict[str, Any]:
        owner = str(owner or "codex").strip()[:128] or "codex"
        ttl = max(30, min(float(ttl_sec), 86_400))
        with self._lock:
            self._leases[owner] = time.monotonic() + ttl
        self._wake_and_wait()
        return self.status()

    def release(self, owner: str) -> dict[str, Any]:
        with self._lock:
            self._leases.pop(str(owner or "codex").strip() or "codex", None)
        self._wake_and_wait()
        return self.status()

    def set_persistent(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._persistent = bool(enabled)
        update_settings(keep_remote_available=bool(enabled))
        self._wake_and_wait()
        return self.status()

    def _wake_and_wait(self) -> None:
        desired = self._desired()
        self._wake.set()
        deadline = time.monotonic() + 2.0
        while self._active != desired and time.monotonic() < deadline:
            time.sleep(0.01)

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self._expire_locked(now)
            leases = {
                owner: max(0, round(expires_at - now, 1))
                for owner, expires_at in self._leases.items()
            }
            return {
                "persistent": self._persistent,
                "temporary": bool(leases),
                "requested": self._persistent or bool(leases),
                "active": self._active,
                "leases": leases,
                "execution_state_result": self._last_result,
                "last_input_keepalive": self._last_keepalive,
                "manual_lock_and_sleep_allowed": True,
            }

    def _expire_locked(self, now: float) -> None:
        self._leases = {owner: expires for owner, expires in self._leases.items() if expires > now}

    def _desired(self) -> bool:
        with self._lock:
            self._expire_locked(time.monotonic())
            return self._persistent or bool(self._leases)

    def _run(self) -> None:
        while True:
            desired = self._desired()
            if os.name == "nt":
                flags = ES_CONTINUOUS
                if desired:
                    flags |= ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
                self._last_result = int(kernel32.SetThreadExecutionState(flags))
                if desired and _input_desktop_available():
                    # A zero-distance mouse event resets user-idle policies without moving the pointer.
                    # It cannot unlock a manually locked Windows session.
                    try:
                        _send_inputs([_mouse_input(MOUSEEVENTF_MOVE)])
                        self._last_keepalive = time.time()
                    except DesktopOperationError:
                        # Secure/locked desktops reject injected input. Keep the
                        # power request alive without crossing that boundary.
                        pass
            self._active = desired and bool(self._last_result)
            self._wake.wait(timeout=45 if desired else 300)
            self._wake.clear()


_availability_guard: AvailabilityGuard | None = None
_availability_guard_lock = threading.Lock()


def get_availability_guard() -> AvailabilityGuard:
    global _availability_guard
    with _availability_guard_lock:
        if _availability_guard is None:
            _availability_guard = AvailabilityGuard()
        return _availability_guard


def availability(payload: dict[str, Any]) -> dict[str, Any]:
    guard = get_availability_guard()
    action = str(payload.get("action") or "status").lower()
    owner = str(payload.get("owner") or "codex")
    if action == "status":
        return guard.status()
    if action == "acquire":
        return guard.acquire(owner, payload.get("ttl_sec", 600))
    if action == "release":
        return guard.release(owner)
    if action in {"set_persistent", "persistent"}:
        return guard.set_persistent(bool(payload.get("enabled", True)))
    raise DesktopOperationError(f"Unsupported availability action: {action}")


def _require_windows() -> None:
    if os.name != "nt":
        raise DesktopOperationError("Desktop control is available only on Windows.")


def _virtual_bounds() -> tuple[int, int, int, int]:
    x = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    y = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    width = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    height = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    if width <= 0 or height <= 0:
        raise DesktopOperationError("No interactive Windows desktop is available.")
    return x, y, width, height


def _input_desktop_available() -> bool:
    handle = user32.OpenInputDesktop(0, False, 0x0100)
    if not handle:
        return False
    user32.CloseDesktop(handle)
    return True


def _window_text(hwnd: int) -> str:
    length = int(user32.GetWindowTextLengthW(hwnd))
    buffer = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def _window_class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def _process_details(pid: int) -> tuple[str | None, str | None]:
    if pid <= 0:
        return None, None
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None, None
    try:
        capacity = wintypes.DWORD(32_768)
        buffer = ctypes.create_unicode_buffer(capacity.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(capacity)):
            return None, None
        process_path = buffer.value
        return PureWindowsPath(process_path).name, process_path
    finally:
        kernel32.CloseHandle(handle)


def _window_rect(hwnd: int, *, client: bool = False) -> tuple[int, int, int, int]:
    if not user32.IsWindow(hwnd):
        raise DesktopOperationError(f"Window does not exist: {hwnd}")
    if client:
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            raise DesktopOperationError(f"GetClientRect failed: {ctypes.get_last_error()}")
        origin = wintypes.POINT(rect.left, rect.top)
        if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            raise DesktopOperationError(f"ClientToScreen failed: {ctypes.get_last_error()}")
        return origin.x, origin.y, rect.right - rect.left, rect.bottom - rect.top
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise DesktopOperationError(f"GetWindowRect failed: {ctypes.get_last_error()}")
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _window_info(hwnd: int) -> dict[str, Any]:
    if not hwnd or not user32.IsWindow(hwnd):
        raise DesktopOperationError(f"Window does not exist: {hwnd}")
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process_name, process_path = _process_details(int(pid.value))
    x, y, width, height = _window_rect(hwnd)
    client_x, client_y, client_width, client_height = _window_rect(hwnd, client=True)
    return {
        "hwnd": int(hwnd),
        "title": _window_text(hwnd),
        "class_name": _window_class(hwnd),
        "pid": int(pid.value),
        "process_name": process_name,
        "process_path": process_path,
        "visible": bool(user32.IsWindowVisible(hwnd)),
        "minimized": bool(user32.IsIconic(hwnd)),
        "topmost": _window_is_topmost(hwnd),
        "foreground": int(hwnd) == int(user32.GetForegroundWindow() or 0),
        "rect": {"x": x, "y": y, "width": width, "height": height},
        "client_rect": {
            "x": client_x,
            "y": client_y,
            "width": client_width,
            "height": client_height,
        },
    }


def _window_is_topmost(hwnd: int) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        raise DesktopOperationError(f"Window does not exist: {hwnd}")
    return bool(int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE)) & WS_EX_TOPMOST)


def _set_window_topmost(hwnd: int, enabled: bool) -> None:
    insert_after = HWND_TOPMOST if enabled else HWND_NOTOPMOST
    flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_NOOWNERZORDER
    if not user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags):
        raise DesktopOperationError(f"SetWindowPos failed for {hwnd}: {ctypes.get_last_error()}")
    deadline = time.monotonic() + 0.5
    while _window_is_topmost(hwnd) != enabled and time.monotonic() < deadline:
        time.sleep(0.01)
    if _window_is_topmost(hwnd) != enabled:
        state = "topmost" if enabled else "not-topmost"
        raise DesktopOperationError(f"Window {hwnd} did not become {state}.")


def capabilities() -> dict[str, Any]:
    _require_windows()
    x, y, width, height = _virtual_bounds()
    return {
        "platform": "windows",
        "bridge_version": __version__,
        "interactive_desktop": _input_desktop_available(),
        "virtual_screen": {"x": x, "y": y, "width": width, "height": height},
        "operations": ["availability", "capabilities", "windows", "screenshot", "activate", "mouse", "key", "type", "batch"],
        "capture": ["virtual-screen", "visible-window", "print-window", "temporary-topmost-window"],
        "input": "SendInput",
    }


def list_windows(payload: dict[str, Any]) -> dict[str, Any]:
    _require_windows()
    title_pattern = str(payload.get("title") or "").strip()
    regex = re.compile(title_pattern, re.IGNORECASE) if title_pattern else None
    process_pattern = str(payload.get("process") or "").strip()
    process_regex = re.compile(process_pattern, re.IGNORECASE) if process_pattern else None
    include_hidden = bool(payload.get("include_hidden", False))
    limit = max(1, min(int(payload.get("limit", 256)), 1024))
    foreground = int(user32.GetForegroundWindow() or 0)
    windows: list[dict[str, Any]] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd: int, _lparam: int) -> bool:
        if len(windows) >= limit:
            return False
        visible = bool(user32.IsWindowVisible(hwnd))
        if not include_hidden and not visible:
            return True
        title = _window_text(hwnd)
        if not title or (regex and regex.search(title) is None):
            return True
        try:
            info = _window_info(hwnd)
        except DesktopOperationError:
            return True
        rect = info["rect"]
        width, height = rect["width"], rect["height"]
        if width <= 0 or height <= 0:
            return True
        if process_regex and not any(
            process_regex.search(value) is not None
            for value in (info["process_name"], info["process_path"])
            if value
        ):
            return True
        windows.append(info)
        return True

    callback = callback_type(visit)
    ctypes.set_last_error(0)
    if not user32.EnumWindows(callback, 0):
        error = ctypes.get_last_error()
        if error:
            raise DesktopOperationError(f"EnumWindows failed: {error}")
    return {"windows": windows, "count": len(windows), "foreground_hwnd": foreground}


def _capture_bgra(x: int, y: int, width: int, height: int, hwnd: int | None, print_window: bool) -> bytes:
    if width <= 0 or height <= 0 or width * height > 33_177_600:
        raise DesktopOperationError(f"Invalid capture size: {width}x{height}")
    screen_dc = user32.GetDC(0)
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old_object = gdi32.SelectObject(memory_dc, bitmap)
    try:
        captured = False
        if hwnd and print_window:
            captured = bool(user32.PrintWindow(hwnd, memory_dc, PW_RENDERFULLCONTENT))
        if not captured:
            captured = bool(gdi32.BitBlt(memory_dc, 0, 0, width, height, screen_dc, x, y, SRCCOPY | CAPTUREBLT))
        if not captured:
            raise DesktopOperationError(f"Desktop capture failed: {ctypes.get_last_error()}")
        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = BI_RGB
        buffer = ctypes.create_string_buffer(width * height * 4)
        rows = gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer, ctypes.byref(info), 0)
        if rows != height:
            raise DesktopOperationError(f"GetDIBits returned {rows}/{height} rows")
        return buffer.raw
    finally:
        if old_object:
            gdi32.SelectObject(memory_dc, old_object)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if memory_dc:
            gdi32.DeleteDC(memory_dc)
        if screen_dc:
            user32.ReleaseDC(0, screen_dc)


def _capture_with_temporary_topmost(
    x: int,
    y: int,
    width: int,
    height: int,
    hwnd: int | None,
    print_window: bool,
    *,
    enabled: bool,
    settle_ms: int,
) -> tuple[bytes, dict[str, Any]]:
    requested = bool(hwnd and enabled)
    was_topmost = _window_is_topmost(hwnd) if hwnd else None
    state = {
        "requested": requested,
        "was_topmost": was_topmost,
        "applied": False,
        "restored": False,
        "settle_ms": settle_ms if requested else 0,
    }
    if requested and not was_topmost:
        _set_window_topmost(hwnd, True)
        state["applied"] = True
        if settle_ms:
            time.sleep(settle_ms / 1000)
    try:
        return _capture_bgra(x, y, width, height, hwnd, print_window), state
    finally:
        if state["applied"]:
            _set_window_topmost(hwnd, False)
        state["restored"] = bool(not hwnd or _window_is_topmost(hwnd) == was_topmost)


def screenshot(payload: dict[str, Any]) -> dict[str, Any]:
    _require_windows()
    hwnd_value = payload.get("hwnd")
    hwnd = int(hwnd_value) if hwnd_value not in (None, "") else None
    client = bool(payload.get("client", False))
    window = _window_info(hwnd) if hwnd else None
    if hwnd:
        x, y, width, height = _window_rect(hwnd, client=client)
    else:
        x, y, width, height = _virtual_bounds()
    region = payload.get("region")
    if isinstance(region, dict):
        x = int(region.get("x", x))
        y = int(region.get("y", y))
        width = int(region.get("width", width))
        height = int(region.get("height", height))
    requested_print_window = bool(payload.get("print_window", bool(hwnd)))
    # PrintWindow paints the full non-client window at (0, 0). It cannot be
    # cropped as a client-area capture without shifting pixels, so client
    # captures use the visible screen region and share coordinates with input.
    effective_print_window = requested_print_window and bool(hwnd) and not client
    temporary_topmost = bool(hwnd and payload.get("topmost", True))
    settle_ms = max(0, min(int(payload.get("topmost_settle_ms", 100)), 1000))
    raw, topmost = _capture_with_temporary_topmost(
        x,
        y,
        width,
        height,
        hwnd,
        effective_print_window,
        enabled=temporary_topmost,
        settle_ms=settle_ms,
    )

    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PyQt6.QtGui import QImage

    image = QImage(raw, width, height, width * 4, QImage.Format.Format_ARGB32).copy()
    max_width = max(320, min(int(payload.get("max_width", 1920)), 7680))
    if image.width() > max_width:
        image = image.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
    image_format = str(payload.get("format") or "jpeg").lower()
    if image_format not in {"jpeg", "jpg", "png"}:
        raise DesktopOperationError("Screenshot format must be jpeg or png.")
    qt_format = b"JPG" if image_format in {"jpeg", "jpg"} else b"PNG"
    quality = max(20, min(int(payload.get("quality", 78)), 100))
    encoded = QByteArray()
    output = QBuffer(encoded)
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(output, qt_format.decode("ascii"), quality if qt_format == b"JPG" else -1):
        raise DesktopOperationError("Qt failed to encode screenshot.")
    data = bytes(encoded)
    max_bytes = max(256 * 1024, min(int(payload.get("max_bytes", 3_500_000)), 12_000_000))
    if len(data) > max_bytes:
        raise DesktopOperationError(
            f"Encoded screenshot is {len(data)} bytes; lower max_width/quality or use jpeg (limit {max_bytes})."
        )
    return {
        "image_b64": base64.b64encode(data).decode("ascii"),
        "mime_type": "image/jpeg" if qt_format == b"JPG" else "image/png",
        "bytes": len(data),
        "width": image.width(),
        "height": image.height(),
        "source_rect": {"x": x, "y": y, "width": width, "height": height},
        "coordinate_mapping": {
            "image_to_source_scale_x": width / image.width(),
            "image_to_source_scale_y": height / image.height(),
            "mouse_space": "window-client" if hwnd and client else "virtual-screen",
            "use_hwnd_for_mouse": bool(hwnd and client),
        },
        "client": client,
        "capture_method": "print-window" if effective_print_window else "screen-copy",
        "temporary_topmost": topmost,
        "window": window,
        "hwnd": hwnd,
        "captured_at": time.time(),
    }


def activate(payload: dict[str, Any]) -> dict[str, Any]:
    _require_windows()
    hwnd = int(payload.get("hwnd") or 0)
    if not hwnd or not user32.IsWindow(hwnd):
        raise DesktopOperationError(f"Window does not exist: {hwnd}")
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.ShowWindowAsync(hwnd, SW_RESTORE)
    if user32.IsIconic(hwnd):
        time.sleep(0.05)
    foreground = int(user32.GetForegroundWindow() or 0)
    current_thread = int(kernel32.GetCurrentThreadId())
    foreground_thread = int(user32.GetWindowThreadProcessId(foreground, None)) if foreground else 0
    target_thread = int(user32.GetWindowThreadProcessId(hwnd, None))
    attached_threads: list[int] = []
    for thread_id in dict.fromkeys((foreground_thread, target_thread)):
        if thread_id and thread_id != current_thread:
            if user32.AttachThreadInput(current_thread, thread_id, True):
                attached_threads.append(thread_id)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        for thread_id in reversed(attached_threads):
            user32.AttachThreadInput(current_thread, thread_id, False)

    deadline = time.monotonic() + 0.5
    now = int(user32.GetForegroundWindow() or 0)
    while now != hwnd and time.monotonic() < deadline:
        time.sleep(0.01)
        now = int(user32.GetForegroundWindow() or 0)
    if now != hwnd:
        # A synthetic Alt press is the documented foreground-lock escape used
        # by desktop automation. It is always released before retrying focus.
        _send_inputs([_key_input(VK["alt"]), _key_input(VK["alt"], True)])
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            now = int(user32.GetForegroundWindow() or 0)
            if now == hwnd:
                break
            time.sleep(0.01)
    if now != hwnd:
        raise DesktopOperationError(
            f"Window activation failed: requested {hwnd}, foreground is {now}. Input was not sent."
        )
    return {"hwnd": hwnd, "foreground_hwnd": now, "activated": True, "title": _window_text(hwnd)}


def _send_inputs(items: list[INPUT]) -> None:
    if not items:
        return
    array_type = INPUT * len(items)
    sent = int(user32.SendInput(len(items), array_type(*items), ctypes.sizeof(INPUT)))
    if sent != len(items):
        raise DesktopOperationError(f"SendInput accepted {sent}/{len(items)} events: {ctypes.get_last_error()}")


def _mouse_input(flags: int, data: int = 0, dx: int = 0, dy: int = 0) -> INPUT:
    return INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0))


def _resolve_point(payload: dict[str, Any]) -> tuple[int, int] | None:
    if payload.get("x") is None or payload.get("y") is None:
        return None
    x, y = int(payload["x"]), int(payload["y"])
    hwnd_value = payload.get("hwnd")
    if hwnd_value not in (None, ""):
        hwnd = int(hwnd_value)
        point = wintypes.POINT(x, y)
        if not user32.ClientToScreen(hwnd, ctypes.byref(point)):
            raise DesktopOperationError(f"ClientToScreen failed: {ctypes.get_last_error()}")
        x, y = point.x, point.y
    return x, y


def _absolute_mouse_move(x: int, y: int) -> INPUT:
    vx, vy, width, height = _virtual_bounds()
    normalized_x = round((x - vx) * 65535 / max(1, width - 1))
    normalized_y = round((y - vy) * 65535 / max(1, height - 1))
    return _mouse_input(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        dx=max(0, min(65535, normalized_x)),
        dy=max(0, min(65535, normalized_y)),
    )


def _rect_matches(expected: dict[str, Any] | None, actual: tuple[int, int, int, int]) -> bool:
    if not isinstance(expected, dict):
        return False
    x, y, width, height = actual
    return all(
        int(expected.get(key, 0)) == value
        for key, value in (("x", x), ("y", y), ("width", width), ("height", height))
    )


def _validate_screenshot_guard(payload: dict[str, Any]) -> None:
    guard = payload.get("screenshot_guard")
    if not isinstance(guard, dict):
        return
    captured_at = float(guard.get("captured_at") or 0)
    if captured_at <= 0:
        raise DesktopOperationError("Screenshot guard is missing captured_at.")
    if time.time() - captured_at > 300:
        raise DesktopOperationError("Screenshot is stale; capture again before sending input.")
    expected_hwnd = int(guard.get("hwnd") or 0)
    payload_hwnd = int(payload.get("hwnd") or 0)
    if expected_hwnd != payload_hwnd:
        raise DesktopOperationError("Screenshot HWND does not match the input target.")
    if expected_hwnd:
        current = _window_info(expected_hwnd)
        expected_window = guard.get("window") or {}
        if expected_window.get("pid") and int(expected_window["pid"]) != current["pid"]:
            raise DesktopOperationError("Screenshot window identity changed; input was not sent.")
        if expected_window.get("process_path") and expected_window["process_path"] != current["process_path"]:
            raise DesktopOperationError("Screenshot window process changed; input was not sent.")
        if expected_window.get("rect") and expected_window["rect"] != current["rect"]:
            raise DesktopOperationError("Screenshot window geometry changed; input was not sent.")
        client = bool(guard.get("client"))
        if not _rect_matches(guard.get("source_rect"), _window_rect(expected_hwnd, client=client)):
            raise DesktopOperationError("Screenshot source geometry changed; input was not sent.")
    elif not _rect_matches(guard.get("source_rect"), _virtual_bounds()):
        raise DesktopOperationError("Virtual screen geometry changed; input was not sent.")


def mouse(payload: dict[str, Any]) -> dict[str, Any]:
    _require_windows()
    _validate_screenshot_guard(payload)
    if payload.get("activate") and payload.get("hwnd"):
        activate({"hwnd": payload["hwnd"]})
    action = str(payload.get("action") or "click").lower()
    point = _resolve_point(payload)
    items: list[INPUT] = []
    if point is not None:
        items.append(_absolute_mouse_move(*point))
    button = str(payload.get("button") or "left").lower()
    flags = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }
    if action == "move":
        if point is None:
            raise DesktopOperationError("Mouse move requires x and y.")
    elif action in {"click", "double_click", "down", "up"}:
        if button not in flags:
            raise DesktopOperationError(f"Unsupported mouse button: {button}")
        down_flag, up_flag = flags[button]
        if action == "down":
            items.append(_mouse_input(down_flag))
        elif action == "up":
            items.append(_mouse_input(up_flag))
        else:
            count = 2 if action == "double_click" else max(1, min(int(payload.get("count", 1)), 10))
            for _ in range(count):
                items.extend((_mouse_input(down_flag), _mouse_input(up_flag)))
    elif action in {"scroll", "hscroll"}:
        delta = int(payload.get("delta", 0))
        if not delta:
            raise DesktopOperationError("Mouse scroll requires a non-zero delta.")
        items.append(_mouse_input(MOUSEEVENTF_WHEEL if action == "scroll" else MOUSEEVENTF_HWHEEL, delta))
    else:
        raise DesktopOperationError(f"Unsupported mouse action: {action}")
    _send_inputs(items)
    cursor = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(cursor))
    return {"action": action, "button": button, "cursor": {"x": cursor.x, "y": cursor.y}, "events": len(items)}


def _vk_for(key_name: str) -> int:
    normalized = key_name.strip().lower().replace("-", "").replace("_", "")
    for known, value in VK.items():
        if known.replace("_", "") == normalized:
            return value
    if len(key_name) == 1 and key_name.upper() in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
        return ord(key_name.upper())
    raise DesktopOperationError(f"Unsupported key name: {key_name}")


def _key_input(vk: int, key_up: bool = False) -> INPUT:
    return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if key_up else 0, 0, 0))


def key(payload: dict[str, Any]) -> dict[str, Any]:
    _require_windows()
    if payload.get("activate") and payload.get("hwnd"):
        activate({"hwnd": payload["hwnd"]})
    value = payload.get("keys") or payload.get("key")
    if isinstance(value, str):
        names = [item.strip() for item in value.split("+") if item.strip()]
    elif isinstance(value, list):
        names = [str(item).strip() for item in value if str(item).strip()]
    else:
        names = []
    if not names:
        raise DesktopOperationError("Key operation requires key or keys.")
    virtual_keys = [_vk_for(item) for item in names]
    action = str(payload.get("action") or "press").lower()
    repeat = max(1, min(int(payload.get("repeat", 1)), 100))
    items: list[INPUT] = []
    for _ in range(repeat):
        if action in {"press", "down"}:
            items.extend(_key_input(vk) for vk in virtual_keys)
        if action in {"press", "up"}:
            items.extend(_key_input(vk, True) for vk in reversed(virtual_keys))
    if action not in {"press", "down", "up"}:
        raise DesktopOperationError(f"Unsupported key action: {action}")
    _send_inputs(items)
    return {"keys": names, "action": action, "repeat": repeat, "events": len(items)}


def type_text(payload: dict[str, Any]) -> dict[str, Any]:
    _require_windows()
    if payload.get("activate") and payload.get("hwnd"):
        activate({"hwnd": payload["hwnd"]})
    value = str(payload.get("text") or "")
    if len(value) > 100_000:
        raise DesktopOperationError("Text input is limited to 100000 characters.")
    interval_ms = max(0, min(int(payload.get("interval_ms", 0)), 1000))
    units = [int.from_bytes(value.encode("utf-16le")[index : index + 2], "little") for index in range(0, len(value.encode("utf-16le")), 2)]
    if interval_ms:
        for unit in units:
            _send_inputs(
                [
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(0, unit, KEYEVENTF_UNICODE, 0, 0)),
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)),
                ]
            )
            time.sleep(interval_ms / 1000)
    else:
        items: list[INPUT] = []
        for unit in units:
            items.extend(
                [
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(0, unit, KEYEVENTF_UNICODE, 0, 0)),
                    INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)),
                ]
            )
        _send_inputs(items)
    return {"characters": len(value), "utf16_units": len(units), "interval_ms": interval_ms}


def batch(payload: dict[str, Any]) -> dict[str, Any]:
    actions = payload.get("actions")
    if not isinstance(actions, list) or not actions:
        raise DesktopOperationError("Batch requires a non-empty actions list.")
    if len(actions) > 64:
        raise DesktopOperationError("Batch is limited to 64 actions.")
    results: list[dict[str, Any]] = []
    total_pause_ms = 0
    held_keys: list[str] = []
    held_buttons: list[str] = []

    def release_held() -> list[dict[str, Any]]:
        released: list[dict[str, Any]] = []
        if held_keys:
            released.append(key({"keys": list(held_keys), "action": "up"}))
            held_keys.clear()
        for button in reversed(held_buttons):
            released.append(mouse({"action": "up", "button": button}))
        held_buttons.clear()
        return released

    try:
        for index, item in enumerate(actions):
            if not isinstance(item, dict):
                raise DesktopOperationError(f"Batch action {index} must be an object.")
            operation = str(item.get("op") or item.get("operation") or "")
            action_payload = {key: value for key, value in item.items() if key not in {"op", "operation"}}
            if operation == "pause":
                pause_ms = max(0, min(int(action_payload.get("ms", 0)), 5000))
                total_pause_ms += pause_ms
                if total_pause_ms > 30_000:
                    raise DesktopOperationError("Batch pause time is limited to 30 seconds.")
                time.sleep(pause_ms / 1000)
                results.append({"pause_ms": pause_ms})
                continue
            if operation not in {"activate", "mouse", "key", "type"}:
                raise DesktopOperationError(f"Batch does not allow operation: {operation}")
            result = execute_desktop_operation(f"desktop.{operation}", action_payload)
            results.append(result)
            if operation == "key":
                names = list(result.get("keys") or [])
                if result.get("action") == "down":
                    held_keys.extend(name for name in names if name not in held_keys)
                elif result.get("action") == "up":
                    held_keys = [name for name in held_keys if name not in names]
            elif operation == "mouse":
                button = str(result.get("button") or "left")
                if result.get("action") == "down" and button not in held_buttons:
                    held_buttons.append(button)
                elif result.get("action") == "up" and button in held_buttons:
                    held_buttons.remove(button)
    except Exception:
        release_held()
        raise
    auto_released = release_held()
    return {
        "results": results,
        "count": len(results),
        "auto_released": auto_released,
    }


def execute_desktop_operation(op: str, payload: dict[str, Any]) -> dict[str, Any]:
    operation = op.removeprefix("desktop.")
    handlers = {
        "availability": availability,
        "capabilities": capabilities,
        "windows": list_windows,
        "screenshot": screenshot,
        "activate": activate,
        "mouse": mouse,
        "key": key,
        "type": type_text,
        "batch": batch,
    }
    handler = handlers.get(operation)
    if handler is None:
        raise DesktopOperationError(f"Unsupported desktop operation: {operation}")
    if operation != "availability":
        get_availability_guard().acquire("desktop-auto", payload.get("availability_ttl_sec", 600))
    if handler is capabilities:
        return capabilities()
    return handler(payload)


async def execute_desktop_operation_async(op: str, payload: dict[str, Any]) -> dict[str, Any]:
    return await asyncio.to_thread(execute_desktop_operation, op, payload)
