"""Runs every tweak against a sandboxed registry (HKCU\\Software\\OpenTweaksSandbox)
and checks that undo leaves it exactly as it was. Nothing real is touched."""
import os
import shutil
import sys
import tempfile
import unittest
import winreg
from pathlib import Path
from unittest import mock

os.environ["OPENTWEAKS_SANDBOX"] = "1"
_HOME = tempfile.mkdtemp(prefix="opentweaks-test-")
os.environ["OPENTWEAKS_HOME"] = _HOME
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opentweaks import actions, bench, engine, reg, timer  # noqa: E402

FAKE_IFACES = ["{11111111-1111-1111-1111-111111111111}", "{22222222-2222-2222-2222-222222222222}"]


def snapshot():
    """Whole sandbox tree as {path: {value: (type, data)}}."""
    out = {}

    def walk(sub):
        try:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub)
        except FileNotFoundError:
            return
        with k:
            vals, i = {}, 0
            while True:
                try:
                    n, d, t = winreg.EnumValue(k, i)
                except OSError:
                    break
                vals[n] = (t, d)
                i += 1
            out[sub] = vals
            kids, i = [], 0
            while True:
                try:
                    kids.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
        for c in kids:
            walk(sub + "\\" + c)

    walk(reg.SANDBOX_ROOT)
    # The simulated powercfg lives here; it stands in for Windows, not for a tweak target.
    out.pop(reg.SANDBOX_ROOT + r"\HKLM\powercfg", None)
    return out


def seed():
    """A plausible starting PC: some values already set, services installed."""
    reg.wipe_sandbox()
    for svc in ("DiagTrack", "SysMain", "WSearch"):
        reg.write_value("HKLM", rf"SYSTEM\CurrentControlSet\Services\{svc}", "Start", "dword", 2)
    for g in FAKE_IFACES:
        reg.write_value("HKLM", rf"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{g}",
                        "EnableDHCP", "dword", 1)
    reg.write_value("HKCU", r"Control Panel\Mouse", "MouseSpeed", "sz", "1")
    reg.write_value("HKCU", r"Control Panel\Mouse", "MouseThreshold1", "sz", "6")
    reg.write_value("HKCU", r"Control Panel\Mouse", "MouseThreshold2", "sz", "10")
    reg.write_value("HKCU", r"Software\Microsoft\DirectX\UserGpuPreferences",
                    "DirectXUserGlobalSettings", "sz", "VRROptimizeEnable=0;")
    reg.write_value("HKLM", r"SYSTEM\CurrentControlSet\Control\PriorityControl",
                    "Win32PrioritySeparation", "dword", 2)


