"""Keeps the elevated app from trusting things other programs can change.

OpenTweaks runs as administrator, so anything it reads, runs or loads must not be
writable by someone who isn't one:

* lock_data_dir() makes sure %ProgramData%\\OpenTweaks is a folder only administrators
  can write to. Windows' default there lets every user create files in a new subfolder,
  so another account could plant an undo file or settings for the next admin run to use.
* system_exe() / run_powershell() start Windows' own tools by full path. Given a bare
  name, Windows looks in the app's own folder first, which is usually Downloads.
* known_folder() asks Windows where a folder is instead of trusting environment
  variables, which any program running as the user can set.
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import re
import subprocess
import time
import uuid
from ctypes import wintypes as w
from pathlib import Path

SYSTEM, ADMINS = "S-1-5-18", "S-1-5-32-544"

# Owner Administrators; full control for SYSTEM and Administrators, read for Users, passed
# on to everything made inside; P = don't inherit anything from the parent folder.
DIR_SDDL = "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)"
_ADMIN_OWNERS = {SYSTEM, ADMINS}

not_used: list[str] = []  # what lock_data_dir() refused to trust, for the GUI / CLI to mention
recoverable: list[Path] = []  # folders among those with an undo file the user may want back
_locked: set[str] = set()

_adv = ctypes.WinDLL("advapi32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32")
_ole32 = ctypes.WinDLL("ole32")


class _FileInfo(ctypes.Structure):  # BY_HANDLE_FILE_INFORMATION
    _fields_ = [("attributes", w.DWORD), ("created", w.FILETIME), ("accessed", w.FILETIME),
                ("written", w.FILETIME), ("volume", w.DWORD), ("size_high", w.DWORD),
                ("size_low", w.DWORD), ("links", w.DWORD), ("index_high", w.DWORD),
                ("index_low", w.DWORD)]


_k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
_k32.CreateFileW.restype = w.HANDLE
_k32.GetFileInformationByHandle.argtypes = [w.HANDLE, ctypes.POINTER(_FileInfo)]
_k32.GetFinalPathNameByHandleW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD]
_k32.CreateDirectoryW.argtypes = [w.LPCWSTR, ctypes.c_void_p]
_k32.GetSystemWindowsDirectoryW.argtypes = [w.LPWSTR, w.UINT]
_k32.SetFileInformationByHandle.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
_k32.LocalFree.argtypes = [ctypes.c_void_p]
_k32.LocalFree.restype = ctypes.c_void_p
_k32.GetCurrentProcess.restype = w.HANDLE
_k32.CloseHandle.argtypes = [w.HANDLE]
_k32.GetSystemDirectoryW.argtypes = [w.LPWSTR, w.UINT]
_adv.GetSecurityInfo.argtypes = [w.HANDLE, ctypes.c_int, w.DWORD, ctypes.POINTER(ctypes.c_void_p),
                                 ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.c_void_p)]
_adv.GetSecurityInfo.restype = w.DWORD
_adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
    ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
_adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    w.LPCWSTR, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
_adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
_adv.LookupPrivilegeValueW.argtypes = [w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p]
_adv.AdjustTokenPrivileges.argtypes = [w.HANDLE, w.BOOL, ctypes.c_void_p, w.DWORD,
                                       ctypes.c_void_p, ctypes.c_void_p]
_adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
_adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
                                     ctypes.POINTER(w.DWORD)]
_shell32.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, w.DWORD, w.HANDLE,
                                          ctypes.POINTER(ctypes.c_void_p)]
_shell32.SHGetKnownFolderPath.restype = ctypes.c_long
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

_INVALID = ctypes.c_void_p(-1).value
_READ_CONTROL, _READ_ATTRS, _READ_DATA = 0x20000, 0x80, 0x1
_OWNER_INFO, _DACL_INFO = 1, 4
_ATTR_DIR, _ATTR_REPARSE = 0x10, 0x400


class SecureError(OSError):
    """The data folder can't be made safe to use; the message says what to do."""


