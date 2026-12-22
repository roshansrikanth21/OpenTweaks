"""Game Booster: when a known game starts, pause (or politely close) the apps
you picked, and resume them when the game exits.

"suspend" is the default because it loses nothing: the apps are frozen, not
closed, and continue where they were. It frees CPU time, not RAM.
"close" asks each app to close the normal way (like clicking X); nothing is
force-killed, so apps can save first. It frees RAM too.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time

import psutil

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
    p = config_path()
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except ValueError:
            pass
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


class Booster:
    def __init__(self, cfg: dict | None = None, log=print):
        self.cfg = cfg or load_config()
        self.log = log
        self.suspended: list[psutil.Process] = []
        self.active_game: psutil.Process | None = None
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None

    # -- actions
    def boost(self, game: psutil.Process | None = None) -> int:
        targets = {t.lower() for t in self.cfg["targets"]}
        count = 0
        for p in _procs_named(targets):
            try:
                if self.cfg["mode"] == "close":
                    # No /F: the app gets a normal close request and can save.
                    subprocess.run([system_exe("taskkill.exe"), "/PID", str(p.pid)],
                                   capture_output=True, creationflags=0x08000000)
                else:
                    p.suspend()
                    self.suspended.append(p)
                count += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if game is not None and self.cfg.get("raise_game_priority"):
            try:
                game.nice(psutil.HIGH_PRIORITY_CLASS)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        verb = "closed" if self.cfg["mode"] == "close" else "paused"
        self.log(f"booster: {verb} {count} process(es)")
        return count

    def restore(self) -> int:
        n = 0
        for p in self.suspended:
            try:
                p.resume()
                n += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        self.suspended.clear()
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
                        self.log(f"booster: {g.name()} started")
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
        if self.thread:
            self.thread.join(timeout=5)
        self.restore()
        self.log("booster: stopped")
