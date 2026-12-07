"""The things a tweak does, each able to capture what was there, change it,
check it, and put the original back.

Interface every action follows:
    applicable() -> bool          the target exists on this PC
    check(backup) -> bool         the desired state is in effect right now
    apply(backup) -> dict         makes the change; returns the backup to keep
                                  (the original, captured only when backup is None)
    revert(backup)                puts the original back
    describe() -> str
    needs_admin: bool
"""
from __future__ import annotations

import re
import subprocess

from . import reg

_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def _run(args: list[str]) -> str:
    out = subprocess.run(args, capture_output=True, text=True,
                         creationflags=_NO_WINDOW, errors="replace")
    if out.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed: {out.stderr.strip() or out.stdout.strip()}")
    return out.stdout


class Action:
    needs_admin = False

    def applicable(self) -> bool:
        return True

    def check(self, backup) -> bool:
        raise NotImplementedError

    def apply(self, backup):
        raise NotImplementedError

    def revert(self, backup) -> None:
        raise NotImplementedError

    def describe(self) -> str:
        return type(self).__name__


# ---------------------------------------------------------------- registry

class RegistryValue(Action):
    """Sets one registry value. desired=None means the value should not exist.

    A '*' in path applies the change to every existing subkey at that level
    (used for per-network-adapter settings).
    only_if_key_exists skips keys that are not there instead of creating them
    (used for services and drivers that may not be installed).
    """

    def __init__(self, hive, path, name, desired, only_if_key_exists=False):
        self.hive = hive.upper()
        self.path = path
        self.name = name
        self.desired = desired  # {"type": "dword", "data": 1} or None
        self.only_if_key_exists = only_if_key_exists or "*" in path
        self.needs_admin = self.hive != "HKCU"

    def _targets(self) -> list[str]:
        paths = reg.expand(self.hive, self.path) if "*" in self.path else [self.path]
        if self.only_if_key_exists:
            paths = [p for p in paths if reg.key_exists(self.hive, p)]
        return paths

    def applicable(self) -> bool:
        return bool(self._targets())

    def _matches(self, current) -> bool:
        if self.desired is None:
            return current is None
        if current is None:
            return False
        want_t, want_d = self.desired["type"], self.desired["data"]
        if current["type"] != want_t:
            return False
        if want_t in ("dword", "qword"):
            return int(current["data"]) == int(want_d)
        if want_t == "binary":
            return str(current["data"]).lower() == str(want_d).lower()
        return current["data"] == want_d

    def check(self, backup=None) -> bool:
        targets = self._targets()
        return bool(targets) and all(
            self._matches(reg.read_value(self.hive, p, self.name)) for p in targets)

    def apply(self, backup):
        backup = dict(backup or {})
        for p in self._targets():
            if p not in backup:
                backup[p] = {
                    "value": reg.read_value(self.hive, p, self.name),
                    "missing_depth": reg.missing_depth(self.hive, p),
                }
            if self.desired is None:
                reg.delete_value(self.hive, p, self.name)
            else:
                reg.write_value(self.hive, p, self.name,
                                self.desired["type"], self.desired["data"])
        return backup

    def revert(self, backup) -> None:
        for p, orig in (backup or {}).items():
            value = orig.get("value")
            if value is None:
                reg.delete_value(self.hive, p, self.name)
                reg.delete_created_keys(self.hive, p, orig.get("missing_depth", 0))
            else:
                reg.write_value(self.hive, p, self.name, value["type"], value["data"])

    def describe(self) -> str:
        if self.desired is None:
            return f"{self.hive}\\{self.path} : delete {self.name}"
        return (f"{self.hive}\\{self.path} : {self.name} = "
                f"{self.desired['data']} ({self.desired['type']})")


SERVICE_START = {"boot": 0, "system": 1, "auto": 2, "manual": 3, "disabled": 4}


class ServiceStart(RegistryValue):
    """Changes a service's startup type. Skipped if the service is not installed.
    Takes effect at the next restart; the service is also stopped right away
    when it is being disabled (best effort)."""

    def __init__(self, service, start):
        self.service = service
        self.start = start
        super().__init__("HKLM", rf"SYSTEM\CurrentControlSet\Services\{service}", "Start",
                         {"type": "dword", "data": SERVICE_START[start]},
                         only_if_key_exists=True)

    def apply(self, backup):
        backup = super().apply(backup)
        if self.start == "disabled" and not reg.sandboxed():
            try:
                _run(["sc.exe", "stop", self.service])
            except RuntimeError:
                pass  # already stopped, or cannot be stopped live
        return backup

    def describe(self) -> str:
        return f"service {self.service}: startup {self.start}"