class _Untrusted(Exception):
    pass


# ------------------------------------------------------------------ Windows' own folders and tools

_FOLDERS = {"ProgramData": "62AB5D82-FDC1-4DC3-A9DD-070D1D495D97",
            "LocalAppData": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091"}


def windows_dir() -> Path:
    buf = ctypes.create_unicode_buffer(300)
    if not _k32.GetSystemWindowsDirectoryW(buf, 300):
        raise ctypes.WinError(ctypes.get_last_error())
    return Path(buf.value)


def known_folder(name: str) -> Path:
    # Windows expands %SystemDrive% here from our environment, so set it right first.
    os.environ["SystemDrive"] = windows_dir().drive
    os.environ["SystemRoot"] = os.environ["windir"] = str(windows_dir())
    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(_FOLDERS[name]).bytes_le)
    out = ctypes.c_void_p()
    hr = _shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(out))
    try:
        if hr != 0 or not out.value:
            raise SecureError(f"Windows can't say where {name} is (0x{hr & 0xffffffff:08x})")
        return Path(ctypes.wstring_at(out.value))
    finally:
        _ole32.CoTaskMemFree(out)


def system_dir() -> Path:
    buf = ctypes.create_unicode_buffer(300)
    if not _k32.GetSystemDirectoryW(buf, 300):
        raise ctypes.WinError(ctypes.get_last_error())
    return Path(buf.value)


def system_exe(name: str) -> str:
    """Full path of a tool in System32, e.g. system_exe("powercfg.exe")."""
    return str(system_dir() / name)


def open_in_explorer(target: str) -> None:
    """Opens a web page or folder through Explorer, so it opens as the signed-in user
    and not as administrator (webbrowser would run whatever %BROWSER% says)."""
    subprocess.Popen([str(windows_dir() / "explorer.exe"), target], close_fds=True)


def run_powershell(command: str, timeout: float | None = None) -> subprocess.CompletedProcess:
    """Runs Windows PowerShell with only Windows' own modules and a clean environment."""
    s32 = system_dir()
    home = s32 / "WindowsPowerShell" / "v1.0"
    env = {"SystemRoot": str(s32.parent), "windir": str(s32.parent), "SystemDrive": s32.drive,
           "PATH": f"{s32};{s32.parent};{home}", "PATHEXT": ".COM;.EXE;.BAT;.CMD",
           "PSModulePath": str(home / "Modules")}
    for k in ("TEMP", "TMP", "COMPUTERNAME", "USERNAME", "USERPROFILE"):
        if k in os.environ:
            env[k] = os.environ[k]
    return subprocess.run([str(home / "powershell.exe"), "-NoProfile", "-NonInteractive",
                           "-Command", command], capture_output=True, text=True, errors="replace",
                          timeout=timeout, env=env, cwd=str(s32), creationflags=0x08000000)


# ------------------------------------------------------------------ who owns what

def _sid_str(psid) -> str | None:
    s = ctypes.c_void_p()
    if not _adv.ConvertSidToStringSidW(psid, ctypes.byref(s)):
        return None
    try:
        return ctypes.wstring_at(s.value)
    finally:
        _k32.LocalFree(s)


def current_user_sid() -> str | None:
    tok = w.HANDLE()
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
        return None
    try:
        need = w.DWORD()
        _adv.GetTokenInformation(tok, 1, None, 0, ctypes.byref(need))  # TokenUser
        buf = ctypes.create_string_buffer(need.value)
        if not _adv.GetTokenInformation(tok, 1, buf, need, ctypes.byref(need)):
            return None
        return _sid_str(ctypes.c_void_p.from_buffer(buf).value)  # TOKEN_USER.User.Sid
    finally:
        _k32.CloseHandle(tok)


