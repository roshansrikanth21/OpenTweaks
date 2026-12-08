"""Catalog loading, the undo store, and apply / revert / status."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import actions as act
from . import reg

RISKS = ("low", "medium", "high")
PRESETS = {
    "safe": {"low"},
    "balanced": {"low", "medium"},
    "everything": {"low", "medium", "high"},
}


def _resource_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)  # PyInstaller one-file
    return Path(base) / "opentweaks" if base else Path(__file__).parent


def data_dir() -> Path:
    if os.environ.get("OPENTWEAKS_HOME"):
        d = Path(os.environ["OPENTWEAKS_HOME"])
    else:
        d = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "OpenTweaks"
        if reg.sandboxed():
            d = d / "sandbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


def windows_build() -> int:
    return sys.getwindowsversion().build


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


# ------------------------------------------------------------------ catalog

@dataclass
class Tweak:
    id: str
    name: str
    category: str
    description: str
    risk: str
    impact: str
    evidence: str
    actions: list = field(default_factory=list)
    restart: str = "none"  # none | logoff | reboot
    notes: str = ""
    min_build: int = 0
    max_build: int = 0
    default_off_reason: str = ""

    @property
    def needs_admin(self) -> bool:
        return any(a.needs_admin for a in self.actions)

    def supported(self, build: int | None = None) -> bool:
        build = build or windows_build()
        if self.min_build and build < self.min_build:
            return False
        if self.max_build and build > self.max_build:
            return False
        return True


def load_catalog(path: Path | None = None) -> list[Tweak]:
    folder = path or (_resource_dir() / "catalog")
    tweaks, seen = [], set()
    for f in sorted(folder.glob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        for t in doc["tweaks"]:
            if t["id"] in seen:
                raise ValueError(f"duplicate tweak id {t['id']} in {f.name}")
            seen.add(t["id"])
            if t["risk"] not in RISKS:
                raise ValueError(f"{t['id']}: bad risk {t['risk']}")
            built = []
            for spec in t["actions"]:
                built.extend(act.from_json(spec))
            tweaks.append(Tweak(
                id=t["id"], name=t["name"], category=doc.get("category", f.stem),
                description=t["description"], risk=t["risk"], impact=t["impact"],
                evidence=t["evidence"], actions=built,
                restart=t.get("restart", "none"), notes=t.get("notes", ""),
                min_build=t.get("min_build", 0), max_build=t.get("max_build", 0),
                default_off_reason=t.get("default_off_reason", ""),
            ))
    return tweaks


# ------------------------------------------------------------------ state

class State:
    """Originals captured the first time each action ran. Kept until reverted,
    so applying twice never overwrites the real original."""

    VERSION = 1

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "state.json")
        self.data = {"version": self.VERSION, "tweaks": {}}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def get(self, tweak_id: str) -> dict | None:
        return self.data["tweaks"].get(tweak_id)

    def put(self, tweak_id: str, entry: dict) -> None:
        self.data["tweaks"][tweak_id] = entry
        self.save()

    def drop(self, tweak_id: str) -> None:
        self.data["tweaks"].pop(tweak_id, None)
        self.save()

    def ids(self) -> list[str]:
        return list(self.data["tweaks"])

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


# ------------------------------------------------------------------ engine

@dataclass
class Result:
    tweak_id: str
    ok: bool
    message: str = ""


class _Interrupted(Exception):
    def __init__(self, original: BaseException):
        super().__init__(str(original))
        self.original = original


class Engine:
    def __init__(self, catalog: list[Tweak] | None = None, state: State | None = None):
        self.catalog = catalog if catalog is not None else load_catalog()
        self.by_id = {t.id: t for t in self.catalog}
        self.state = state or State()

    def _need_admin(self, t: Tweak) -> str | None:
        if t.needs_admin and not reg.sandboxed() and not is_admin():
            return "needs administrator rights (run OpenTweaks as admin)"
        return None

    def status(self, t: Tweak) -> str:
        """on | off | partial | n/a"""
        if not t.supported():
            return "n/a"
        entry = self.state.get(t.id) or {"backups": {}}
        usable = [(i, a) for i, a in enumerate(t.actions) if a.applicable()]
        if not usable:
            return "n/a"
        hits = [a.check(entry["backups"].get(str(i))) for i, a in usable]
        if all(hits):
            return "on"
        return "partial" if any(hits) else "off"

    def apply(self, tweak_id: str) -> Result:
        try:
            return self._apply(tweak_id)
        except _Interrupted as i:
            raise i.original from None  # backup already saved; let Ctrl+C through

    def _apply(self, tweak_id: str) -> Result:
        t = self.by_id[tweak_id]
        if not t.supported():
            return Result(t.id, False, "not supported on this Windows version")
        if (err := self._need_admin(t)):
            return Result(t.id, False, err)
        existed = self.state.get(t.id) is not None
        entry = self.state.get(t.id) or {"backups": {}, "applied_at": None}
        wrote = False  # did this run change anything on the PC?
        try:
            for i, a in enumerate(t.actions):
                if not a.applicable():
                    continue
                key = str(i)
                entry["backups"][key] = a.apply(entry["backups"].get(key))
                wrote = wrote or a.wrote
                # Save after every action so a crash mid-tweak can still be undone.
                entry["applied_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self.state.put(t.id, entry)
        except BaseException as e:  # noqa: BLE001 - report, keep what we captured
            if not isinstance(e, Exception):
                # Ctrl+C or exit: save what we captured, then let it through.
                self._save_partial(t, entry, key if "key" in locals() else None, e)
                raise _Interrupted(e) from None
            partial = getattr(e, "partial_backup", None)
            wrote = wrote or bool(getattr(e, "wrote", False))
            if partial:
                # Part of this action went through before it failed: keep those
                # originals so Undo can put them back.
                entry["backups"][key] = partial
                entry["applied_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            if not (wrote or existed):
                # This run changed nothing: forget what the per-action saves recorded,
                # so the tweak doesn't show up as changed by OpenTweaks.
                if self.state.get(t.id) is not None:
                    try:
                        self.state.drop(t.id)
                    except Exception:  # noqa: BLE001 - nothing to undo either way
                        pass
                return Result(t.id, False, f"failed: {e}")
            try:
                self.state.put(t.id, entry)
            except Exception as save_err:  # noqa: BLE001
                return Result(t.id, False, f"failed: {e} (the undo backup could not be "
                                           f"saved either: {save_err})")
            return Result(t.id, False, f"failed: {str(e).rstrip('.')}. "
                                     "Undo puts back anything OpenTweaks changed.")
        s = self.status(t)
        if s != "on":
            return Result(t.id, False, f"applied but reads back as '{s}'")
        msg = {"reboot": "restart Windows to finish", "logoff": "sign out and back in to finish"}
        return Result(t.id, True, msg.get(t.restart, ""))

    def _save_partial(self, t, entry, key, e) -> None:
        partial = getattr(e, "partial_backup", None)
        if partial and key is not None:
            entry["backups"][key] = partial
        if entry["backups"]:
            try:
                self.state.put(t.id, entry)
            except Exception:  # noqa: BLE001 - interrupted anyway
                pass

    def revert(self, tweak_id: str) -> Result:
        t = self.by_id.get(tweak_id)
        entry = self.state.get(tweak_id)
        if entry is None:
            return Result(tweak_id, True, "nothing to undo")
        if t is None:
            return Result(tweak_id, False, "tweak no longer in catalog; backup kept")
        if (err := self._need_admin(t)):
            return Result(t.id, False, err)
        try:
            for i in sorted(entry["backups"], key=int, reverse=True):
                t.actions[int(i)].revert(entry["backups"][i])
        except Exception as e:  # noqa: BLE001
            return Result(t.id, False, f"undo failed, backup kept: {e}")
        self.state.drop(t.id)
        return Result(t.id, True, "")

    def revert_all(self) -> list[Result]:
        # Newest first: two tweaks touching the same setting (e.g. two power
        # plans) unwind back to the true original.
        return [self.revert(i) for i in reversed(self.state.ids())]

    def preset(self, name: str) -> list[Tweak]:
        risks = PRESETS[name]
        return [t for t in self.catalog
                if t.risk in risks and t.supported() and not t.default_off_reason]


def create_restore_point(description: str = "OpenTweaks") -> tuple[bool, str]:
    if reg.sandboxed():
        return True, "sandbox: skipped"
    cmd = ("Checkpoint-Computer -Description '%s' -RestorePointType MODIFY_SETTINGS "
           "-ErrorAction Stop" % description.replace("'", ""))
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                         capture_output=True, text=True, creationflags=0x08000000)
    if out.returncode == 0 and "WARNING" not in out.stderr + out.stdout:
        return True, "restore point created"
    text = (out.stderr or out.stdout).strip()
    if "1440" in text or "frequency" in text.lower():
        return False, "Windows only allows one restore point per 24 hours; one already exists"
    if "disabled" in text.lower() or "0x80042306" in text:
        return False, "System Restore is turned off for drive C:"
    return False, text.splitlines()[0] if text else "failed"
