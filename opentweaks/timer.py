"""Windows timer resolution: read it, measure how precise Sleep(1) really is,
and hold a finer resolution while the program runs.

This is what paid tools call an "input delay reducer". It shortens how long
a thread that sleeps for 1 ms actually waits, which mostly helps frame
limiters and games that pace themselves with Sleep.
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

_ntdll = ctypes.WinDLL("ntdll")
_kernel32 = ctypes.WinDLL("kernel32")

_ntdll.NtQueryTimerResolution.argtypes = [ctypes.POINTER(wintypes.ULONG)] * 3
_ntdll.NtSetTimerResolution.argtypes = [wintypes.ULONG, wintypes.BOOLEAN,
                                        ctypes.POINTER(wintypes.ULONG)]


def query() -> dict:
    """Resolutions in milliseconds. 'coarsest' is the default 15.625 ms tick."""
    mn, mx, cur = wintypes.ULONG(), wintypes.ULONG(), wintypes.ULONG()
    _ntdll.NtQueryTimerResolution(ctypes.byref(mn), ctypes.byref(mx), ctypes.byref(cur))
    # NT returns 100 ns units; "minimum" resolution is the coarsest (largest) value.
    return {"coarsest_ms": mn.value / 10_000, "finest_ms": mx.value / 10_000,
            "current_ms": cur.value / 10_000}


def set_resolution(ms: float) -> float:
    """Requests a resolution for this process; returns what Windows granted."""
    actual = wintypes.ULONG()
    _ntdll.NtSetTimerResolution(int(ms * 10_000), True, ctypes.byref(actual))
    return actual.value / 10_000


def release(ms: float) -> None:
    actual = wintypes.ULONG()
    _ntdll.NtSetTimerResolution(int(ms * 10_000), False, ctypes.byref(actual))


def measure_sleep(samples: int = 200, target_ms: float = 1.0) -> dict:
    """How long Sleep(1) really takes. Ideal is ~1.0 ms; at the default
    resolution it is often ~1.5-2 ms or worse."""
    vals = []
    for _ in range(samples):
        t0 = time.perf_counter()
        _kernel32.Sleep(int(target_ms))
        vals.append((time.perf_counter() - t0) * 1000)
    vals.sort()
    return {
        "samples": samples,
        "mean_ms": sum(vals) / len(vals),
        "p50_ms": vals[len(vals) // 2],
        "p99_ms": vals[min(len(vals) - 1, int(len(vals) * 0.99))],
        "max_ms": vals[-1],
        "error_ms": sum(vals) / len(vals) - target_ms,
    }


class Hold:
    """Context manager / object that keeps a resolution until released."""

    def __init__(self, ms: float = 0.5):
        self.ms = ms
        self.granted = None

    def start(self) -> float:
        self.granted = set_resolution(self.ms)
        return self.granted

    def stop(self) -> None:
        if self.granted is not None:
            release(self.ms)
            self.granted = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