def _open(path: Path, access: int):
    # Share everything; OPEN_EXISTING; BACKUP_SEMANTICS opens folders, and
    # OPEN_REPARSE_POINT opens a link or junction itself, never what it points to.
    h = _k32.CreateFileW(str(path), access, 7, None, 3, 0x02000000 | 0x00200000, None)
    if h == _INVALID:
        raise ctypes.WinError(ctypes.get_last_error())
    return h


def _owner(handle) -> str | None:
    owner, sd = ctypes.c_void_p(), ctypes.c_void_p()
    if _adv.GetSecurityInfo(handle, 1, _OWNER_INFO, ctypes.byref(owner), None, None, None,
                            ctypes.byref(sd)):  # SE_FILE_OBJECT = 1
        return None
    try:
        return _sid_str(owner)
    finally:
        _k32.LocalFree(sd)


def owner_sid(path: Path | str) -> str | None:
    """String SID of the file's owner, or None if it can't be read."""
    try:
        h = _open(Path(path), _READ_CONTROL)
    except OSError:
        return None
    try:
        return _owner(h)
    finally:
        _k32.CloseHandle(h)


# ------------------------------------------------------------------ the data folder

def _sddl(handle) -> str:
    """Owner and permissions as text, e.g. "O:BAD:P(A;OICI;FA;;;SY)..."; '' if unreadable."""
    sd, text = ctypes.c_void_p(), ctypes.c_void_p()
    what = _OWNER_INFO | _DACL_INFO
    if _adv.GetSecurityInfo(handle, 1, what, None, None, None, None, ctypes.byref(sd)):
        return ""
    try:
        if not _adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                sd, 1, what, ctypes.byref(text), None):
            return ""
        try:
            return ctypes.wstring_at(text.value)
        finally:
            _k32.LocalFree(text)
    finally:
        _k32.LocalFree(sd)


def sddl(path: Path | str) -> str:
    try:
        h = _open(Path(path), _READ_CONTROL)
    except OSError:
        return ""
    try:
        return _sddl(h)
    finally:
        _k32.CloseHandle(h)


def _rules(text: str) -> tuple[bool, frozenset]:
    """(protected from the parent's permissions, the set of access rules)."""
    dacl = text.partition("D:")[2]
    return "P" in dacl.partition("(")[0], frozenset(re.findall(r"\([^)]*\)", dacl))


def is_link(path: Path | str) -> bool:
    """True for a symlink or junction (Path.is_junction needs Python 3.12)."""
    try:
        return bool(os.lstat(path).st_file_attributes & _ATTR_REPARSE)
    except OSError:
        return False


def _info(handle) -> _FileInfo:
    info = _FileInfo()
    if not _k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info


def _final_path(handle) -> str:
    buf = ctypes.create_unicode_buffer(1024)
    n = _k32.GetFinalPathNameByHandleW(handle, buf, 1024, 0)
    if not 0 < n < 1024:
        raise ctypes.WinError(ctypes.get_last_error() or 206)
    return buf.value.lower()


def _inspect(d: Path) -> tuple[str, str]:
    """What is at d: "missing"; "locked" (made by us: safe as it is); "ours" (made by an
    admin or this user, but others could write to it); or "foreign", with the reason."""
    try:
        h = _open(d, _READ_CONTROL | _READ_ATTRS)
    except FileNotFoundError:
        return "missing", ""
    except OSError as e:
        return "foreign", f"it can't be opened: {e.strerror or e}"
    try:
        attrs = _info(h).attributes
        if attrs & _ATTR_REPARSE:
            try:
                target = os.readlink(d).removeprefix("\\\\?\\")
            except (OSError, ValueError):  # ValueError: neither a symlink nor a junction
                target = "somewhere else"
            return "foreign", f"it is a link to {target}"
        if not attrs & _ATTR_DIR:
            return "foreign", "it is a file, not a folder"
        owner = _owner(h)
        if owner in _ADMIN_OWNERS and _rules(_sddl(h)) == _rules(DIR_SDDL):
            return "locked", ""
        if owner in _ADMIN_OWNERS or owner == current_user_sid():
            return "ours", ""
        return "foreign", "another account created it"
    finally:
        _k32.CloseHandle(h)


