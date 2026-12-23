"""Game Booster: when a known game starts, pause (or politely close) the apps
you picked, and resume them when the game exits.

"suspend" is the default because it loses nothing: the apps are frozen, not
closed, and continue where they were. It frees CPU time, not RAM. If OpenTweaks is
killed meanwhile, Windows 11 resumes them by itself (see _freeze); on Windows 10 the
next start of OpenTweaks does (see resume_leftovers).
"close" asks each app to close the normal way (like clicking X); nothing is
force-killed, so apps can save first. It frees RAM too.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
from ctypes import wintypes as w

import psutil

from . import reg
from .engine import data_dir
from .secure import system_exe

DEFAULT_GAMES = [
    "FortniteClient-Win64-Shipping.exe", "VALORANT-Win64-Shipping.exe", "cs2.exe",
    "r5apex.exe", "r5apex_dx12.exe", "cod.exe", "RobloxPlayerBeta.exe",
    "Marvel-Win64-Shipping.exe", "Overwatch.exe", "RocketLeague.exe",
    "RainbowSix.exe", "GTA5.exe", "GTA5_Enhanced.exe", "League of Legends.exe",
    "TslGame.exe", "RustClient.exe", "deadlock.exe", "Discovery.exe",
    "PioneerGame.exe",
    # Minecraft Java runs as javaw.exe, which other Java apps share; add it yourself.
]

DEFAULT_TARGETS = [
    "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "opera_gx.exe",
    "brave.exe", "OneDrive.exe", "ms-teams.exe", "Teams.exe",
    "PhoneExperienceHost.exe", "Widgets.exe", "WidgetService.exe",
]

# Never touched, whatever the config says.
PROTECTED = {n.lower() for n in [
    "System", "Registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
    "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "explorer.exe",
    "audiodg.exe", "fontdrvhost.exe", "sihost.exe", "ctfmon.exe",
    "steam.exe", "steamwebhelper.exe", "EpicGamesLauncher.exe", "EpicWebHelper.exe",
    "RiotClientServices.exe", "RiotClientUx.exe", "vgc.exe", "vgtray.exe",
    "Battle.net.exe", "EADesktop.exe", "upc.exe", "UbisoftConnect.exe",
    "RockstarService.exe", "Launcher.exe", "EasyAntiCheat.exe",
    "EasyAntiCheat_EOS.exe", "BEService.exe", "FACEITClient.exe", "faceit.exe",
    "nvcontainer.exe", "NVIDIA Overlay.exe", "RadeonSoftware.exe",
    "python.exe", "pythonw.exe", "OpenTweaks.exe",
]}


def config_path():
    return data_dir() / "booster.json"


def load_config() -> dict:
    cfg = {"mode": "suspend", "games": DEFAULT_GAMES, "targets": DEFAULT_TARGETS,
           "raise_game_priority": True}
    try:
        saved = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if isinstance(saved, dict):
        for k in ("games", "targets"):
            if isinstance(saved.get(k), list) and all(isinstance(x, str) for x in saved[k]):
                cfg[k] = saved[k]
        if saved.get("mode") in ("suspend", "close"):
            cfg["mode"] = saved["mode"]
        if isinstance(saved.get("raise_game_priority"), bool):
            cfg["raise_game_priority"] = saved["raise_game_priority"]
    return cfg


def save_config(cfg: dict) -> None:
    config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def _procs_named(names: set[str]) -> list[psutil.Process]:
    out = []
    me = os.getpid()
    for p in psutil.process_iter(["name", "pid"]):
        n = (p.info["name"] or "").lower()
        if n in names and n not in PROTECTED and p.info["pid"] != me:
            out.append(p)
    return out


# ------------------------------------------------------------------ pausing

_nt = ctypes.WinDLL("ntdll")
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
_k32.OpenProcess.restype = w.HANDLE
_k32.CloseHandle.argtypes = [w.HANDLE]


def _freeze(p: psutil.Process):
    """Pauses p for as long as the returned handle is open. Windows closes our handles
    when we exit, even if we crash or are killed, so p can't stay paused by accident.
    None on Windows 10, which can't do this."""
    try:
        create, change = _nt.NtCreateProcessStateChange, _nt.NtChangeProcessState
    except AttributeError:
        return None
    create.argtypes = [ctypes.POINTER(w.HANDLE), w.DWORD, ctypes.c_void_p, w.HANDLE, ctypes.c_uint64]
    change.argtypes = [w.HANDLE, w.HANDLE, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint64]
    proc = _k32.OpenProcess(0x0800 | 0x0200, False, p.pid)  # SUSPEND_RESUME | SET_INFORMATION
    if not proc:
        if ctypes.get_last_error() == 87:  # no such pid
            raise psutil.NoSuchProcess(p.pid)
        raise psutil.AccessDenied(p.pid)
    try:
        if not p.is_running():  # the pid belongs to a different process now
            raise psutil.NoSuchProcess(p.pid)
        h = w.HANDLE()
        if create(ctypes.byref(h), 0xF0001, None, proc, 0) != 0:  # PROCESS_STATE_ALL_ACCESS
            return None
        if change(h, proc, 0, None, 0, 0) != 0:  # ProcessStateChangeSuspend
            _k32.CloseHandle(h)
            return None
        return h
    finally:
        _k32.CloseHandle(proc)


