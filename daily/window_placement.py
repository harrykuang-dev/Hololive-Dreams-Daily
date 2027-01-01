"""Restore an optional, locally saved game window at task boundaries."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes as win
from dataclasses import dataclass
import json
import time

from .inputs import Cancelled


class WindowPlacementError(RuntimeError):
    pass


@dataclass(frozen=True)
class WindowPlacement:
    left: int
    top: int
    width: int
    height: int

    @classmethod
    def load(cls, root):
        try:
            path = root / 'config/game-window.json'
            raw = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise WindowPlacementError(f'無法讀取遊戲視窗設定：{error}') from error
        if (not isinstance(raw, dict) or set(raw) != {'left', 'top', 'width', 'height'}
                or any(type(value) is not int for value in raw.values())
                or any(not -(2**31) <= raw[key] < 2**31 for key in ('left', 'top'))
                or any(not 0 < raw[key] < 2**31 for key in ('width', 'height'))):
            raise WindowPlacementError('遊戲視窗的尺寸或座標設定無效')
        return cls(**raw)


class MonitorInfo(ctypes.Structure):
    _fields_ = [('size', win.DWORD), ('bounds', win.RECT), ('work', win.RECT), ('flags', win.DWORD)]


def _api(user, name, result, *args):
    method = getattr(user, name)
    method.restype, method.argtypes = result, args
    return method


@contextmanager
def _physical_pixels(user):
    set_context = _api(user, 'SetThreadDpiAwarenessContext', ctypes.c_void_p, ctypes.c_void_p)
    previous = set_context(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    if not previous:
        raise WindowPlacementError('無法以實體像素讀取遊戲視窗')
    try:
        yield
    finally:
        set_context(previous)


def _identity(user, hwnd):
    window_class = ctypes.create_unicode_buffer(32)
    title = ctypes.create_unicode_buffer(64)
    read_class = _api(user, 'GetClassNameW', ctypes.c_int, win.HWND, win.LPWSTR, ctypes.c_int)
    read_title = _api(user, 'GetWindowTextW', ctypes.c_int, win.HWND, win.LPWSTR, ctypes.c_int)
    process = _api(user, 'GetWindowThreadProcessId', win.DWORD, win.HWND, ctypes.POINTER(win.DWORD))
    pid = win.DWORD()
    if (not process(hwnd, ctypes.byref(pid)) or not pid.value
            or not read_class(hwnd, window_class, len(window_class)) or window_class.value != 'UnityWndClass'
            or not read_title(hwnd, title, len(title)) or title.value != 'hololive-Dreams'):
        raise WindowPlacementError('無法確認日常任務連線的遊戲視窗')
    return pid.value


def _read_placement(user, hwnd):
    rect_pointer = ctypes.POINTER(win.RECT)
    get_window = _api(user, 'GetWindowRect', win.BOOL, win.HWND, rect_pointer)
    get_client = _api(user, 'GetClientRect', win.BOOL, win.HWND, rect_pointer)
    frame, client = win.RECT(), win.RECT()
    if not get_window(hwnd, ctypes.byref(frame)) or not get_client(hwnd, ctypes.byref(client)):
        raise WindowPlacementError('無法讀取遊戲視窗尺寸')
    return WindowPlacement(frame.left, frame.top, client.right, client.bottom)


def restore_game_window(hwnd, placement, stopping):
    """Verify the saved client size and frame position before game input."""
    if stopping():
        raise Cancelled('已停止')
    user = ctypes.WinDLL('user32', use_last_error=True)
    with _physical_pixels(user):
        pid = _identity(user, hwnd)
        visible = _api(user, 'IsWindowVisible', win.BOOL, win.HWND)
        minimized = _api(user, 'IsIconic', win.BOOL, win.HWND)
        maximized = _api(user, 'IsZoomed', win.BOOL, win.HWND)

        def is_normal():
            return visible(hwnd) and not minimized(hwnd) and not maximized(hwnd)

        def check():
            if stopping():
                raise Cancelled('已停止')
            if _identity(user, hwnd) != pid:
                raise WindowPlacementError('遊戲視窗已變更，停止調整')

        if is_normal() and _read_placement(user, hwnd) == placement:
            return False

        get_style = _api(user, 'GetWindowLongW', win.LONG, win.HWND, ctypes.c_int)
        get_dpi = _api(user, 'GetDpiForWindow', win.UINT, win.HWND)
        rect_pointer = ctypes.POINTER(win.RECT)
        adjust = _api(user, 'AdjustWindowRectExForDpi', win.BOOL, rect_pointer,
                      win.DWORD, win.BOOL, win.DWORD, win.UINT)
        client = win.RECT(0, 0, placement.width, placement.height)
        if not adjust(ctypes.byref(client), get_style(hwnd, -16), False, get_style(hwnd, -20), get_dpi(hwnd)):
            raise WindowPlacementError('無法計算遊戲視窗外框')

        width, height = client.right - client.left, client.bottom - client.top
        area = win.RECT(placement.left, placement.top, placement.left + width, placement.top + height)
        monitor_from_rect = _api(user, 'MonitorFromRect', win.HANDLE, rect_pointer, win.DWORD)
        monitor_info = _api(user, 'GetMonitorInfoW', win.BOOL, win.HANDLE, ctypes.POINTER(MonitorInfo))
        monitor = monitor_from_rect(ctypes.byref(area), 0)
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        if (not monitor or not monitor_info(monitor, ctypes.byref(info))
                or area.left < info.work.left or area.top < info.work.top
                or area.right > info.work.right or area.bottom > info.work.bottom):
            raise WindowPlacementError('已保存的遊戲視窗超出目前螢幕可用範圍')

        deadline = time.monotonic() + 3
        if not is_normal():
            check()
            show = _api(user, 'ShowWindowAsync', win.BOOL, win.HWND, ctypes.c_int)
            show(hwnd, 1)  # SW_SHOWNORMAL
            while not is_normal():
                check()
                if time.monotonic() >= deadline:
                    raise WindowPlacementError('遊戲未能回到一般視窗模式')
                time.sleep(.05)

        check()
        set_pos = _api(user, 'SetWindowPos', win.BOOL, win.HWND, win.HWND,
                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, win.UINT)
        # A collapsed Unity window can ignore normal size negotiation.
        # NOSENDCHANGING still delivers WM_SIZE when the client is resized.
        flags = 0x4000 | 0x0400 | 0x0040 | 0x0010 | 0x0004
        # ASYNCWINDOWPOS | NOSENDCHANGING | SHOWWINDOW | NOACTIVATE | NOZORDER
        if not set_pos(hwnd, None, area.left, area.top, width, height, flags):
            raise WindowPlacementError(f'Windows 無法調整遊戲視窗：{ctypes.get_last_error()}')
        while True:
            check()
            if is_normal() and _read_placement(user, hwnd) == placement:
                return True
            if time.monotonic() >= deadline:
                raise WindowPlacementError('未能確認已保存的遊戲視窗尺寸及位置，未執行任務')
            time.sleep(.05)


def settlement_obstruction(hwnd, placement, x, y):
    user = ctypes.WinDLL('user32', use_last_error=True)
    with _physical_pixels(user):
        _identity(user, hwnd)
        foreground = _api(user, 'GetForegroundWindow', win.HWND)
        if foreground() != hwnd:
            return True, None
        current = _read_placement(user, hwnd)
        point = win.POINT(round(x * current.width / 1280), round(y * current.height / 720))
        convert = _api(user, 'ClientToScreen', win.BOOL, win.HWND, ctypes.POINTER(win.POINT))
        if not convert(hwnd, ctypes.byref(point)):
            raise WindowPlacementError('無法確認多人結算按鈕位置')
        hit = _api(user, 'WindowFromPoint', win.HWND, win.POINT)(point)
        if hit == hwnd:
            return False, None
        if not hit or current != placement:
            return True, None
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        monitor = _api(user, 'MonitorFromWindow', win.HANDLE, win.HWND, win.DWORD)(hwnd, 0)
        read = _api(user, 'GetMonitorInfoW', win.BOOL, win.HANDLE, ctypes.POINTER(MonitorInfo))
        if not monitor or not read(monitor, ctypes.byref(info)) or current.left <= info.work.left:
            return True, None
        point.x -= current.left - info.work.left
        if _api(user, 'WindowFromPoint', win.HWND, win.POINT)(point) != hwnd:
            return True, None
        return True, WindowPlacement(info.work.left, current.top, current.width, current.height)