def _make_locked(path: Path) -> None:
    """Creates a folder that is admin-only from the start. Locking an existing one isn't
    enough: a program that opened it earlier keeps the access it had then."""
    sd = ctypes.c_void_p()
    if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(DIR_SDDL, 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]
    try:
        sa = SecurityAttributes(ctypes.sizeof(SecurityAttributes), sd, False)
        if not _k32.CreateDirectoryW(str(path), ctypes.byref(sa)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _k32.LocalFree(sd)


def _read_trusted(path: Path, expect: str) -> bytes:
    """The file's content, if an admin or this user made it and it really is at
    `expect`. All through one handle, so it can't be swapped halfway."""
    h = _open(path, _READ_CONTROL | _READ_ATTRS | _READ_DATA)
    try:
        info = _info(h)
        if info.attributes & (_ATTR_REPARSE | _ATTR_DIR) or _final_path(h) != expect:
            raise _Untrusted("it is a link or not a file")
        if info.links > 1:
            raise _Untrusted("it is a hard link")
        if _owner(h) not in _ADMIN_OWNERS | {current_user_sid()}:
            raise _Untrusted("another account created it")
        fd, h = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), None
        with os.fdopen(fd, "rb") as f:
            return f.read()
    finally:
        if h is not None:
            _k32.CloseHandle(h)


def _copy_trusted(old: Path, new: Path) -> list[tuple[str, str]]:
    """Copies the undo file, booster lists and benchmark runs. Not settings.json or
    tools: they say which exe to run as admin. Returns (name, reason) of what it refused."""
    h = _open(old, _READ_ATTRS)
    try:
        base = _final_path(h)
    finally:
        _k32.CloseHandle(h)
    names = ["state.json", "booster.json", "booster-suspended.json"]
    try:
        names += [f"bench\\{n}" for n in sorted(os.listdir(old / "bench"))
                  if n.lower().endswith((".csv", ".json"))]
    except OSError:
        pass
    refused = []
    for name in names:
        try:
            data = _read_trusted(old / name, f"{base}\\{name.lower()}")
        except FileNotFoundError:
            continue
        except _Untrusted as e:
            refused.append((name, str(e)))
            continue
        except OSError as e:
            if name != "state.json":
                refused.append((name, f"it can't be read: {e.strerror or e}"))
                continue
            # Never start with an empty undo list because the file was busy.
            raise SecureError(f"OpenTweaks can't read its undo file {old / name} ({e.strerror or e}). "
                              "Close other programs using it, then start OpenTweaks again.") from e
        (new / name).parent.mkdir(exist_ok=True)
        (new / name).write_bytes(data)
    return refused


def _stamped(d: Path, tag: str) -> Path:
    base, n = f"{d.name}.{tag}-{time.strftime('%Y%m%d-%H%M%S')}", 1
    p = d.with_name(base)
    while os.path.lexists(p):
        n += 1
        p = d.with_name(f"{base}-{n}")
    return p


def _enable_privileges(*names: str) -> None:
    class Privilege(ctypes.Structure):  # TOKEN_PRIVILEGES with one entry
        _pack_ = 4
        _fields_ = [("count", w.DWORD), ("luid", ctypes.c_byte * 8), ("attributes", w.DWORD)]
    tok = w.HANDLE()
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), 0x0028, ctypes.byref(tok)):  # ADJUST | QUERY
        return
    try:
        for name in names:
            p = Privilege(1, (ctypes.c_byte * 8)(), 2)  # SE_PRIVILEGE_ENABLED
            if _adv.LookupPrivilegeValueW(None, name, ctypes.addressof(p) + Privilege.luid.offset):
                _adv.AdjustTokenPrivileges(tok, False, ctypes.byref(p), 0, None, None)
    finally:
        _k32.CloseHandle(tok)


