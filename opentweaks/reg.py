"""Thin wrapper over winreg.

Every read and write goes through resolve(), so setting OPENTWEAKS_SANDBOX=1
redirects all of it (HKLM included) into HKCU\\Software\\OpenTweaksSandbox.
The tests use that, and it is how you try a tweak without touching Windows.
"""
from __future__ import annotations

import os
import winreg

HIVES = {
    "HKLM": winreg.HKEY_LOCAL_MACHINE,
    "HKCU": winreg.HKEY_CURRENT_USER,
    "HKU": winreg.HKEY_USERS,
    "HKCR": winreg.HKEY_CLASSES_ROOT,
}

TYPES = {
    "dword": winreg.REG_DWORD,
    "qword": winreg.REG_QWORD,
    "sz": winreg.REG_SZ,
    "expand_sz": winreg.REG_EXPAND_SZ,
    "multi_sz": winreg.REG_MULTI_SZ,
    "binary": winreg.REG_BINARY,
}
TYPE_NAMES = {v: k for k, v in TYPES.items()}

SANDBOX_ROOT = r"Software\OpenTweaksSandbox"
_VIEW = winreg.KEY_WOW64_64KEY


def sandboxed() -> bool:
    return os.environ.get("OPENTWEAKS_SANDBOX") == "1"


def resolve(hive: str, path: str):
    hive = hive.upper()
    if hive not in HIVES:
        raise ValueError(f"unknown hive {hive}")
    if sandboxed():
        sub = SANDBOX_ROOT + "\\" + hive
        return winreg.HKEY_CURRENT_USER, (sub + "\\" + path) if path else sub
    return HIVES[hive], path


def _encode(type_name: str, data):
    if type_name == "binary":
        return bytes.fromhex(data)
    if type_name in ("dword", "qword"):
        return int(data)
    if type_name == "multi_sz":
        return list(data)
    return str(data)


def _decode(reg_type: int, data):
    name = TYPE_NAMES.get(reg_type, f"type{reg_type}")
    if isinstance(data, bytes):
        data = data.hex()
    return name, data


def read_value(hive: str, path: str, name: str) -> dict | None:
    """Returns {"type": ..., "data": ...} or None when the value is absent."""
    root, sub = resolve(hive, path)
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | _VIEW) as k:
            data, reg_type = winreg.QueryValueEx(k, name)
    except FileNotFoundError:
        return None
    type_name, data = _decode(reg_type, data)
    return {"type": type_name, "data": data}


def write_value(hive: str, path: str, name: str, type_name: str, data) -> None:
    root, sub = resolve(hive, path)
    with winreg.CreateKeyEx(root, sub, 0, winreg.KEY_SET_VALUE | _VIEW) as k:
        winreg.SetValueEx(k, name, 0, TYPES[type_name], _encode(type_name, data))


def delete_value(hive: str, path: str, name: str) -> None:
    root, sub = resolve(hive, path)
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_SET_VALUE | _VIEW) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def key_exists(hive: str, path: str) -> bool:
    root, sub = resolve(hive, path)
    try:
        winreg.OpenKey(root, sub, 0, winreg.KEY_READ | _VIEW).Close()
        return True
    except FileNotFoundError:
        return False


def subkeys(hive: str, path: str) -> list[str]:
    root, sub = resolve(hive, path)
    out = []
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | _VIEW) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except FileNotFoundError:
        pass
    return out


def delete_key_if_empty(hive: str, path: str) -> bool:
    """Deletes the leaf key only if it has no values and no subkeys."""
    root, sub = resolve(hive, path)
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | _VIEW) as k:
            n_sub, n_val, _ = winreg.QueryInfoKey(k)
        if n_sub or n_val:
            return False
        winreg.DeleteKeyEx(root, sub, _VIEW, 0)
        return True
    except FileNotFoundError:
        return False


def missing_depth(hive: str, path: str) -> int:
    """How many trailing parts of path don't exist yet (0 = key exists)."""
    parts = path.split("\\")
    n = 0
    while parts and not key_exists(hive, "\\".join(parts)):
        parts.pop()
        n += 1
    return n


def delete_created_keys(hive: str, path: str, depth: int) -> None:
    """Removes up to `depth` levels of keys we created, stopping at the first
    one that isn't empty. Levels that are already gone are skipped (a refused
    CreateKeyEx can leave a parent behind without the leaf)."""
    parts = path.split("\\")
    for _ in range(depth):
        if not parts:
            return
        p = "\\".join(parts)
        if key_exists(hive, p) and not delete_key_if_empty(hive, p):
            return
        parts.pop()


def expand(hive: str, path: str) -> list[str]:
    """Expands '*' path segments to the subkeys that exist right now."""
    parts = path.split("\\")
    paths = [""]
    for part in parts:
        nxt = []
        for p in paths:
            if part == "*":
                nxt.extend((p + "\\" + s) if p else s for s in subkeys(hive, p))
            else:
                nxt.append((p + "\\" + part) if p else part)
        paths = nxt
    return paths


def wipe_sandbox() -> None:
    """Deletes the whole sandbox tree. Only touches HKCU\\Software\\OpenTweaksSandbox."""
    def _rm(root, sub):
        try:
            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | _VIEW) as k:
                children = []
                i = 0
                while True:
                    try:
                        children.append(winreg.EnumKey(k, i))
                    except OSError:
                        break
                    i += 1
            for c in children:
                _rm(root, sub + "\\" + c)
            winreg.DeleteKeyEx(root, sub, _VIEW, 0)
        except FileNotFoundError:
            pass
    _rm(winreg.HKEY_CURRENT_USER, SANDBOX_ROOT)