def _journal_path():
    return data_dir() / "booster-suspended.json"


def _write_journal(entries: list[dict]) -> None:
    path = _journal_path()
    if entries:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries), encoding="utf-8")
        os.replace(tmp, path)
    else:
        path.unlink(missing_ok=True)


def resume_leftovers(log=print) -> int:
    """Resumes apps an earlier run paused and never resumed. Only call this while
    holding the instance lock, or it would wake apps a running booster has paused."""
    try:
        entries = json.loads(_journal_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        entries = None
    n, keep = 0, []
    for e in entries if isinstance(entries, list) else []:
        try:
            p = psutil.Process(e["pid"])
            if p.name() == e["name"] and abs(p.create_time() - e["created"]) < 1:
                p.resume()
                n += 1
        except psutil.AccessDenied:
            keep.append(e)  # paused by an admin run; the next one can resume it
        except (psutil.Error, KeyError, TypeError, ValueError, OverflowError):
            continue
    try:
        _write_journal(keep)
    except OSError:
        pass
    if n:
        log(f"booster: resumed {n} process(es) an earlier run left paused")
    return n


# ------------------------------------------------------------------ booster

class Booster:
    def __init__(self, cfg: dict | None = None, log=print):
        self.cfg = cfg or load_config()
        self.log = log
        self.suspended: list[tuple[psutil.Process, object]] = []  # with its _freeze handle, or None
        self.active_game: psutil.Process | None = None
        self._stop = threading.Event()
        self._lock = threading.RLock()  # stop() may run while boost() is still pausing apps
        self.thread: threading.Thread | None = None

    # -- actions
    def _save_journal(self, extra: psutil.Process | None = None) -> None:
        old_way = [p for p, h in self.suspended if h is None] + ([extra] if extra else [])
        entries = []
        for p in old_way:
            try:
                entries.append({"pid": p.pid, "name": p.name(), "created": p.create_time()})
            except psutil.Error:
                continue
        _write_journal(entries)

    def _pause(self, p: psutil.Process) -> bool:
        with self._lock:
            if self._stop.is_set():
                return False
            handle = _freeze(p)
            if handle is None:
                self._save_journal(p)  # first, so a crash right after pausing is covered
                p.suspend()
            self.suspended.append((p, handle))
            return True

    def boost(self, game: psutil.Process | None = None) -> int:
        targets = {t.lower() for t in self.cfg["targets"]}
        closing = self.cfg["mode"] == "close"
        found = _procs_named(targets)
        if reg.sandboxed():
            names = sorted({p.info["name"] for p in found})
            self.log(f"booster: sandbox, nothing touched. Would {'close' if closing else 'pause'} "
                     f"{len(found)} process(es): {', '.join(names) or 'none are running'}")
            return len(found)
        count = 0
        for p in found:
            if self._stop.is_set():
                break
            try:
                if closing:
                    # No /F: the app gets a normal close request and can save.
                    subprocess.run([system_exe("taskkill.exe"), "/PID", str(p.pid)],
                                   capture_output=True, creationflags=0x08000000)
                elif not self._pause(p):
                    break
                count += 1
            except psutil.Error:
                continue
            except OSError as e:
                self.log(f"booster: not pausing apps, because the list needed to resume them after a crash "
                         f"can't be saved ({e.strerror or e}). Run OpenTweaks as administrator.")
                break
        if game is not None and self.cfg.get("raise_game_priority"):
            try:
                game.nice(psutil.HIGH_PRIORITY_CLASS)
            except psutil.Error:
                pass
        self.log(f"booster: {'closed' if closing else 'paused'} {count} process(es)")
        return count

    def restore(self) -> int:
        n, failed = 0, []
        with self._lock:
            old_way = any(h is None for _, h in self.suspended)
            while self.suspended:
                p, handle = self.suspended.pop()
                if handle is not None:
                    _k32.CloseHandle(handle)
                    n += 1
                    continue
                try:
                    p.resume()
                    n += 1
                except psutil.NoSuchProcess:
                    continue
                except psutil.AccessDenied:
                    failed.append((p, None))
            if old_way:
                self.suspended = failed
                try:
                    self._save_journal()
                except OSError:
                    pass
                self.suspended = []
        if n:
            self.log(f"booster: resumed {n} process(es)")
        return n

    # -- watcher
    def _find_game(self) -> psutil.Process | None:
        games = {g.lower() for g in self.cfg["games"]}
        hits = _procs_named(games)
        return hits[0] if hits else None

    def _loop(self, interval: float):
        try:
            while not self._stop.is_set():
                if self.active_game is None:
                    g = self._find_game()
                    if g is not None:
                        self.active_game = g
                        self.log(f"booster: {g.info['name']} started")
                        self.boost(g)
                elif not self.active_game.is_running():
                    self.log("booster: game closed")
                    self.active_game = None
                    self.restore()
                self._stop.wait(interval)
        finally:
            self.restore()

    def start(self, interval: float = 2.0) -> None:
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.thread = threading.Thread(target=self._loop, args=(interval,), daemon=True)
        self.thread.start()
        self.log("booster: watching for games")

    def stop(self) -> None:
        self._stop.set()
        self.restore()  # first, so apps wake up even if the thread is busy closing others
        if self.thread:
            self.thread.join(timeout=5)
        self.restore()
        self.log("booster: stopped")