def _rename_by_handle(src: Path, dest: Path) -> None:
    """Like os.rename, but opened for backup, so with the backup and restore privileges it
    also works on a folder whose permissions shut administrators out."""
    _enable_privileges("SeBackupPrivilege", "SeRestorePrivilege")
    name = str(dest).encode("utf-16-le")

    class RenameInfo(ctypes.Structure):  # FILE_RENAME_INFO
        _fields_ = [("replace", w.DWORD), ("root", w.HANDLE), ("length", w.DWORD),
                    ("name", ctypes.c_byte * (len(name) + 2))]
    info = RenameInfo(0, None, len(name), (ctypes.c_byte * (len(name) + 2)).from_buffer_copy(name + b"\0\0"))
    h = _open(src, 0x10000 | 0x100000)  # DELETE | SYNCHRONIZE
    try:
        if not _k32.SetFileInformationByHandle(h, 3, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _k32.CloseHandle(h)


def _move_aside(d: Path) -> Path:
    dest = _stamped(d, "old")
    try:
        try:
            os.rename(d, dest)  # on a link, renames the link itself
        except PermissionError as e:
            if e.winerror != 5:  # only "access denied"; "in use" is 32
                raise
            _rename_by_handle(d, dest)
    except OSError as e:
        raise SecureError(f"OpenTweaks needs to replace {d} with a folder only administrators can change, "
                          f"but Windows won't let it be renamed ({e.strerror or e}). Close programs or "
                          "windows that have it open (OpenTweaks itself too), or restart Windows, then start it again. "
                          "If that doesn't help, rename or delete the folder yourself.") from e
    return dest


def lock_data_dir(d: Path) -> None:
    """Makes sure d is a folder only administrators can write to, and was from the moment
    it was made. Any other d is renamed to d.old-<time> and replaced by a new folder with
    copies of the files we can trust. Needs administrator rights; works once per process.
    Raises SecureError if that isn't possible."""
    key = str(d).lower()
    if key in _locked:
        return
    kind, why = _inspect(d)
    if kind == "missing":
        # A complete copy left by a run that was stopped between the two renames below.
        ready = sorted(p for p in d.parent.glob(f"{d.name}.new-*") if _inspect(p)[0] == "locked")
        new = ready[-1] if ready else None
    if kind != "locked":
        if kind != "missing" or new is None:
            part = _stamped(d, "part")
            _make_locked(part)
            refused = _copy_trusted(d, part) if kind == "ours" else []
            new = _stamped(d, "new")
            os.rename(part, new)
            if kind != "missing":
                try:
                    old = _move_aside(d)
                except BaseException:
                    # Not left as .new-: a later start could take it for an interrupted swap.
                    os.rename(new, _stamped(d, "part"))
                    raise
                not_used.extend(f"{old}\\{name} ({reason})" for name, reason in refused)
                if kind == "foreign":
                    not_used.append(f"{old} ({why})")
                if (kind == "foreign" or any(n == "state.json" for n, _ in refused)) \
                        and os.path.isfile(old / "state.json"):  # False, not an error, if unreadable
                    recoverable.append(old)
        for _ in range(5):
            try:
                os.rename(new, d)
                break
            except OSError:
                if not os.path.lexists(d):
                    raise
                not_used.append(f"{_move_aside(d)} (it appeared while OpenTweaks was starting)")
        if _inspect(d)[0] != "locked":
            raise SecureError(f"OpenTweaks can't secure {d}: something keeps replacing it.")
        for p in d.parent.glob(f"{d.name}.new-*"):  # outdated copies of earlier interrupted starts
            if _inspect(p)[0] == "locked":
                os.rename(p, _stamped(d, "old"))
    _locked.add(key)
