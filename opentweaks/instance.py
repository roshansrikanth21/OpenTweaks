"""One OpenTweaks at a time. Each copy keeps the undo file in memory and writes it back
whole, so two of them would wipe out each other's undo backups.

The lock is an open file in the data folder. Windows closes it when the process ends,
however it ends, so a crash never leaves a stale lock behind.
"""
from __future__ import annotations

import ctypes
import json
import os
import time
from ctypes import wintypes as w

from . import engine

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
_k32.CreateFileW.restype = w.HANDLE
_k32.WriteFile.argtypes = [w.HANDLE, ctypes.c_char_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p]
_k32.CloseHandle.argtypes = [w.HANDLE]
_WNDENUM = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
_u32.EnumWindows.argtypes = [_WNDENUM, w.LPARAM]
_u32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
_u32.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
_u32.GetLastActivePopup.argtypes = [w.HWND]
_u32.GetLastActivePopup.restype = w.HWND
for _f in (_u32.IsWindowVisible, _u32.IsIconic, _u32.SetForegroundWindow):
    _f.argtypes = [w.HWND]
_u32.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
_u32.GetForegroundWindow.restype = w.HWND
_u32.FlashWindow.argtypes = [w.HWND, w.BOOL]
_u32.SetWindowPos.argtypes = [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]

_INVALID = ctypes.c_void_p(-1).value
_GENERIC_WRITE, _SHARE_READ, _CREATE_ALWAYS = 0x40000000, 1, 2
_ACCESS_DENIED, _SHARING_VIOLATION = 5, 32


class AlreadyRunning(RuntimeError):
    def __init__(self):
        super().__init__("OpenTweaks is already running: another window, a command in a terminal, or "
                         "another Windows account. Close it there first")


def _path():
    return engine.data_dir() / "running.lock"


class Lock:
    """held is False when this account can't write to the data folder: then it can't
    write the undo file either, so running next to another copy does no harm."""

    def __init__(self, handle):
        self._handle = handle

    @property
    def held(self) -> bool:
        return self._handle is not None

    def release(self) -> None:
        if self._handle is not None:
            _k32.CloseHandle(self._handle)
            self._handle = None


def acquire(kind: str) -> Lock:
    """kind is "window" or "command". Raises AlreadyRunning if another copy has it.
    Take it before reading the undo file."""
    # Others may read the file (to find out who has it) but not open it for writing.
    h = _k32.CreateFileW(str(_path()), _GENERIC_WRITE, _SHARE_READ, None, _CREATE_ALWAYS, 0x80, None)
    if h == _INVALID:
        err = ctypes.get_last_error()
        if err == _SHARING_VIOLATION:
            raise AlreadyRunning()
        if err == _ACCESS_DENIED and not engine.is_admin():
            return Lock(None)
        raise ctypes.WinError(err)
    data = json.dumps({"pid": os.getpid(), "kind": kind}).encode()
    _k32.WriteFile(h, data, len(data), ctypes.byref(w.DWORD()), None)
    return Lock(h)


def _holder() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _window_of(pid: int):
    found = []

    def visit(hwnd, _):
        owner = w.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _u32.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(64)
            _u32.GetClassNameW(hwnd, name, 64)
            if name.value == "TkTopLevel":
                found.append(hwnd)
        return True
    _u32.EnumWindows(_WNDENUM(visit), 0)
    return found[0] if found else None


def show_running(wait: float = 15.0) -> bool:
    """Brings the running copy's window to the front. False if it has none (a command,
    or a window in another Windows session). Waits for a copy that is still starting,
    e.g. after a double double-click."""
    end = time.monotonic() + wait
    while True:
        who = _holder()
        if who.get("kind") == "command" or not who and time.monotonic() > end - wait + 2:
            return False
        hwnd = _window_of(who["pid"]) if isinstance(who.get("pid"), int) else None
        if hwnd:
            if _u32.IsIconic(hwnd):
                _u32.ShowWindow(hwnd, 9)  # SW_RESTORE
            # A dialog on top of it, if one is open; otherwise the window itself.
            top = _u32.GetLastActivePopup(hwnd) or hwnd
            _u32.SetForegroundWindow(top)
            if _u32.GetForegroundWindow() != top:
                # Windows only lets some processes hand over the focus. Raising the window
                # is always allowed: make it topmost, then normal again. 0x13 = don't move,
                # resize or activate.
                for z in (-1, -2):  # HWND_TOPMOST, HWND_NOTOPMOST
                    _u32.SetWindowPos(top, w.HWND(z), 0, 0, 0, 0, 0x13)
                _u32.FlashWindow(top, True)
            return True
        if time.monotonic() > end:
            return False
        time.sleep(0.2)


def acquire_or_show(wait: float = 15.0) -> Lock | None:
    """For a new window: the lock, or None after bringing the running copy forward.
    Keeps trying both, since the other copy may still be starting or just closing.
    Raises AlreadyRunning if neither works."""
    end = time.monotonic() + wait
    while True:
        try:
            return acquire("window")
        except AlreadyRunning:
            if show_running(wait=0):
                time.sleep(1)  # it may have been closing: then the lock is free by now
                try:
                    return acquire("window")
                except AlreadyRunning:
                    return None
            if _holder().get("kind") == "command" or time.monotonic() > end:
                raise
        time.sleep(0.2)
