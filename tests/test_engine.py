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
        path = r"SOFTWARE\Policies\Microsoft\Windows\GameDVR"
        self.assertFalse(reg.key_exists("HKLM", path))
        self.eng.apply("game-dvr-off")
        self.assertTrue(reg.key_exists("HKLM", path))
        self.eng.revert("game-dvr-off")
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


class BenchTests(unittest.TestCase):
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
