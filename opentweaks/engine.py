"""Catalog loading, the undo store, and apply / revert / status."""
from __future__ import annotations

import copy
import ctypes
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import actions as act
from . import reg, secure

RISKS = ("low", "medium", "high")
PRESETS = {
    "safe": {"low"},
    "balanced": {"low", "medium"},
    "everything": {"low", "medium", "high"},
}


def _resource_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)  # PyInstaller one-file
    return Path(base) / "opentweaks" if base else Path(__file__).parent


def _home_override() -> str:
    """OPENTWEAKS_HOME (for tests and development). Ignored when running as admin for
    real: any program running as the user can set it, and it would skip the folder lock."""
    home = os.environ.get("OPENTWEAKS_HOME", "")
    return home if reg.sandboxed() or not is_admin() else ""


def data_dir() -> Path:
    if (home := _home_override()):
        d = Path(home)
    elif is_admin():
        # The elevated app trusts what is in this folder, so only admins may write to it.
        base = secure.known_folder("ProgramData") / "OpenTweaks"
        secure.lock_data_dir(base)
        d = base / "sandbox" if reg.sandboxed() else base
    elif reg.sandboxed():
        d = secure.known_folder("LocalAppData") / "OpenTweaks" / "sandbox"
    else:
        d = secure.known_folder("ProgramData") / "OpenTweaks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def data_dir_is_trusted() -> bool:
    """False when running as admin with a data folder non-admins can write to."""
    return not (is_admin() and _home_override())


def is_laptop() -> bool:
    """Has a battery and is a portable PC (a desktop on a USB UPS reports a battery too)."""
    try:
        import psutil
        role = ctypes.windll.powrprof.PowerDeterminePlatformRoleEx(2)
        return psutil.sensors_battery() is not None and role in (2, 8)  # Mobile, Slate
    except Exception:  # noqa: BLE001 - can't tell: treat as desktop
        return False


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
    laptop_off_reason: str = ""   # left out of presets on laptops
    verify: str = ""              # extra runtime check, see Engine.pending()

    @property
    def needs_admin(self) -> bool:
        return any(a.needs_admin for a in self.actions if not a.retired)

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
                laptop_off_reason=t.get("laptop_off_reason", ""),
                verify=t.get("verify", ""),
            ))
    return tweaks


# ------------------------------------------------------------------ state

class StateError(Exception):
    pass