# --------------------------------------------------------------- power plans

PLAN_GUIDS = {
    "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
    "high": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
    "ultimate": "e9a42b02-d5df-448d-aa00-03f14749eb61",
}
_GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class PowerCfg:
    """Real powercfg, or a registry-backed fake when sandboxed."""

    _SB = "powercfg"

    def active(self) -> str:
        if reg.sandboxed():
            v = reg.read_value("HKLM", self._SB, "Active")
            return v["data"] if v else PLAN_GUIDS["balanced"]
        return _GUID.search(_run(["powercfg", "/getactivescheme"])).group(0).lower()

    def schemes(self) -> list[str]:
        if reg.sandboxed():
            v = reg.read_value("HKLM", self._SB, "Schemes")
            return list(v["data"]) if v else [PLAN_GUIDS["balanced"], PLAN_GUIDS["high"]]
        return [g.lower() for g in _GUID.findall(_run(["powercfg", "/list"]))]

    def set_active(self, guid: str) -> None:
        if reg.sandboxed():
            reg.write_value("HKLM", self._SB, "Active", "sz", guid)
            return
        _run(["powercfg", "/setactive", guid])

    def duplicate(self, base: str) -> str:
        if reg.sandboxed():
            new = "0badc0de-0000-4000-8000-" + base[-12:]
            reg.write_value("HKLM", self._SB, "Schemes", "multi_sz", self.schemes() + [new])
            return new
        return _GUID.findall(_run(["powercfg", "-duplicatescheme", base]))[-1].lower()

    def delete(self, guid: str) -> None:
        if reg.sandboxed():
            reg.write_value("HKLM", self._SB, "Schemes", "multi_sz",
                            [g for g in self.schemes() if g != guid])
            return
        try:
            _run(["powercfg", "/delete", guid])
        except RuntimeError:
            pass


class PowerPlan(Action):
    """Switches the active power plan. Ultimate Performance is hidden on most
    PCs, so it is created by duplicating it, and that copy is deleted on undo."""

    needs_admin = True

    def __init__(self, plan, powercfg: PowerCfg | None = None):
        self.plan = plan
        self.base = PLAN_GUIDS[plan]
        self.pc = powercfg or PowerCfg()

    def check(self, backup=None) -> bool:
        active = self.pc.active()
        return active == self.base or bool(backup and active == backup.get("target"))

    def apply(self, backup):
        backup = dict(backup or {})
        if "original" not in backup:
            backup["original"] = self.pc.active()
        target = backup.get("target")
        if not target or target not in self.pc.schemes():
            if self.base in self.pc.schemes():
                target = self.base
            else:
                target = self.pc.duplicate(self.base)
                backup["created"] = target
            backup["target"] = target
        self.pc.set_active(target)
        return backup

    def revert(self, backup) -> None:
        if not backup:
            return
        if backup.get("original"):
            self.pc.set_active(backup["original"])
        if backup.get("created") and backup["created"] != backup.get("original"):
            self.pc.delete(backup["created"])

    def describe(self) -> str:
        return f"power plan: {self.plan}"


# ------------------------------------------------------------------ factory

def from_json(spec: dict) -> list[Action]:
    """Builds actions from catalog JSON. One spec can expand to several actions:
        {"type": "registry", "hive": "HKCU", "path": "...",
         "values": {"Name": ["dword", 1], "Other": null}}
        {"type": "service", "service": "DiagTrack", "start": "disabled"}
        {"type": "powerplan", "plan": "ultimate"}
    """
    t = spec["type"]
    if t == "registry":
        out = []
        for name, val in spec["values"].items():
            desired = None if val is None else {"type": val[0], "data": val[1]}
            out.append(RegistryValue(spec["hive"], spec["path"], name, desired,
                                     spec.get("only_if_key_exists", False)))
        return out
    if t == "service":
        return [ServiceStart(spec["service"], spec["start"])]
    if t == "powerplan":
        return [PowerPlan(spec["plan"])]
    raise ValueError(f"unknown action type {t}")
