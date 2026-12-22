"""The admin-only data folder. Runs without administrator rights: the owner check is
faked per file, and the permissions set are ones the current user may set. The real
thing (as admin, against a non-admin process) is checked by tools/admin_check.py."""
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["OPENTWEAKS_SANDBOX"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opentweaks import secure  # noqa: E402

ME = secure.current_user_sid()
OTHER = "S-1-5-21-1-2-3-1009"
LOCKED = secure._rules(f"D:P(A;OICI;FA;;;{ME})(A;OICI;0x1200a9;;;BU)")


def junction(link: Path, target: Path):
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def set_reparse(handle, buf: bytes) -> bool:
    import ctypes
    k32, n = ctypes.WinDLL("kernel32"), ctypes.c_ulong()
    k32.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_char_p, ctypes.c_ulong,
                                    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
    return bool(k32.DeviceIoControl(handle, 0x900A4, buf, len(buf), None, 0, ctypes.byref(n), None))


def make_junction_through(handle, target: Path) -> bool:
    """Turns the open, empty folder into a junction (what an attacker's old handle allows)."""
    import struct
    sub = ("\\??\\" + str(target)).encode("utf-16-le")
    path = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, 0) + sub + b"\0\0\0\0"
    return set_reparse(handle, struct.pack("<IHH", 0xA0000003, len(path), 0) + path)


