"""Check whether a foreground capture still targets the game window."""
import ctypes
from ctypes import wintypes


def game_in_foreground(hwnd):
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    foreground = user32.GetForegroundWindow
    foreground.restype = wintypes.HWND
    iconic = user32.IsIconic
    iconic.argtypes = [wintypes.HWND]
    visible = user32.IsWindowVisible
    visible.argtypes = [wintypes.HWND]
    return foreground() == hwnd and not iconic(hwnd) and bool(visible(hwnd))


def request_game_foreground(hwnd):
    """Try once after Start; Windows can deny activation from a worker."""
    if idle_seconds() < 3:
        return
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    iconic = user32.IsIconic
    iconic.argtypes = [wintypes.HWND]
    if iconic(hwnd):
        restore = user32.ShowWindowAsync
        restore.argtypes = [wintypes.HWND, ctypes.c_int]
        restore(hwnd, 9)  # SW_RESTORE
    activate = user32.SetForegroundWindow
    activate.argtypes = [wintypes.HWND]
    if activate(hwnd) or game_in_foreground(hwnd):
        return
    try:
        from comtypes import COMError, CoInitialize, CoUninitialize
        from comtypes.client import CreateObject, GetModule
        CoInitialize()
    except (ImportError, OSError):
        return
    try:
        api = GetModule('UIAutomationCore.dll')
        ui = CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
        ui.ElementFromHandle(hwnd).SetFocus()
    except (COMError, OSError):
        return
    finally:
        CoUninitialize()


def game_pid(hwnd):
    from .window_placement import _identity
    return _identity(ctypes.WinDLL('user32', use_last_error=True), hwnd)


def idle_seconds():
    info = (wintypes.DWORD * 2)(8, 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0
    return ((ctypes.windll.kernel32.GetTickCount() - info[1]) & 0xffffffff) / 1000


def recover_foreground(recording, pid, stopping, placement):
    import time
    from .inputs import Cancelled, InputFailure
    from .window_placement import restore_game_window
    hwnd = recording.hwnd
    deadline = time.monotonic() + 180
    next_request = 0
    stable = None
    attempts = 0
    while time.monotonic() < deadline:
        if stopping():
            raise Cancelled('已停止')
        status = recording.check() or {}
        if game_pid(hwnd) != pid:
            raise InputFailure('遊戲視窗已變更，停止恢復')
        now = time.monotonic()
        if not game_in_foreground(hwnd):
            stable = None
            if now >= next_request and idle_seconds() >= 3:
                if attempts >= 4:
                    break
                if placement is not None:
                    restore_game_window(hwnd, placement, stopping)
                request_game_foreground(hwnd)
                attempts += 1
                next_request = now + 3
        elif stable is None:
            if placement is not None:
                restore_game_window(hwnd, placement, stopping)
            stable = time.monotonic()
        elif (now - stable >= .35 and not status.get('focus_paused')
              and status.get('game_frame_at', now) > stable and game_in_foreground(hwnd)):
            return status.get('focus_epoch', 0)
        time.sleep(.1)
    raise InputFailure('無法安全恢復遊戲前景，已暫停操作')