class State:
    """Originals captured the first time each action ran. Kept until reverted,
    so applying twice never overwrites the real original."""

    VERSION = 1

    @classmethod
    def parse(cls, text: str) -> dict:
        """The content of an undo file. ValueError if it is damaged, StateError if it is
        fine but from a newer version."""
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("not an OpenTweaks undo file")
        try:  # first: a newer version may have changed everything else
            version = int(data.get("version", 1))
        except (TypeError, OverflowError) as e:
            raise ValueError("bad version") from e
        if version > cls.VERSION:
            raise StateError(f"was written by a newer OpenTweaks (format {version}). This version won't "
                             "change it: use the newer version to apply or undo tweaks.")
        if not isinstance(data.get("tweaks"), dict):
            raise ValueError("not an OpenTweaks undo file")
        for entry in data["tweaks"].values():
            if (not isinstance(entry, dict) or not isinstance(entry.get("backups"), dict)
                    or not all(k.isdecimal() and isinstance(v, dict)
                               for k, v in entry["backups"].items())):
                raise StateError("has entries this version doesn't understand, so it won't change it.")
        return data

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "state.json")
        self.data = {"version": self.VERSION, "tweaks": {}}
        self.notice = ""       # shown once by the GUI / CLI
        self.read_only = False
        if not self.path.exists():
            return
        try:
            self.data = self.parse(self.path.read_text(encoding="utf-8"))
        except StateError as e:
            self.read_only = True
            self.notice = f"The undo file {self.path} {e}"
        except OSError as e:
            self.read_only = True
            self.notice = (f"The undo file {self.path} can't be opened ({e.strerror or e}), so "
                           "OpenTweaks can't apply or undo anything right now. Close other programs "
                           "using it and start OpenTweaks again.")
            return
        except ValueError as e:
            keep = self.path.with_name(f"state.corrupt-{time.strftime('%Y%m%d-%H%M%S')}.json")
            try:
                os.replace(self.path, keep)
            except OSError as move_err:
                self.read_only = True  # never write over it
                self.notice = (f"The undo file {self.path} is damaged ({e}) and can't be moved aside "
                               f"({move_err.strerror or move_err}). OpenTweaks won't change anything "
                               "until it is moved or deleted; running as administrator may fix this.")
                return
            self.notice = (f"The undo file was damaged ({e}), so OpenTweaks started a new one. The old "
                           f"one was kept as {keep}. Tweaks applied before now can't be undone from "
                           "here; use a restore point, or set them back by hand.")
            return

    def check_writable(self) -> None:
        """Raises StateError if a backup could not be saved; call before changing anything.
        Saves for real: a trial file can work while state.json itself can't be replaced."""
        try:
            self.save()
        except OSError as e:
            raise StateError(f"can't save the undo backup in {self.path.parent} ({e.strerror or e}); "
                             "run OpenTweaks as administrator") from e

    def get(self, tweak_id: str) -> dict | None:
        return self.data["tweaks"].get(tweak_id)

    def put(self, tweak_id: str, entry: dict) -> None:
        self.data["tweaks"][tweak_id] = entry
        self.save()

    def drop(self, tweak_id: str) -> None:
        self.data["tweaks"].pop(tweak_id, None)
        self.save()

    def forget(self, tweak_id: str) -> None:
        """Drops it from memory only."""
        self.data["tweaks"].pop(tweak_id, None)

    def ids(self) -> list[str]:
        return list(self.data["tweaks"])

    def save(self) -> None:
        if self.read_only:
            raise StateError(self.notice)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        for left in range(5, -1, -1):
            try:
                os.replace(tmp, self.path)
                return
            except PermissionError:
                if not left:
                    raise
                time.sleep(0.05)  # often an antivirus or indexer reading it for a moment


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

    def notices(self) -> list[str]:
        """Things the user should know at startup (damaged undo file, files set aside)."""
        out = [self.state.notice] if self.state.notice else []
        if secure.not_used:
            out.append("OpenTweaks found things in its data folder that it can't trust when running as "
                       "administrator, so it moved them out of the way and isn't using them:\n"
                       + "\n".join(secure.not_used))
        return out

    def import_undo(self, path: Path) -> list[str]:
        """Adds the undo backups in another undo file (or a folder with one). Its originals
        win over ours: ours may have been taken while the tweak was already on. For the
        user's own older data, so ask them first. Undo still only writes the keys the
        catalog names. Returns the ids of the tweaks that gained something."""
        path = path / "state.json" if path.is_dir() else path
        try:
            data = State.parse(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ValueError(f"{path} is damaged ({e})") from e
        except StateError as e:
            raise ValueError(f"{path} {e}") from e
        if self.state.read_only:
            raise ValueError(self.state.notice)
        before, new = self.state.data["tweaks"], {}
        for i, theirs in data["tweaks"].items():
            if i not in self.by_id:
                continue
            ours = before.get(i)
            merged = dict(theirs["backups"])
            for k, b in (ours["backups"] if ours else {}).items():
                merged[k] = self._merge_older(b, merged[k]) if k in merged else b
            if ours is None or merged != ours["backups"]:
                new[i] = {**theirs, "backups": merged}
        # Older than anything applied since, so Undo all must reach them last.
        self.state.data["tweaks"] = {**new, **{i: e for i, e in before.items() if i not in new}}
        try:
            self.state.save()
        except OSError:
            self.state.data["tweaks"] = before
            raise
        return list(new)

    @staticmethod
    def _merge_older(ours: dict, older: dict) -> dict:
        out = {**ours, **older}
        if "created" in ours or "created" in older:  # a power plan: keep our copy, so undo deletes it
            out["created"] = ours.get("created") or older.get("created")
        return out

    def _leftover(self, t: Tweak) -> list[int]:
        """Retired actions an older version applied and that are still in place."""
        entry = self.state.get(t.id) or {"backups": {}}
        return [i for i, a in enumerate(t.actions) if a.retired and str(i) in entry["backups"]]

    def _need_admin(self, t: Tweak) -> str | None:
        needs = t.needs_admin or any(t.actions[i].needs_admin for i in self._leftover(t))
        if needs and not reg.sandboxed() and not is_admin():
            return "needs administrator rights (run OpenTweaks as admin)"
        return None

    def status(self, t: Tweak) -> str:
        """on | off | partial | n/a"""
        if not t.supported():
            return "n/a"
        entry = self.state.get(t.id) or {"backups": {}}
        usable = [(i, a) for i, a in enumerate(t.actions) if not a.retired and a.applicable()]
        if not usable:
            return "n/a"
        hits = [a.check(entry["backups"].get(str(i))) for i, a in usable]
        if self._leftover(t):
            hits.append(False)  # applying again puts back what a retired action changed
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
        try:
            self.state.check_writable()
        except StateError as e:
            return Result(t.id, False, str(e))
        existed = self.state.get(t.id) is not None
        entry = self.state.get(t.id) or {"backups": {}, "applied_at": None}
        saved = copy.deepcopy(entry["backups"])  # what the undo file on disk holds
        wrote = False  # did this run change anything on the PC?
        try:
            for i, a in enumerate(t.actions):
                key = str(i)
                if a.retired:
                    if key in entry["backups"]:
                        # An older version did this; the tweak no longer should.
                        a.revert(entry["backups"][key])
                        wrote = True
                        del entry["backups"][key]
                        self.state.put(t.id, entry)
                    continue
                if not a.applicable():
                    continue
                entry["backups"][key] = a.apply(entry["backups"].get(key))
                wrote = wrote or a.wrote
                # Save after every action so a crash mid-tweak can still be undone.
                entry["applied_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self.state.put(t.id, entry)
                saved = copy.deepcopy(entry["backups"])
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
                # Don't leave a change in place that nothing on disk can undo: put back all
                # of it, or for a tweak we already held, the part captured since the last save.
                try:
                    for k in sorted(entry["backups"], key=int, reverse=True):
                        new = self._unsaved(entry["backups"][k], saved.get(k) if existed else None)
                        if new:
                            t.actions[int(k)].revert(new)
                    if existed:
                        entry["backups"] = saved
                        return Result(t.id, False, f"the undo backup could not be saved ({save_err}), so "
                                                   "this stopped part-way. Undo still works for what is on")
                    self.state.forget(t.id)
                    return Result(t.id, False, f"the undo backup could not be saved ({save_err}), "
                                               "so the change was put back")
                except Exception:  # noqa: BLE001 - keep it in memory; Undo may still work
                    pass
                return Result(t.id, False, f"failed: {e} (the undo backup could not be "
                                           f"saved either: {save_err})")
            return Result(t.id, False, f"failed: {str(e).rstrip('.')}. "
                                     "Undo puts back anything OpenTweaks changed.")
        s = self.status(t)
        if s != "on":
            return Result(t.id, False, f"applied but reads back as '{s}'")
        msg = {"reboot": "restart Windows to finish", "logoff": "sign out and back in to finish"}
        return Result(t.id, True, msg.get(t.restart, ""))

    @staticmethod
    def _unsaved(backup, saved):
        """The part of an action's backup that isn't in the saved one."""
        if not saved:
            return backup
        if isinstance(backup, dict) and all(isinstance(v, dict) for v in backup.values()):
            return {k: v for k, v in backup.items() if k not in saved}  # one entry per key
        return None  # a power plan: the saved backup already has the original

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
        if self.state.read_only:
            return Result(tweak_id, False, self.state.notice)
        entry = self.state.get(tweak_id)
        if entry is None:
            return Result(tweak_id, True, "nothing to undo")
        if t is None:
            return Result(tweak_id, False, "tweak no longer in catalog; backup kept")
        # Admin is needed if any action holding a backup needs it, including
        # actions a later catalog retired (they are still undone).
        held = [t.actions[int(i)] for i in entry["backups"] if int(i) < len(t.actions)]
        if any(a.needs_admin for a in held) and not reg.sandboxed() and not is_admin():
            return Result(t.id, False, "needs administrator rights (run OpenTweaks as admin)")
        try:
            self.state.check_writable()
        except StateError as e:
            return Result(t.id, False, str(e))
        try:
            for i in sorted(entry["backups"], key=int, reverse=True):
                t.actions[int(i)].revert(entry["backups"][i])
        except Exception as e:  # noqa: BLE001
            return Result(t.id, False, f"undo failed, backup kept: {e}")
        try:
            self.state.drop(t.id)
        except (OSError, StateError) as e:
            self.state.data["tweaks"][t.id] = entry  # still on disk, so keep listing it
            return Result(t.id, False, f"undone, but the undo file couldn't be updated ({e}); "
                                       "undo it again later to clear it from the list")
        return Result(t.id, True, "")

    def revert_all(self) -> list[Result]:
        # Newest first: two tweaks touching the same setting (e.g. two power
        # plans) unwind back to the true original.
        return [self.revert(i) for i in reversed(self.state.ids())]

    def preset(self, name: str, laptop: bool | None = None) -> list[Tweak]:
        laptop = is_laptop() if laptop is None else laptop
        return [t for t in self._preset_all(name) if not (laptop and t.laptop_off_reason)]

    def laptop_skipped(self, name: str, laptop: bool | None = None) -> list[Tweak]:
        """Tweaks a preset leaves out because this PC is a laptop."""
        laptop = is_laptop() if laptop is None else laptop
        return [t for t in self._preset_all(name) if laptop and t.laptop_off_reason]

    def _preset_all(self, name: str) -> list[Tweak]:
        risks = PRESETS[name]
        return [t for t in self.catalog
                if t.risk in risks and t.supported() and not t.default_off_reason]

    def pending(self, t: Tweak, wait: bool = True) -> str:
        """A warning for a tweak that is set but not in full effect; '' if none.
        wait=False skips the VBS check until device_guard() has run (it takes a second or two)."""
        if self._leftover(t):
            return ("An older OpenTweaks also changed: "
                    + "; ".join(t.actions[i].describe() for i in self._leftover(t))
                    + ". That did more than this tweak says, so applying again puts it back.")
        if not t.verify or reg.sandboxed() or self.status(t) != "on":
            return ""
        dg = device_guard() if wait else _DEVICE_GUARD
        if dg is None:
            return ""
        running = (dg["vbs_status"] != 0 if t.verify == "vbs_off"
                   else 2 in dg["services_running"] if t.verify == "hvci_off" else False)
        if not running:
            return ""
        what = "Virtualization-based security" if t.verify == "vbs_off" else "Memory Integrity"
        forced = dg["forced"].get(t.verify)
        if forced:
            return (f"Set, but {what} is still running because {forced}. "
                    "This setting can't turn it off, so undo it.")
        return (f"Set, but {what} is still running. Restart Windows if you haven't since. If it is "
                "still running after that, something else on this PC keeps it on, and this "
                "setting has no effect here.")


_DEVICE_GUARD: dict | None = None
_DEVICE_GUARD_READ = False


def device_guard() -> dict | None:
    """Whether VBS / Memory Integrity are actually running (Win32_DeviceGuard),
    plus whether a policy or UEFI lock enforces them. Read once per process,
    since it only changes at a restart. None if it can't be read."""
    global _DEVICE_GUARD, _DEVICE_GUARD_READ
    if _DEVICE_GUARD_READ:
        return _DEVICE_GUARD
    _DEVICE_GUARD_READ = True
    cmd = (r"$ErrorActionPreference='Stop'; $d = Get-CimInstance -Namespace root\Microsoft\Windows\DeviceGuard "
           "-ClassName Win32_DeviceGuard -ErrorAction Stop; "
           "[pscustomobject]@{vbs=[int]$d.VirtualizationBasedSecurityStatus; "
           "run=@($d.SecurityServicesRunning | ForEach-Object {[int]$_})} | ConvertTo-Json -Compress")
    try:
        d = json.loads(secure.run_powershell(cmd, timeout=20).stdout)
        run = d["run"] if isinstance(d["run"], list) else [d["run"]]
        info = {"vbs_status": int(d["vbs"]), "services_running": [int(x) for x in run if x is not None]}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None

    def val(path, name):
        try:
            return (reg.read_value("HKLM", path, name) or {}).get("data")
        except OSError:
            return None

    ctl = r"SYSTEM\CurrentControlSet\Control\DeviceGuard"
    hvci = ctl + r"\Scenarios\HypervisorEnforcedCodeIntegrity"
    pol = r"SOFTWARE\Policies\Microsoft\Windows\DeviceGuard"
    info["forced"] = {
        "vbs_off": ("a group policy turns it on" if val(pol, "EnableVirtualizationBasedSecurity") == 1
                    else "it is locked on in UEFI" if val(ctl, "Locked") == 1 else ""),
        "hvci_off": ("a group policy turns it on" if val(pol, "HypervisorEnforcedCodeIntegrity") in (1, 2)
                     else "it is locked on in UEFI" if val(hvci, "Locked") == 1 else ""),
    }
    _DEVICE_GUARD = info
    return info


def create_restore_point(description: str = "OpenTweaks") -> tuple[bool, str]:
    if reg.sandboxed():
        return True, "sandbox: skipped"
    cmd = ("Checkpoint-Computer -Description '%s' -RestorePointType MODIFY_SETTINGS "
           "-ErrorAction Stop" % description.replace("'", ""))
    out = secure.run_powershell(cmd)
    if out.returncode == 0 and "WARNING" not in out.stderr + out.stdout:
        return True, "restore point created"
    text = (out.stderr or out.stdout).strip()
    if "1440" in text or "frequency" in text.lower():
        return False, "Windows only allows one restore point per 24 hours; one already exists"
    if "disabled" in text.lower() or "0x80042306" in text:
        return False, "System Restore is turned off for drive C:"
    return False, text.splitlines()[0] if text else "failed"
