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
    # Whether the last apply() changed anything on the PC (False when every
    # setting already had the wanted value). Subclasses set it on each apply.
    wrote = True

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

    @staticmethod
    def _same(current, want) -> bool:
        """current and want are {"type", "data"} dicts or None (value absent)."""
        if want is None or current is None:
            return current is want
        want_t, want_d = want["type"], want["data"]
        if current["type"] != want_t:
            return False
        if want_t in ("dword", "qword"):
            return int(current["data"]) == int(want_d)
        if want_t == "binary":
            return str(current["data"]).lower() == str(want_d).lower()
        return current["data"] == want_d

    def _matches(self, current) -> bool:
        return self._same(current, self.desired)

    def _blocked(self, p: str, e: PermissionError) -> PermissionError:
        return PermissionError(
            f"Windows blocked the change to {self.hive}\\{p} : {self.name} ({e.strerror or e}). "
            "Windows protects some settings even from administrators.")

    def check(self, backup=None) -> bool:
        targets = self._targets()
        return bool(targets) and all(
            self._matches(reg.read_value(self.hive, p, self.name)) for p in targets)

    def apply(self, backup):
        backup = dict(backup or {})
        prior, written = set(backup), set()
        for p in self._targets():
            current = reg.read_value(self.hive, p, self.name)
            new = p not in backup
            if new:
                backup[p] = {
                    "value": current,
                    "missing_depth": reg.missing_depth(self.hive, p),
                }
            # Already as wanted: don't write. Some keys (for example the Widgets
            # policy, guarded by Windows' UCPD driver) refuse every write, even
            # one that changes nothing.
            if self._matches(current):
                continue
            try:
                if self.desired is None:
                    reg.delete_value(self.hive, p, self.name)
                else:
                    reg.write_value(self.hive, p, self.name,
                                    self.desired["type"], self.desired["data"])
                written.add(p)
            except BaseException as e:  # incl. Ctrl+C: hand over what changed, then re-raise
                if new:
                    # The value was not changed here, but write_value may have
                    # created the key before the value write was refused.
                    depth = backup[p]["missing_depth"]
                    try:
                        reg.delete_created_keys(self.hive, p, depth)
                    except OSError:
                        pass
                    # Forget the entry only if every key level we found missing
                    # is missing again; otherwise undo still has to remove them.
                    if reg.missing_depth(self.hive, p) >= depth:
                        del backup[p]
                # Targets already changed (e.g. earlier adapters of a '*' path)
                # travel with the error so the engine can still save their backup.
                # Targets skipped because they already matched were not touched.
                partial = {k: v for k, v in backup.items()
                           if k in written or k in prior or k == p}
                # Something of ours is in place if a value was written, or if a
                # key created before the refusal could not be removed again.
                changed = bool(written) or p in partial
                if isinstance(e, PermissionError):
                    err = self._blocked(p, e)
                    err.partial_backup, err.wrote = partial, changed
                    raise err from e
                try:
                    e.partial_backup, e.wrote = partial, changed
                except AttributeError:
                    pass
                raise
        self.wrote = bool(written)
        return backup

    def revert(self, backup) -> None:
        for p, orig in (backup or {}).items():
            value = orig.get("value")
            try:
                if not self._same(reg.read_value(self.hive, p, self.name), value):
                    if value is None:
                        reg.delete_value(self.hive, p, self.name)
                    else:
                        reg.write_value(self.hive, p, self.name, value["type"], value["data"])
                if value is None:
                    reg.delete_created_keys(self.hive, p, orig.get("missing_depth", 0))
            except PermissionError as e:
                raise self._blocked(p, e) from e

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
            except (RuntimeError, OSError):
                pass  # already stopped, cannot be stopped live, or sc.exe unavailable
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
        made = None
        if not target or target not in self.pc.schemes():
            if self.base in self.pc.schemes():
                target = self.base
            else:
                target = made = self.pc.duplicate(self.base)
                backup["created"] = target
            backup["target"] = target
        try:
            self.pc.set_active(target)
        except BaseException:  # incl. Ctrl+C
            if made:  # don't leave behind the copy this call just created
                self.pc.delete(made)
            raise
        self.wrote = bool(made) or backup["original"] != target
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