class EngineTests(unittest.TestCase):
    def setUp(self):
        seed()
        p = mock.patch.object(engine, "windows_build", lambda: 22631)  # same tweaks on every PC
        p.start()
        self.addCleanup(p.stop)
        self.state_path = Path(_HOME) / "state.json"
        if self.state_path.exists():
            self.state_path.unlink()
        self.eng = engine.Engine(state=engine.State(self.state_path))

    @classmethod
    def tearDownClass(cls):
        reg.wipe_sandbox()
        shutil.rmtree(_HOME, ignore_errors=True)

    def test_catalog_is_valid(self):
        cat = engine.load_catalog()
        self.assertGreater(len(cat), 25)
        for t in cat:
            self.assertIn(t.risk, engine.RISKS, t.id)
            self.assertIn(t.impact, ("high", "medium", "low", "none"), t.id)
            self.assertIn(t.evidence, ("proven", "situational", "weak"), t.id)
            self.assertIn(t.restart, ("none", "logoff", "reboot"), t.id)
            self.assertTrue(t.actions, t.id)
            if t.risk == "high":
                self.assertTrue(t.default_off_reason, f"{t.id}: high risk needs a reason")

    def test_everything_applies_reads_back_and_undoes_exactly(self):
        before = snapshot()
        for t in self.eng.catalog:
            if not t.supported():
                continue
            r = self.eng.apply(t.id)
            self.assertTrue(r.ok, f"{t.id}: {r.message}")
            self.assertEqual(self.eng.status(t), "on", t.id)
        self.assertNotEqual(snapshot(), before)
        results = self.eng.revert_all()
        self.assertTrue(all(r.ok for r in results), [r.message for r in results if not r.ok])
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.eng.state.ids(), [])

    def test_applying_twice_keeps_the_real_original(self):
        self.eng.apply("mouse-accel-off")
        self.eng.apply("mouse-accel-off")
        self.eng.revert("mouse-accel-off")
        self.assertEqual(reg.read_value("HKCU", r"Control Panel\Mouse", "MouseSpeed"),
                         {"type": "sz", "data": "1"})

    def test_created_key_is_removed_on_undo(self):
        path = r"SYSTEM\CurrentControlSet\Control\Power\PowerThrottling"
        self.assertFalse(reg.key_exists("HKLM", path))
        self.assertTrue(self.eng.apply("power-throttling-off").ok)
        self.assertTrue(reg.key_exists("HKLM", path))
        self.eng.revert("power-throttling-off")
        self.assertFalse(reg.key_exists("HKLM", path))

    def test_wildcard_hits_every_adapter(self):
        self.eng.apply("nagle-off")
        for g in FAKE_IFACES:
            p = rf"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{g}"
            self.assertEqual(reg.read_value("HKLM", p, "TCPNoDelay")["data"], 1)
        self.eng.revert("nagle-off")
        for g in FAKE_IFACES:
            p = rf"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{g}"
            self.assertIsNone(reg.read_value("HKLM", p, "TCPNoDelay"))
            self.assertEqual(reg.read_value("HKLM", p, "EnableDHCP")["data"], 1)

    def test_missing_service_is_not_applicable(self):
        reg.wipe_sandbox()
        t = self.eng.by_id["sysmain-off"]
        self.assertEqual(self.eng.status(t), "n/a")
        self.assertFalse(reg.key_exists("HKLM", r"SYSTEM\CurrentControlSet\Services\SysMain"))

    def test_drift_is_detected(self):
        self.eng.apply("transparency-off")
        reg.write_value("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                        "EnableTransparency", "dword", 1)
        self.assertEqual(self.eng.status(self.eng.by_id["transparency-off"]), "off")
        self.assertIn("transparency-off", self.eng.state.ids())

    def test_state_survives_restart_of_app(self):
        self.eng.apply("mouse-accel-off")
        fresh = engine.Engine(state=engine.State(self.state_path))
        self.assertTrue(fresh.revert("mouse-accel-off").ok)
        self.assertEqual(reg.read_value("HKCU", r"Control Panel\Mouse", "MouseThreshold1")["data"], "6")

    def test_two_power_plans_unwind_to_original(self):
        pc = actions.PowerCfg()
        self.assertEqual(pc.active(), actions.PLAN_GUIDS["balanced"])
        self.eng.apply("power-plan-high")
        self.eng.apply("power-plan-ultimate")
        created = self.eng.state.get("power-plan-ultimate")["backups"]["0"]["created"]
        self.assertIn(created, pc.schemes())
        self.assertEqual(pc.active(), created)
        self.eng.revert_all()
        self.assertEqual(pc.active(), actions.PLAN_GUIDS["balanced"])
        self.assertNotIn(created, pc.schemes())

    DSH = r"SOFTWARE\Policies\Microsoft\Dsh"

    def _protect_dsh(self):
        """Simulates Windows' UCPD driver: every write or delete under the Widgets
        policy key is refused, even when it would change nothing."""
        real_write, real_delete = reg.write_value, reg.delete_value

        def guard(real):
            def inner(hive, path, *a, **kw):
                if hive == "HKLM" and path.lower() == self.DSH.lower():
                    raise PermissionError(13, "Access is denied")
                return real(hive, path, *a, **kw)
            return inner

        return (mock.patch.object(reg, "write_value", guard(real_write)),
                mock.patch.object(reg, "delete_value", guard(real_delete)))

    def test_value_already_set_is_not_rewritten(self):
        reg.write_value("HKLM", self.DSH, "AllowNewsAndInterests", "dword", 0)
        before = snapshot()
        p1, p2 = self._protect_dsh()
        with p1, p2:
            r = self.eng.apply("widgets-off")
            self.assertTrue(r.ok, r.message)
            self.assertEqual(self.eng.status(self.eng.by_id["widgets-off"]), "on")
            r = self.eng.revert("widgets-off")
            self.assertTrue(r.ok, r.message)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.eng.state.ids(), [])

    def test_blocked_write_fails_cleanly(self):
        before = snapshot()
        p1, p2 = self._protect_dsh()
        with p1, p2:
            r = self.eng.apply("widgets-off")
        self.assertFalse(r.ok)
        self.assertIn("Windows blocked the change", r.message)
        self.assertEqual(snapshot(), before)
        self.assertNotIn("widgets-off", self.eng.state.ids())

    def test_blocked_value_write_removes_key_it_created(self):
        # Key creation allowed, value write refused: the new empty key must go.
        before = snapshot()
        real = reg.winreg.SetValueEx

        def deny(k, name, *a):
            if name == "AllowNewsAndInterests":
                raise PermissionError(13, "Access is denied")
            return real(k, name, *a)

        with mock.patch.object(reg.winreg, "SetValueEx", deny):
            r = self.eng.apply("widgets-off")
        self.assertFalse(r.ok)
        self.assertIn("Windows blocked the change", r.message)
        self.assertFalse(reg.key_exists("HKLM", self.DSH))
        self.assertEqual(snapshot(), before)
        self.assertNotIn("widgets-off", self.eng.state.ids())

    def test_blocked_second_adapter_keeps_first_adapter_undoable(self):
        before = snapshot()
        blocked = FAKE_IFACES[1]
        real = reg.write_value

        def guard(hive, path, *a, **kw):
            if blocked in path:
                raise PermissionError(13, "Access is denied")
            return real(hive, path, *a, **kw)

        with mock.patch.object(reg, "write_value", guard):
            r = self.eng.apply("nagle-off")
        self.assertFalse(r.ok)
        self.assertIn("Undo puts back", r.message)
        self.assertIn("nagle-off", self.eng.state.ids())
        first = rf"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{FAKE_IFACES[0]}"
        self.assertEqual(reg.read_value("HKLM", first, "TcpAckFrequency")["data"], 1)
        self.assertTrue(self.eng.revert("nagle-off").ok)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.eng.state.ids(), [])

    def test_failure_in_later_action_keeps_earlier_ones_undoable(self):
        # nagle-off has two actions; block only the second (TCPNoDelay) on adapter 2.
        before = snapshot()
        real = reg.write_value

        def guard(hive, path, name, *a, **kw):
            if FAKE_IFACES[1] in path and name == "TCPNoDelay":
                raise PermissionError(13, "Access is denied")
            return real(hive, path, name, *a, **kw)

        with mock.patch.object(reg, "write_value", guard):
            self.assertFalse(self.eng.apply("nagle-off").ok)
        self.assertTrue(self.eng.revert("nagle-off").ok)
        self.assertEqual(snapshot(), before)

    def test_retry_after_block_finishes_and_undoes(self):
        real = reg.write_value

        def guard(hive, path, *a, **kw):
            if FAKE_IFACES[1] in path:
                raise PermissionError(13, "Access is denied")
            return real(hive, path, *a, **kw)

        before = snapshot()
        with mock.patch.object(reg, "write_value", guard):
            self.eng.apply("nagle-off")
        self.assertEqual(self.eng.status(self.eng.by_id["nagle-off"]), "off")
        self.assertTrue(self.eng.apply("nagle-off").ok)   # block gone: finishes
        self.assertEqual(self.eng.status(self.eng.by_id["nagle-off"]), "on")
        self.assertTrue(self.eng.revert("nagle-off").ok)
        self.assertEqual(snapshot(), before)

    def test_failed_plan_switch_deletes_the_copy_it_made(self):
        pc = actions.PowerCfg()
        schemes = pc.schemes()
        with mock.patch.object(actions.PowerCfg, "set_active",
                               side_effect=RuntimeError("powercfg /setactive failed")):
            r = self.eng.apply("power-plan-ultimate")
        self.assertFalse(r.ok)
        self.assertEqual(pc.schemes(), schemes)
        self.assertEqual(pc.active(), actions.PLAN_GUIDS["balanced"])
        self.assertNotIn("power-plan-ultimate", self.eng.state.ids())

    def test_service_stop_launch_error_keeps_backup(self):
        svc = r"SYSTEM\CurrentControlSet\Services\DiagTrack"

        class ScGateOpen:
            """Only actions.py sees 'not sandboxed' (so it tries sc.exe); every
            registry call still goes through reg, which stays sandboxed."""
            def __getattr__(self, name):
                return getattr(reg, name)

            def sandboxed(self):
                return False

        with mock.patch.object(actions, "reg", ScGateOpen()), \
                mock.patch.object(actions, "_run", side_effect=FileNotFoundError("sc.exe")):
            self.assertTrue(reg.sandboxed())
            a = actions.ServiceStart("DiagTrack", "disabled")
            backup = a.apply(None)
        self.assertEqual(reg.read_value("HKLM", svc, "Start")["data"], 4)
        a.revert(backup)
        self.assertEqual(reg.read_value("HKLM", svc, "Start")["data"], 2)

    def test_refused_leaf_creation_removes_the_parent_it_made(self):
        # CreateKeyEx makes the missing parent, then is refused on the leaf.
        a = actions.RegistryValue("HKLM", r"SOFTWARE\OtTest\Parent\Leaf", "X", {"type": "dword", "data": 1})
        real_create = reg.winreg.CreateKeyEx

        def create(root, sub, *rest):
            if sub.endswith("\\Leaf"):
                real_create(root, sub.rsplit("\\", 1)[0], *rest).Close()
                raise PermissionError(13, "Access is denied")
            return real_create(root, sub, *rest)

        with mock.patch.object(reg.winreg, "CreateKeyEx", create):
            with self.assertRaises(PermissionError) as cm:
                a.apply(None)
        self.assertEqual(cm.exception.partial_backup, {})
        self.assertFalse(reg.key_exists("HKLM", r"SOFTWARE\OtTest"))

    def test_state_save_failure_is_reported_not_raised(self):
        with mock.patch.object(engine.State, "save", side_effect=PermissionError(5, "Access is denied")):
            r = self.eng.apply("mouse-accel-off")
        self.assertFalse(r.ok)
        self.assertIn("Access is denied", r.message)

    def test_change_is_put_back_when_its_backup_cannot_be_saved(self):
        before, real, calls = snapshot(), engine.State.save, []

        def save(st):  # the check before the change works, then the file gets locked
            calls.append(1)
            if len(calls) > 1:
                raise PermissionError(13, "in use")
            real(st)
        with mock.patch.object(engine.State, "save", save):
            r = self.eng.apply("mouse-accel-off")
        self.assertFalse(r.ok)
        self.assertIn("put back", r.message)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.eng.state.ids(), [])

    def test_unsaved_part_is_put_back_when_an_entry_already_exists(self):
        p1 = rf"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{FAKE_IFACES[0]}"
        reg.delete_value("HKLM", p1, "EnableDHCP")
        reg.write_value("HKLM", p1, "EnableDHCP", "dword", 1)
        self.assertTrue(self.eng.apply("nagle-off").ok)
        new = p1.replace(FAKE_IFACES[0], "{33333333-3333-3333-3333-333333333333}")  # a new adapter
        reg.write_value("HKLM", new, "EnableDHCP", "dword", 1)
        before, real, calls = snapshot(), engine.State.save, []

        def save(st):
            calls.append(1)
            if len(calls) > 1:
                raise PermissionError(13, "in use")
            real(st)
        with mock.patch.object(engine.State, "save", save):
            r = self.eng.apply("nagle-off")
        self.assertIn("part-way", r.message)
        self.assertEqual(snapshot(), before)
        self.assertTrue(engine.Engine(state=engine.State(self.state_path)).revert("nagle-off").ok)
        for p in (p1, new):
            self.assertIsNone(reg.read_value("HKLM", p, "TCPNoDelay"))

    def test_undo_is_exact_whichever_saves_fail(self):
        """Fails every pair of saves in a row for every tweak, then carries on as a user would."""
        real = engine.State.save
        for t in self.eng.catalog:
            if not t.supported():
                continue
            for n in range(1, len(t.actions) + 3):
                with self.subTest(tweak=t.id, failing=(n, n + 1)):
                    seed()
                    self.state_path.unlink(missing_ok=True)
                    before, calls = snapshot(), []
                    plan = actions.PowerCfg().active(), actions.PowerCfg().schemes()

                    def save(st):
                        calls.append(1)
                        if len(calls) in (n, n + 1):
                            raise PermissionError(13, "in use")
                        real(st)
                    eng = engine.Engine(state=engine.State(self.state_path))
                    with mock.patch.object(engine.State, "save", save):
                        r = eng.apply(t.id)
                    if "put back" in r.message:
                        self.assertEqual(snapshot(), before)
                    other = "menu-delay-short" if t.id != "menu-delay-short" else "transparency-off"
                    self.assertTrue(eng.apply(other).ok)
                    eng = engine.Engine(state=engine.State(self.state_path))
                    self.assertTrue(all(r.ok for r in eng.revert_all()))
                    self.assertEqual(snapshot(), before)
                    self.assertEqual((actions.PowerCfg().active(), actions.PowerCfg().schemes()), plan)

    def test_failed_save_of_a_reapplied_tweak_does_not_claim_it_was_put_back(self):
        self.eng.apply("transparency-off")
        key = ("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "EnableTransparency")
        reg.write_value(*key, "dword", 1)
        real, calls = engine.State.save, []

        def save(st):
            calls.append(1)
            if len(calls) > 1:
                raise PermissionError(13, "in use")
            real(st)
        with mock.patch.object(engine.State, "save", save):
            r = self.eng.apply("transparency-off")
        self.assertFalse(r.ok)
        self.assertNotIn("put back", r.message)
        self.assertTrue(self.eng.revert("transparency-off").ok)

    def test_import_undo_after_applying_again_uses_the_real_originals(self):
        before, plan = snapshot(), actions.PowerCfg().active()
        ids = ("mouse-accel-off", "transparency-off", "power-plan-ultimate")
        for i in ids:
            self.assertTrue(self.eng.apply(i).ok)
        other = Path(_HOME) / "old2.json"
        self.state_path.replace(other)
        eng = engine.Engine(state=engine.State(self.state_path))
        eng.apply("mouse-accel-off")  # records the tweaked values as the originals
        eng.apply("power-plan-ultimate")
        self.assertEqual(set(eng.import_undo(other)), set(ids))
        self.assertTrue(all(r.ok for r in eng.revert_all()))
        self.assertEqual(snapshot(), before)
        self.assertEqual(actions.PowerCfg().active(), plan)

    def test_import_undo(self):
        self.eng.apply("power-throttling-off")
        self.eng.apply("transparency-off")
        other = Path(_HOME) / "old"
        other.mkdir(exist_ok=True)
        shutil.copy(self.state_path, other / "state.json")
        self.state_path.unlink()
        eng = engine.Engine(state=engine.State(self.state_path))
        eng.apply("game-mode-on")
        self.assertEqual(eng.import_undo(other), ["power-throttling-off", "transparency-off"])
        self.assertEqual(eng.import_undo(other / "state.json"), [])
        self.assertTrue(all(r.ok for r in eng.revert_all()))
        self.assertFalse(reg.key_exists("HKLM", r"SYSTEM\CurrentControlSet\Control\Power\PowerThrottling"))
        for bad in ("{", '{"version": 9, "tweaks": {}}',
                    '{"version": 1, "tweaks": {"power-plan-high": {"backups": {"0": 5}}}}'):
            (other / "state.json").write_text(bad)
            with self.assertRaises(ValueError):
                eng.import_undo(other)

    def test_undo_whose_record_cannot_be_updated_stays_listed(self):
        self.eng.apply("mouse-accel-off")
        with mock.patch.object(engine.State, "drop", side_effect=PermissionError(13, "in use")):
            r = self.eng.revert("mouse-accel-off")
        self.assertFalse(r.ok)
        self.assertIn("mouse-accel-off", self.eng.state.ids())
        self.assertTrue(self.eng.revert("mouse-accel-off").ok)

    def test_state_file_that_cannot_be_replaced_blocks_the_change(self):
        self.eng.apply("game-mode-on")
        before = snapshot()
        with open(self.state_path):  # open without delete sharing, so os.replace fails
            r = self.eng.apply("mouse-accel-off")
        self.assertFalse(r.ok)
        self.assertEqual(snapshot(), before)

    def test_failure_that_changed_nothing_records_nothing(self):
        # Adapter 1 already set, adapter 2 refused: OpenTweaks changed nothing.
        first = rf"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{FAKE_IFACES[0]}"
        reg.write_value("HKLM", first, "TcpAckFrequency", "dword", 1)
        before = snapshot()
        real = reg.write_value

        def guard(hive, path, *a, **kw):
            if FAKE_IFACES[1] in path:
                raise PermissionError(13, "Access is denied")
            return real(hive, path, *a, **kw)

        with mock.patch.object(reg, "write_value", guard):
            r = self.eng.apply("nagle-off")
        self.assertFalse(r.ok)
        self.assertNotIn("Undo puts back", r.message)
        self.assertNotIn("nagle-off", self.eng.state.ids())
        self.assertEqual(snapshot(), before)

    def test_failed_reapply_of_a_tweak_that_is_on_stays_undoable(self):
        self.assertTrue(self.eng.apply("power-plan-high").ok)
        with mock.patch.object(actions.PowerCfg, "set_active",
                               side_effect=RuntimeError("powercfg /setactive failed")):
            r = self.eng.apply("power-plan-high")
        self.assertFalse(r.ok)
        self.assertEqual(self.eng.status(self.eng.by_id["power-plan-high"]), "on")
        self.assertTrue(self.eng.revert("power-plan-high").ok)

    def test_status_read_error_after_failure_still_reports(self):
        # Round 5: the failure handler must not re-read the registry.
        real = reg.write_value

        def guard(hive, path, *a, **kw):
            if FAKE_IFACES[1] in path:
                raise PermissionError(13, "Access is denied")
            return real(hive, path, *a, **kw)

        with mock.patch.object(reg, "write_value", guard),                 mock.patch.object(engine.Engine, "status", side_effect=PermissionError(5, "denied")):
            r = self.eng.apply("nagle-off")
        self.assertFalse(r.ok)
        self.assertIn("nagle-off", self.eng.state.ids())
        self.assertTrue(self.eng.revert("nagle-off").ok)

    def test_failure_after_a_no_op_action_records_nothing(self):
        # Round 6: action 0 (TcpAckFrequency) already set everywhere, so it writes
        # nothing; action 1 (TCPNoDelay) is refused. OpenTweaks changed nothing.
        for g in FAKE_IFACES:
            reg.write_value("HKLM", rf"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{g}",
                            "TcpAckFrequency", "dword", 1)
        before = snapshot()
        real = reg.write_value

        def guard(hive, path, name, *a, **kw):
            if name == "TCPNoDelay":
                raise PermissionError(13, "Access is denied")
            return real(hive, path, name, *a, **kw)

        with mock.patch.object(reg, "write_value", guard):
            r = self.eng.apply("nagle-off")
        self.assertFalse(r.ok)
        self.assertNotIn("Undo puts back", r.message)
        self.assertNotIn("nagle-off", self.eng.state.ids())
        self.assertNotIn("nagle-off", engine.State(self.state_path).ids())  # on disk too
        self.assertEqual(snapshot(), before)

    def test_failure_after_a_real_change_in_earlier_action_is_undoable(self):
        before = snapshot()
        real = reg.write_value

        def guard(hive, path, name, *a, **kw):
            if name == "TCPNoDelay":
                raise PermissionError(13, "Access is denied")
            return real(hive, path, name, *a, **kw)

        with mock.patch.object(reg, "write_value", guard):
            r = self.eng.apply("nagle-off")
        self.assertIn("Undo puts back", r.message)
        self.assertIn("nagle-off", self.eng.state.ids())
        self.assertTrue(self.eng.revert("nagle-off").ok)
        self.assertEqual(snapshot(), before)

    def test_ctrl_c_mid_wildcard_keeps_first_adapter_undoable(self):
        before = snapshot()
        real = reg.write_value

        def guard(hive, path, *a, **kw):
            if FAKE_IFACES[1] in path:
                raise KeyboardInterrupt
            return real(hive, path, *a, **kw)

        with mock.patch.object(reg, "write_value", guard):
            with self.assertRaises(KeyboardInterrupt):
                self.eng.apply("nagle-off")
        fresh = engine.Engine(state=engine.State(self.state_path))
        self.assertIn("nagle-off", fresh.state.ids())
        self.assertTrue(fresh.revert("nagle-off").ok)
        self.assertEqual(snapshot(), before)

    def test_ctrl_c_during_plan_switch_deletes_the_copy(self):
        pc = actions.PowerCfg()
        schemes = pc.schemes()
        with mock.patch.object(actions.PowerCfg, "set_active", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.eng.apply("power-plan-ultimate")
        self.assertEqual(pc.schemes(), schemes)

    def test_blocked_undo_keeps_backup(self):
        self.assertTrue(self.eng.apply("widgets-off").ok)
        p1, p2 = self._protect_dsh()
        with p1, p2:
            r = self.eng.revert("widgets-off")
        self.assertFalse(r.ok)
        self.assertIn("backup kept", r.message)
        self.assertIn("Windows blocked the change", r.message)
        self.assertIn("widgets-off", self.eng.state.ids())
        self.assertTrue(self.eng.revert("widgets-off").ok)  # unblocked: undo completes
        self.assertFalse(reg.key_exists("HKLM", self.DSH))

    def test_undo_skips_value_already_back_to_original(self):
        self.eng.apply("mouse-accel-off")
        reg.write_value("HKCU", r"Control Panel\Mouse", "MouseSpeed", "sz", "1")  # user put it back
        calls = []
        real = reg.write_value
        with mock.patch.object(reg, "write_value",
                               lambda *a, **k: (calls.append(a[2]), real(*a, **k))):
            self.assertTrue(self.eng.revert("mouse-accel-off").ok)
        self.assertNotIn("MouseSpeed", calls)
        self.assertEqual(sorted(calls), ["MouseThreshold1", "MouseThreshold2"])

    def test_presets_respect_risk(self):
        self.assertTrue(all(t.risk == "low" for t in self.eng.preset("safe")))
        everything = {t.id for t in self.eng.preset("everything")}
        self.assertNotIn("memory-integrity-off", everything)   # default_off_reason
        self.assertNotIn("power-plan-ultimate", everything)


    # ---- one pair inside a 'A=1;B=2;' string (windowed-optimizations)
    DX = ("HKCU", r"Software\Microsoft\DirectX\UserGpuPreferences", "DirectXUserGlobalSettings")

    def _dx(self):
        v = reg.read_value(*self.DX)
        return v and v["data"]

    def _set_dx(self, s):
        reg.write_value(*self.DX, "sz", s)

    def test_windowed_optimizations_keeps_auto_hdr(self):
        self._set_dx("AutoHDREnable=1;SwapEffectUpgradeEnable=0;")
        self.assertEqual(self.eng.status(self.eng.by_id["windowed-optimizations"]), "off")
        self.assertTrue(self.eng.apply("windowed-optimizations").ok)
        self.assertIn("AutoHDREnable=1;", self._dx())
        self.assertIn("SwapEffectUpgradeEnable=1;", self._dx())
        self._set_dx("AutoHDREnable=0;SwapEffectUpgradeEnable=1;")  # user turns HDR off meanwhile
        self.assertTrue(self.eng.revert("windowed-optimizations").ok)
        self.assertEqual(self._dx(), "AutoHDREnable=0;SwapEffectUpgradeEnable=0;")

    def test_windowed_optimizations_seen_as_on_next_to_other_settings(self):
        self._set_dx("SwapEffectUpgradeEnable=1;AutoHDREnable=1;")
        self.assertEqual(self.eng.status(self.eng.by_id["windowed-optimizations"]), "on")

    def test_undo_of_a_011_backup_restores_the_whole_string(self):
        # 0.1.1 replaced the whole string and backed the old one up under the same action.
        self._set_dx("SwapEffectUpgradeEnable=1;")
        self.eng.state.put("windowed-optimizations", {"applied_at": "x", "backups": {"0": {
            self.DX[1]: {"value": {"type": "sz", "data": "AutoHDREnable=1;VRROptimizeEnable=1;"},
                         "missing_depth": 0}}}})
        self.assertTrue(self.eng.revert("windowed-optimizations").ok)
        self.assertEqual(self._dx(), "AutoHDREnable=1;VRROptimizeEnable=1;")

    def test_undo_of_a_011_backup_after_other_changes(self):
        self._set_dx("SwapEffectUpgradeEnable=1;VRROptimizeEnable=1;")  # VRR changed since
        self.eng.state.put("windowed-optimizations", {"applied_at": "x", "backups": {"0": {
            self.DX[1]: {"value": {"type": "sz", "data": "VRROptimizeEnable=0;AutoHDREnable=1;"},
                         "missing_depth": 0}}}})
        self.assertTrue(self.eng.revert("windowed-optimizations").ok)
        self.assertEqual(self._dx(), "VRROptimizeEnable=1;AutoHDREnable=1;")

    def test_windowed_optimizations_undo_is_exact(self):
        for typ, data in (("sz", "SwapEffectUpgradeEnable=1;VRROptimizeEnable=0;"), ("sz", "AutoHDREnable=1"),
                          ("sz", ""), ("sz", "flag;a = b ;swapeffectupgradeenable=0"), ("dword", 5),
                          ("expand_sz", "AutoHDREnable=1;"), ("sz", "SwapEffectUpgradeEnable=0;SwapEffectUpgradeEnable=1;"),
                          ("sz", "SwapEffectUpgradeEnable=1;"), (None, None)):
            reg.wipe_sandbox()
            if typ:
                reg.write_value(*self.DX, typ, data)
            before = snapshot()
            r = self.eng.apply("windowed-optimizations")
            self.assertTrue(r.ok, (typ, data, r.message))
            self.assertTrue(self.eng.revert("windowed-optimizations").ok)
            self.assertEqual({k: v for k, v in snapshot().items() if v}, {k: v for k, v in before.items() if v},
                             (typ, data))

    def test_undo_leaves_a_value_the_user_deleted_alone(self):
        self._set_dx("AutoHDREnable=1;")
        self.eng.apply("windowed-optimizations")
        reg.delete_value(*self.DX)
        self.assertTrue(self.eng.revert("windowed-optimizations").ok)
        self.assertIsNone(reg.read_value(*self.DX))

    # ---- actions a later version retired (game-dvr-off's HKLM policy)
    DVR = r"SOFTWARE\Policies\Microsoft\Windows\GameDVR"

    def _as_applied_by_011(self):
        self.eng.apply("game-dvr-off")
        entry = self.eng.state.get("game-dvr-off")
        entry["backups"]["2"] = {self.DVR: {"value": None,
                                            "missing_depth": reg.missing_depth("HKLM", self.DVR)}}
        self.eng.state.put("game-dvr-off", entry)
        reg.write_value("HKLM", self.DVR, "AllowGameDVR", "dword", 0)

    def test_game_dvr_no_longer_touches_the_policy(self):
        t = self.eng.by_id["game-dvr-off"]
        self.assertFalse(t.needs_admin)
        self.assertTrue(self.eng.apply(t.id).ok)
        self.assertEqual(self.eng.status(t), "on")
        self.assertIsNone(reg.read_value("HKLM", self.DVR, "AllowGameDVR"))

    def test_retired_action_from_an_older_version_is_undone(self):
        self._as_applied_by_011()
        self.assertTrue(self.eng.revert("game-dvr-off").ok)
        self.assertFalse(reg.key_exists("HKLM", self.DVR))

    def test_applying_again_puts_back_only_the_retired_part(self):
        before = snapshot()
        self._as_applied_by_011()
        t = self.eng.by_id["game-dvr-off"]
        self.assertEqual(self.eng.status(t), "partial")
        self.assertIn("AllowGameDVR", self.eng.pending(t))
        self.assertTrue(self.eng.apply(t.id).ok)
        self.assertEqual(self.eng.status(t), "on")
        self.assertFalse(reg.key_exists("HKLM", self.DVR))
        self.assertTrue(self.eng.revert(t.id).ok)
        self.assertEqual(snapshot(), before)

    def test_undoing_a_retired_machine_wide_action_needs_admin(self):
        self._as_applied_by_011()
        with mock.patch.object(engine.reg, "sandboxed", lambda: False), \
                mock.patch.object(engine, "is_admin", lambda: False):
            for r in (self.eng.revert("game-dvr-off"), self.eng.apply("game-dvr-off")):
                self.assertFalse(r.ok)
                self.assertIn("administrator", r.message)

    # ---- the undo file is not trusted blindly
    def test_undo_refuses_a_key_the_tweak_does_not_change(self):
        self.eng.state.put("transparency-off", {"applied_at": "x", "backups": {"0": {
            r"Software\Evil": {"value": {"type": "dword", "data": 1}, "missing_depth": 0}}}})
        r = self.eng.revert("transparency-off")
        self.assertFalse(r.ok)
        self.assertFalse(reg.key_exists("HKCU", r"Software\Evil"))
        self.assertIn("transparency-off", self.eng.state.ids())

    def test_backup_paths_match_wildcards_one_level_only(self):
        a = actions.RegistryValue("HKLM", r"A\*\B", "V", {"type": "dword", "data": 1})
        self.assertTrue(a._owns(r"a\{x}\b"))
        for bad in (r"A\x\y\B", r"A\x", r"A\x\C", ""):
            self.assertFalse(a._owns(bad), bad)

    def test_damaged_state_file_is_kept_and_reported(self):
        self.eng.apply("transparency-off")
        broken = self.state_path.read_text()[:60]
        for bad in (broken, "[]", '{"tweaks": []}', "\x00\x00", '{"tweaks": {}, "version": "x"}',
                    '{"tweaks": {}, "version": 1e999}'):
            self.state_path.write_text(bad)
            st = engine.State(self.state_path)
            self.assertIn("damaged", st.notice, bad)
            kept = [p for p in Path(_HOME).glob("state.corrupt-*.json") if p.read_text() == bad]
            self.assertTrue(kept, bad)
            self.assertTrue(engine.Engine(state=st).apply("game-mode-on").ok)
            for p in Path(_HOME).glob("state.corrupt-*.json"):
                p.unlink()

    def test_damaged_state_file_that_cannot_be_moved_is_never_overwritten(self):
        self.state_path.write_text("{broken")
        with mock.patch.object(engine.os, "replace", side_effect=PermissionError(13, "in use")):
            st = engine.State(self.state_path)
        self.assertTrue(st.read_only)
        self.assertFalse(engine.Engine(state=st).apply("game-mode-on").ok)
        self.assertEqual(self.state_path.read_text(), "{broken")

    def test_newer_or_unknown_state_file_is_left_alone(self):
        before = snapshot()
        for text in ('{"version": 99, "tweaks": {}}', '{"version": 2, "entries": []}',
                     '{"version": 1, "tweaks": {"game-dvr-off": {"originals": []}}}',
                     '{"version": 1, "tweaks": {"game-dvr-off": {"backups": {"x": {}}}}}'):
            self.state_path.write_text(text)
            st = engine.State(self.state_path)
            self.assertTrue(st.notice)
            eng = engine.Engine(state=st)
            self.assertFalse(eng.apply("game-mode-on").ok)
            self.assertEqual(eng.revert_all(), [])
            self.assertFalse(eng.revert("game-mode-on").ok)  # not "nothing to undo"
            self.assertEqual(self.state_path.read_text(), text)
        self.assertEqual(snapshot(), before)

    def test_nothing_is_changed_when_the_backup_cannot_be_saved(self):
        before = snapshot()
        with mock.patch.object(engine.Path, "write_text", side_effect=PermissionError(13, "denied")):
            r = self.eng.apply("game-mode-on")
        self.assertFalse(r.ok)
        self.assertIn("administrator", r.message)
        self.assertEqual(snapshot(), before)

    # ---- presets and PC type
    def test_laptops_skip_battery_draining_tweaks(self):
        ids = lambda ts: {t.id for t in ts}  # noqa: E731
        drain = {"power-plan-high", "power-throttling-off", "global-timer-resolution"}
        supported = {i for i in drain if self.eng.by_id[i].supported()}
        self.assertLessEqual(supported, ids(self.eng.preset("balanced", laptop=False)))
        self.assertFalse(drain & ids(self.eng.preset("balanced", laptop=True)))
        self.assertEqual(ids(self.eng.laptop_skipped("balanced", laptop=True)), supported)
        self.assertEqual(self.eng.laptop_skipped("balanced", laptop=False), [])

    def test_copilot_sidebar_only_where_there_is_one(self):
        t = self.eng.by_id["copilot-off"]
        self.assertTrue(t.supported(22631))
        self.assertFalse(t.supported(26100))

    # ---- set in the registry, but still running
    def test_vbs_still_running_is_reported(self):
        def dg(vbs, svc, vbs_forced="", hvci_forced=""):
            return {"vbs_status": vbs, "services_running": svc,
                    "forced": {"vbs_off": vbs_forced, "hvci_off": hvci_forced}}
        vbs, hvci = self.eng.by_id["vbs-off"], self.eng.by_id["memory-integrity-off"]
        self.eng.apply(vbs.id), self.eng.apply(hvci.id)
        with mock.patch.object(engine.reg, "sandboxed", lambda: False), \
                mock.patch.object(self.eng, "status", lambda t: "on"):
            for state, v, h in ((dg(2, [2]), "Restart", "Restart"), (dg(2, [0]), "Restart", ""),
                                (dg(0, []), "", ""), (None, "", ""),
                                (dg(2, [2], "a group policy turns it on"), "group policy", "Restart")):
                with mock.patch.object(engine, "device_guard", lambda s=state: s):
                    for t, want in ((vbs, v), (hvci, h)):
                        got = self.eng.pending(t)
                        self.assertIn(want, got) if want else self.assertEqual(got, "")

    def test_home_override_is_ignored_for_a_real_admin_run(self):
        with mock.patch.object(engine.reg, "sandboxed", lambda: False):
            with mock.patch.object(engine, "is_admin", lambda: True):
                self.assertEqual(engine._home_override(), "")
            with mock.patch.object(engine, "is_admin", lambda: False):
                self.assertEqual(engine._home_override(), _HOME)


class BenchTests(unittest.TestCase):
    def test_presentmon_runs_only_our_unchanged_copy(self):
        with mock.patch.object(engine, "is_admin", lambda: False):
            src = Path(_HOME) / "dl" / "PresentMon-2.0-x64.exe"
            src.parent.mkdir(exist_ok=True)
            src.write_bytes(b"MZ real")
            # Planted files are not picked up.
            tools = Path(_HOME) / "tools"
            tools.mkdir(exist_ok=True)
            (tools / "PresentMon-zz.exe").write_bytes(b"MZ evil")
            self.assertIsNone(bench.find_presentmon())
            bench.set_presentmon(str(src))
            ours = Path(bench.find_presentmon())
            self.assertEqual(ours, tools / "PresentMon.exe")
            src.write_bytes(b"MZ evil")  # swapping the download changes nothing
            self.assertEqual(ours.read_bytes(), b"MZ real")
            self.assertIsNotNone(bench.find_presentmon())
            ours.write_bytes(b"MZ evil")
            path, why = bench.presentmon_status()
            self.assertIsNone(path)
            self.assertIn("changed", why)
            src.write_bytes(b"not an exe")
            with self.assertRaises(ValueError):
                bench.set_presentmon(str(src))
            # A choice saved by 0.1.1 has no hash: ask again.
            bench._settings_path().write_text('{"presentmon": "%s"}' % src.as_posix())
            self.assertIn("again", bench.presentmon_status()[1])
            bench._settings_path().unlink()

    def test_settings_are_not_trusted_as_admin_in_a_writable_folder(self):
        with mock.patch.object(engine, "is_admin", lambda: False):
            src = Path(_HOME) / "pm.exe"
            src.write_bytes(b"MZ x")
            bench.set_presentmon(str(src))
            self.assertIsNotNone(bench.find_presentmon())
        with mock.patch.object(engine, "is_admin", lambda: True):
            self.assertIsNone(bench.find_presentmon())
        bench._settings_path().unlink()

    def _csv(self, frametimes, name="test.csv", col="MsBetweenPresents"):
        p = Path(_HOME) / name
        lines = [f"Application,ProcessID,{col}"]
        lines += [f"game.exe,1,{v}" for v in frametimes]
        lines += ["other.exe,2,5.0"] * 3
        p.write_text("\n".join(lines))
        return p

    def test_stats(self):
        ft = [10.0] * 990 + [40.0] * 10  # 1% of frames are 4x slower
        app, got = bench.read_frametimes(self._csv(ft))
        self.assertEqual(app, "game.exe")
        st = bench.stats(got)
        self.assertAlmostEqual(st["avg_fps"], 1000 * 1000 / (990 * 10 + 400), places=3)
        self.assertEqual(st["stutters"], 10)
        self.assertAlmostEqual(st["worst1_avg_fps"], 25.0)
        self.assertLess(st["p01_low_fps"], st["avg_fps"])

    def test_presentmon2_column_and_compare(self):
        for i in range(3):
            bench.analyze(str(self._csv([10.0 + i * 0.01] * 500, f"a{i}.csv")), "before")
            bench.analyze(str(self._csv([8.0 + i * 0.01] * 500, f"b{i}.csv", col="FrameTime")), "after")
        c = bench.compare("before", "after")
        avg = next(r for r in c["rows"] if r["metric"] == "avg_fps")
        self.assertTrue(avg["better"])
        self.assertAlmostEqual(avg["delta_pct"], 25.0, delta=0.5)
        self.assertEqual(c["runs_a"], 3)


class TimerTests(unittest.TestCase):
    def test_query_and_hold(self):
        q = timer.query()
        self.assertGreater(q["coarsest_ms"], q["finest_ms"])
        with timer.Hold(1.0) as h:
            self.assertLessEqual(h.granted, 1.01)
            self.assertLessEqual(timer.query()["current_ms"], 1.01)
            m = timer.measure_sleep(50)
        self.assertLess(m["mean_ms"], 3.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