class LockTests(unittest.TestCase):
    """d.old-* is what was there before; d is the new, locked folder."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="opentweaks-lock-"))
        self.d = self.root / "OpenTweaks"
        secure._locked.clear()
        secure.not_used.clear()
        secure.recoverable.clear()
        self.foreign = set()  # names another account "owns"
        real_owner = secure._owner

        def owner(h):
            name = secure._final_path(h).rpartition("\\")[2]
            return OTHER if name in {n.lower() for n in self.foreign} else real_owner(h)
        for p in (mock.patch.object(secure, "_owner", owner),
                  mock.patch.object(secure, "_ADMIN_OWNERS", {ME, secure.ADMINS}),
                  mock.patch.object(secure, "DIR_SDDL",
                                    f"O:{ME}D:P(A;OICI;FA;;;{ME})(A;OICI;0x1200a9;;;BU)")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.root)  # removes junctions without following them

    def old(self):
        return [p for p in self.root.iterdir() if ".old-" in p.name]

    def relock(self):
        secure._locked.clear()
        secure.lock_data_dir(self.d)

    def test_new_folder_is_locked_and_passes_it_on(self):
        secure.lock_data_dir(self.d)
        self.assertEqual(secure._rules(secure.sddl(self.d)), LOCKED)
        (self.d / "bench").mkdir()
        (self.d / "bench" / "a.csv").write_text("x")
        for p in (self.d / "bench", self.d / "bench" / "a.csv"):
            self.assertIn("0x1200a9;;;BU)", secure.sddl(p))
            self.assertNotIn(";;;AU)", secure.sddl(p))
        self.relock()  # a locked folder is left as it is
        self.assertTrue((self.d / "bench" / "a.csv").exists())
        self.assertEqual([p.name for p in self.root.iterdir()], ["OpenTweaks"])

    def test_folder_from_011_is_replaced_and_its_data_kept(self):
        (self.d / "bench").mkdir(parents=True)
        (self.d / "tools").mkdir()
        for n in ("state.json", "booster.json", "settings.json", "bench/a.csv", "bench/a.json",
                  "bench/x.dll", "tools/version.dll"):
            (self.d / n).write_text(n)
        secure.lock_data_dir(self.d)
        got = sorted(p.relative_to(self.d).as_posix() for p in self.d.rglob("*") if p.is_file())
        self.assertEqual(got, ["bench/a.csv", "bench/a.json", "booster.json", "state.json"])
        self.assertEqual((self.d / "state.json").read_text(), "state.json")
        self.assertEqual(secure._rules(secure.sddl(self.d)), LOCKED)
        self.assertEqual(len(self.old()), 1)
        self.assertEqual(secure.not_used, [])  # a routine upgrade isn't worth a warning

    def test_a_handle_opened_before_the_lock_is_useless_after_it(self):
        evil = self.root / "evil"
        evil.mkdir()
        (evil / "settings.json").write_text("evil")
        self.d.mkdir()
        h = secure._open(self.d, 0x100)  # FILE_WRITE_ATTRIBUTES is enough to make a junction
        try:
            secure.lock_data_dir(self.d)
            self.assertTrue(make_junction_through(h, evil))  # it hits the folder moved aside
        finally:
            secure._k32.CloseHandle(h)
        self.assertFalse(secure.is_link(self.d))
        self.assertFalse((self.d / "settings.json").exists())

    def test_files_of_another_account_are_not_used(self):
        (self.d / "bench").mkdir(parents=True)
        for n in ("state.json", "booster.json", "bench/evil.csv"):
            (self.d / n).write_text(n)
        self.foreign = {"state.json", "evil.csv"}
        secure.lock_data_dir(self.d)
        self.assertEqual([p.name for p in self.d.rglob("*") if p.is_file()], ["booster.json"])
        self.assertEqual(len(secure.not_used), 2)
        self.assertEqual((self.old()[0] / "state.json").read_text(), "state.json")

    def test_folder_of_another_account_is_not_read(self):
        self.d.mkdir()
        (self.d / "state.json").write_text("planted")
        self.foreign = {"OpenTweaks"}
        with mock.patch.object(secure, "_inspect", side_effect=[
                secure._inspect(self.d), ("locked", "")]):
            secure.lock_data_dir(self.d)
        self.assertEqual(os.listdir(self.d), [])
        self.assertIn("another account", secure.not_used[0])
        self.assertEqual(secure.recoverable, self.old())  # the user is asked about it

    def test_links_are_never_followed(self):
        victim = self.root / "victim"
        victim.mkdir()
        (victim / "f.csv").write_text("secret")
        before = [secure.sddl(p) for p in (victim, victim / "f.csv")]
        self.d.mkdir()
        junction(self.d / "bench", victim)
        os.link(victim / "f.csv", self.d / "booster.json")
        secure.lock_data_dir(self.d)
        self.assertEqual([p.name for p in self.d.rglob("*") if p.is_file()], [])
        shutil.rmtree(self.d)
        junction(self.d, victim)  # the data folder itself is the link
        self.relock()
        self.assertFalse(secure.is_link(self.d))
        self.assertEqual(os.listdir(self.d), [])
        self.assertIn("victim", secure.not_used[-1])  # says where the user's data may be
        self.assertEqual([secure.sddl(p) for p in (victim, victim / "f.csv")], before)
        self.assertEqual(os.listdir(victim), ["f.csv"])

    def test_a_file_or_dead_link_in_its_place_is_moved(self):
        self.d.write_text("in the way")
        secure.lock_data_dir(self.d)
        self.assertTrue(self.d.is_dir())
        os.rmdir(self.d)
        gone = self.root / "gone"
        gone.mkdir()
        junction(self.d, gone)
        gone.rmdir()
        self.relock()
        self.assertTrue(self.d.is_dir())
        self.assertFalse(secure.is_link(self.d))

    def test_an_unknown_kind_of_link_is_moved(self):
        import struct
        self.d.mkdir()
        h = secure._open(self.d, 0x100)
        ok = set_reparse(h, struct.pack("<IHH", 0x1234, 4, 0) + b"\1" * 16 + b"data")
        secure._k32.CloseHandle(h)
        self.assertTrue(ok)
        secure.lock_data_dir(self.d)
        self.assertEqual(secure._inspect(self.d)[0], "locked")
        os.rmdir(self.old()[0])

    def test_rename_by_handle(self):
        self.d.mkdir()
        (self.d / "f").write_text("x")
        secure._rename_by_handle(self.d, self.root / "moved")
        self.assertEqual((self.root / "moved" / "f").read_text(), "x")
        self.assertFalse(self.d.exists())

    def test_a_failed_start_leaves_nothing_a_later_one_would_adopt(self):
        self.d.mkdir()
        (self.d / "state.json").write_text("OLD")
        with mock.patch.object(secure, "_move_aside", side_effect=secure.SecureError("busy")), \
                self.assertRaises(secure.SecureError):
            secure.lock_data_dir(self.d)
        secure.lock_data_dir(self.d)
        shutil.rmtree(self.d)  # the user resets OpenTweaks
        self.relock()
        self.assertEqual(os.listdir(self.d), [])

    def test_stops_rather_than_lose_the_undo_file(self):
        self.d.mkdir()
        (self.d / "state.json").write_text("mine")
        real = secure._read_trusted

        def busy(p, expect):
            if p.name == "state.json":
                raise PermissionError(13, "in use")
            return real(p, expect)
        with mock.patch.object(secure, "_read_trusted", busy), self.assertRaises(secure.SecureError):
            secure.lock_data_dir(self.d)
        self.assertEqual((self.d / "state.json").read_text(), "mine")
        with mock.patch.object(secure, "_move_aside", side_effect=secure.SecureError("busy")), \
                self.assertRaises(secure.SecureError):
            secure.lock_data_dir(self.d)
        self.assertEqual((self.d / "state.json").read_text(), "mine")
        secure.lock_data_dir(self.d)  # works once it is free
        self.assertEqual((self.d / "state.json").read_text(), "mine")

    def test_stopped_between_the_two_renames(self):
        self.d.mkdir()
        (self.d / "state.json").write_text("mine")
        real = os.rename

        def crash(a, b):
            if ".new-" in str(a):
                raise KeyboardInterrupt
            real(a, b)
        with mock.patch.object(secure.os, "rename", crash), self.assertRaises(KeyboardInterrupt):
            secure.lock_data_dir(self.d)
        self.assertFalse(self.d.exists())
        secure.lock_data_dir(self.d)
        self.assertEqual((self.d / "state.json").read_text(), "mine")


class SystemToolTests(unittest.TestCase):
    def test_windows_tools_are_started_by_full_path(self):
        for name in ("sc.exe", "powercfg.exe", "taskkill.exe"):
            p = Path(secure.system_exe(name))
            self.assertTrue(p.is_absolute() and p.is_file(), name)
        src = Path(secure.__file__).parent
        bare = re.compile(r"""\[\s*["'](sc|powercfg|icacls|powershell|taskkill|reg|cmd)(\.exe)?["']""")
        for f in src.glob("*.py"):
            self.assertIsNone(bare.search(f.read_text(encoding="utf-8")), f.name)

    def test_known_folders_ignore_the_environment(self):
        real = secure.known_folder("ProgramData")
        with mock.patch.dict(os.environ, {"ProgramData": r"C:\evil", "LOCALAPPDATA": r"C:\evil",
                                          "SystemDrive": r"C:\evil", "SystemRoot": r"C:\evil"}):
            self.assertEqual(secure.known_folder("ProgramData"), real)
            self.assertTrue(secure.known_folder("LocalAppData").is_dir())

    def test_powershell_ignores_user_modules(self):
        with mock.patch.dict(os.environ, {"PSModulePath": r"C:\evil", "COR_ENABLE_PROFILING": "1"}):
            out = secure.run_powershell("$env:PSModulePath; $env:COR_ENABLE_PROFILING; "
                                        "(Get-Command Checkpoint-Computer).Source", timeout=30).stdout
        self.assertNotIn("evil", out)
        self.assertNotRegex(out, r"(?m)^1\s*$")
        self.assertIn("Microsoft.PowerShell.Management", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
