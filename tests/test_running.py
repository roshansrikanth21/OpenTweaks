"""The booster and the one-copy lock, against real but throwaway processes: copies of
python.exe under made-up names. No other app is paused or closed."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ["OPENTWEAKS_SANDBOX"] = "1"
_HOME = os.environ.setdefault("OPENTWEAKS_HOME", tempfile.mkdtemp(prefix="opentweaks-test-"))
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psutil  # noqa: E402

from opentweaks import booster, engine, instance, reg  # noqa: E402

NOT_SANDBOXED = types.SimpleNamespace(sandboxed=lambda: False)  # for the booster only; files stay in _HOME
APP, GAME = f"ot-test-app-{os.getpid()}.exe", f"ot-test-game-{os.getpid()}.exe"
TICK = "import sys,time\nn=0\nwhile True:\n n+=1\n open(sys.argv[1],'w').write(str(n)); time.sleep(.02)"


def wait_for(check, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


class Running(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="opentweaks-run-"))
        base = Path(getattr(sys, "_base_executable", sys.executable)).parent
        for n in (APP, GAME):
            shutil.copy(base / "python.exe", cls.dir / n)
        for pat in ("python3*.dll", "vcruntime*.dll"):
            for f in base.glob(pat):
                shutil.copy(f, cls.dir)
        cls.env = dict(os.environ, PYTHONHOME=sys.base_prefix)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="home-", dir=self.dir))
        p = mock.patch.dict(os.environ, {"OPENTWEAKS_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)

    def spawn(self, name):
        out = self.home / f"{name}.{time.monotonic_ns()}.txt"
        p = subprocess.Popen([str(self.dir / name), "-c", TICK, str(out)], env=self.env)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        p.out = out
        self.assertTrue(wait_for(lambda: self.count(p) > 0), "test app didn't start")
        return p

    @staticmethod
    def count(p):
        for _ in range(100):
            try:
                return int(p.out.read_text())
            except (OSError, ValueError):  # not there yet, or read halfway through a write
                time.sleep(0.005)
        return 0

    def runs(self, p):
        a = self.count(p)
        return wait_for(lambda: self.count(p) > a, 1.0)

    def script(self, body, **kw):
        """Runs body in another process, with the booster for real (sandboxed files)."""
        code = textwrap.dedent(f"""
            import sys, time, types
            sys.path.insert(0, {str(ROOT)!r})
            from opentweaks import booster, cli, instance
            booster.reg = types.SimpleNamespace(sandboxed=lambda: False)
            CFG = {{"mode": "suspend", "games": [{GAME!r}], "targets": [{APP!r}], "raise_game_priority": False}}
            """) + textwrap.dedent(body)
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ), **kw)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def cfg(self, **kw):
        return {"mode": "suspend", "games": [GAME], "targets": [APP], "raise_game_priority": False, **kw}


class BoosterTests(Running):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(booster, "reg", NOT_SANDBOXED)
        p.start()
        self.addCleanup(p.stop)
        self.log = []

    def can_freeze(self):
        return hasattr(booster._nt, "NtCreateProcessStateChange")

    def test_pauses_while_the_game_runs(self):
        for old_way in (False, True):
            with self.subTest(old_way=old_way), \
                    mock.patch.object(booster, "_freeze", (lambda p: None) if old_way else booster._freeze):
                app = self.spawn(APP)
                b = booster.Booster(self.cfg(), log=self.log.append)
                b.start(interval=0.05)
                self.addCleanup(b.stop)
                self.assertTrue(self.runs(app))
                game = self.spawn(GAME)
                self.assertTrue(wait_for(lambda: b.suspended))
                self.assertFalse(self.runs(app))
                self.assertEqual(booster._journal_path().exists(), old_way or not self.can_freeze())
                game.kill()
                self.assertTrue(wait_for(lambda: not b.suspended))
                self.assertTrue(self.runs(app))
                self.assertFalse(booster._journal_path().exists())
                b.stop()
                app.kill()

    def test_killed_booster_does_not_leave_apps_frozen(self):
        if not self.can_freeze():
            self.skipTest("Windows 10: covered by the next test")
        app = self.spawn(APP)
        p = self.script("booster.Booster(CFG).boost(); print('paused', flush=True); time.sleep(60)")
        p.stdout.readline(), p.stdout.readline()
        self.assertFalse(self.runs(app))
        p.kill()  # no clean-up code runs
        self.assertTrue(wait_for(lambda: self.runs(app), 5))

    def test_windows_10_next_start_resumes_them(self):
        app, other = self.spawn(APP), self.spawn(APP)
        p = self.script("""
            booster._freeze = lambda p: None
            booster.Booster(CFG).boost(); print('paused', flush=True); time.sleep(60)""")
        p.stdout.readline(), p.stdout.readline()
        self.assertFalse(self.runs(app) or self.runs(other))
        p.kill()
        time.sleep(0.3)
        self.assertFalse(self.runs(app))  # this is what the list on disk is for
        self.assertEqual(booster.resume_leftovers(self.log.append), 2)
        self.assertTrue(self.runs(app) and self.runs(other))
        self.assertFalse(booster._journal_path().exists())
        self.assertEqual(booster.resume_leftovers(self.log.append), 0)

    def test_leftovers_never_touch_a_reused_pid(self):
        app = self.spawn(APP)
        ps = psutil.Process(app.pid)
        ps.suspend()
        good = {"pid": app.pid, "name": APP, "created": ps.create_time()}
        for bad in ([{**good, "created": good["created"] - 60}], [{**good, "name": "other.exe"}],
                    [{**good, "pid": 2 ** 40}], [{**good, "pid": "x"}], [5, {}, None], {"a": 1}, "x"):
            booster._journal_path().write_text(json.dumps(bad))
            self.assertEqual(booster.resume_leftovers(self.log.append), 0, bad)
            self.assertFalse(booster._journal_path().exists())
        booster._journal_path().write_text("{broken")
        self.assertEqual(booster.resume_leftovers(self.log.append), 0)
        self.assertFalse(self.runs(app))
        booster._journal_path().write_text(json.dumps([good]))
        self.assertEqual(booster.resume_leftovers(self.log.append), 1)
        self.assertTrue(self.runs(app))

    def test_does_not_pause_what_it_could_not_resume_after_a_crash(self):
        app = self.spawn(APP)
        b = booster.Booster(self.cfg(), log=self.log.append)
        with mock.patch.object(booster, "_freeze", lambda p: None), \
                mock.patch.object(booster, "_write_journal", side_effect=PermissionError(13, "denied")):
            self.assertEqual(b.boost(), 0)
        self.assertTrue(self.runs(app))
        self.assertIn("can't be saved", " ".join(self.log))

    def test_nothing_is_paused_after_stop(self):
        """stop() while boost() is halfway: the rest must not be paused afterwards."""
        apps = [self.spawn(APP) for _ in range(3)]
        b, real = booster.Booster(self.cfg(), log=self.log.append), booster._freeze

        def freeze(p):
            h = real(p)
            b.stop()  # e.g. the window is closed right now
            return h
        with mock.patch.object(booster, "_freeze", freeze):
            b.boost()
        b.restore()
        self.assertTrue(all(self.runs(a) for a in apps))

    def test_sandbox_touches_nothing(self):
        app = self.spawn(APP)
        with mock.patch.object(booster, "reg", types.SimpleNamespace(sandboxed=lambda: True)):
            for mode in ("suspend", "close"):
                game = mock.Mock()
                b = booster.Booster(self.cfg(mode=mode, raise_game_priority=True), log=self.log.append)
                b.boost(game)
                self.assertEqual(b.suspended, [])
                game.nice.assert_not_called()
        self.assertTrue(self.runs(app))
        self.assertIn(APP, self.log[0])

    def test_console_break_resumes_apps(self):
        app, game = self.spawn(APP), self.spawn(GAME)
        p = self.script("""
            booster._freeze = lambda p: None   # the kernel would hide a missing handler
            booster.load_config = lambda: CFG
            cli.cmd_boost(None, types.SimpleNamespace(mode=None))""",
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.assertTrue(wait_for(lambda: not self.runs(app)))
        p.send_signal(signal.CTRL_BREAK_EVENT)
        self.assertTrue(wait_for(lambda: p.poll() is not None))
        self.assertTrue(self.runs(app))
        self.assertTrue(self.runs(game))

    def test_damaged_settings_fall_back_to_defaults(self):
        for bad in ("[1]", "{", '{"mode": "kill", "games": "x", "targets": [1], "raise_game_priority": 3}'):
            booster.config_path().write_text(bad)
            cfg = booster.load_config()
            self.assertEqual((cfg["mode"], cfg["games"], cfg["targets"], cfg["raise_game_priority"]),
                             ("suspend", booster.DEFAULT_GAMES, booster.DEFAULT_TARGETS, True))
        booster.save_config(self.cfg(mode="close"))
        self.assertEqual(booster.load_config(), self.cfg(mode="close"))


class InstanceTests(Running):
    def cli(self, *args):
        r = subprocess.run([sys.executable, "-m", "opentweaks", *args], cwd=ROOT, capture_output=True,
                           text=True, env=dict(os.environ))
        return r.returncode, r.stdout + r.stderr

    def test_second_copy_is_refused_until_the_first_is_gone(self):
        p = self.script("l = instance.acquire('command'); print('ok', flush=True); time.sleep(60)")
        p.stdout.readline()
        with self.assertRaises(instance.AlreadyRunning):
            instance.acquire("window")
        self.assertFalse(instance.show_running(wait=1))  # a command has no window
        p.kill()  # crashed: no clean-up
        p.wait()
        lock = instance.acquire("window")
        self.assertTrue(lock.held)
        lock.release()
        lock.release()
        instance.acquire("window").release()

    def test_new_window_takes_over_when_the_other_copy_goes_away(self):
        p = self.script("l = instance.acquire('window'); print('ok', flush=True); time.sleep(1.5)")
        p.stdout.readline()
        lock = instance.acquire_or_show()  # it has no window, and ends while we wait
        self.assertTrue(lock.held)
        lock.release()
        p = self.script("l = instance.acquire('window'); print('ok', flush=True); time.sleep(60)")
        p.stdout.readline()
        with self.assertRaises(instance.AlreadyRunning):
            instance.acquire_or_show(wait=1)
        with mock.patch.object(instance, "show_running", lambda wait: True):
            self.assertIsNone(instance.acquire_or_show())

    def test_declined_uac_rereads_the_undo_file(self):
        from opentweaks import gui
        self.addCleanup(reg.wipe_sandbox)
        app = mock.Mock(booster=None, lock=instance.acquire("window"), eng=engine.Engine())

        def declined():  # a command runs while the UAC prompt is open
            self.assertEqual(self.cli("apply", "game-mode-on", "-y")[0], 0)
            return False
        with mock.patch.object(gui, "relaunch_as_admin", declined):
            gui.App.restart_as_admin(app)
        self.addCleanup(app.lock.release)
        self.assertTrue(app.lock.held)
        self.assertEqual(app.eng.state.ids(), ["game-mode-on"])

    def test_commands_that_change_things_wait_their_turn(self):
        self.addCleanup(reg.wipe_sandbox)
        lock = instance.acquire("window")
        for cmd in (("apply", "game-mode-on", "-y"), ("revert", "--all"), ("import-undo", "x"), ("boost",)):
            rc, out = self.cli(*cmd)
            self.assertEqual(rc, 1, cmd)
            self.assertIn("already running", out)
        self.assertFalse((self.home / "state.json").exists())
        self.assertEqual(self.cli("status")[0], 0)  # reading is always fine
        lock.release()
        self.assertEqual(self.cli("apply", "game-mode-on", "-y")[0], 0)
        self.assertEqual(self.cli("revert", "--all")[0], 0)

    def test_account_that_cannot_write_runs_without_the_lock(self):
        real = instance._k32.CreateFileW

        def denied(*a):
            instance.ctypes.set_last_error(5)
            return instance._INVALID
        with mock.patch.object(instance, "_k32", mock.Mock(CreateFileW=denied)):
            with mock.patch.object(engine, "is_admin", lambda: False):
                self.assertFalse(instance.acquire("window").held)
            with mock.patch.object(engine, "is_admin", lambda: True), self.assertRaises(PermissionError):
                instance.acquire("window")
        self.assertIs(instance._k32.CreateFileW, real)


if __name__ == "__main__":
    unittest.main(verbosity=2)
