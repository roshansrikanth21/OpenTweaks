"""Checks the parts that need real administrator rights: python tools/admin_check.py
(from an elevated prompt). Works in a throwaway folder and changes no Windows setting.
Prints one line per check and writes them to the file named by the first argument."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opentweaks import engine, secure  # noqa: E402

ICACLS = secure.system_exe("icacls.exe")
GUESTS = "S-1-5-32-546"  # stands in for "another account"
out: list[str] = []


def check(name, ok, extra=""):
    out.append(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{extra}]" if extra else ""))
    print(out[-1])


def icacls(*a):
    return subprocess.run([ICACLS, *map(str, a)], capture_output=True, text=True).stdout


def give_away(p):
    icacls(p, "/setowner", f"*{GUESTS}")


def main():
    if not engine.is_admin():
        sys.exit("run this as administrator")
    import _winapi
    root = secure.known_folder("ProgramData") / f"OpenTweaks-check-{os.getpid()}"
    root.mkdir()
    try:
        victim = root / "victim"
        victim.mkdir()
        (victim / "f.txt").write_text("x")
        victim_acl = icacls(victim) + icacls(victim / "f.txt")

        # 1. A folder as 0.1.1 left it, with files from us and from another account,
        #    a junction, and a handle a program opened before we lock it
        d = root / "OpenTweaks"
        (d / "bench").mkdir(parents=True)
        (d / "tools").mkdir()
        for n in ("state.json", "settings.json", "booster.json", "bench/run.csv", "tools/version.dll"):
            (d / n).write_text(n)
        give_away(d / "booster.json")
        early = secure._open(d, 0x40000 | 0x100)  # WRITE_DAC | FILE_WRITE_ATTRIBUTES
        secure.lock_data_dir(d)
        icacls_by_handle = secure._final_path(early)
        secure._k32.CloseHandle(early)
        check("a handle from before now points at the folder moved aside", ".old-" in icacls_by_handle)
        check("folder is owned by Administrators", secure.owner_sid(d) == secure.ADMINS)
        check("our undo file is kept", (d / "state.json").read_text() == "state.json")
        check("undo file is owned by Administrators", secure.owner_sid(d / "state.json") == secure.ADMINS)
        check("benchmark run is kept", (d / "bench" / "run.csv").exists())
        check("another account's file isn't used", not (d / "booster.json").exists()
              and "booster.json" in str(secure.not_used))
        check("settings.json and tools aren't carried over", not (d / "settings.json").exists()
              and not (d / "tools").exists())
        want = secure._rules(secure.DIR_SDDL)
        check("folder permissions are exactly ours", secure._rules(secure.sddl(d)) == want, secure.sddl(d))
        for p in (d / "state.json", d / "bench", d / "bench" / "run.csv"):
            who = {r.strip("()").split(";")[-1]: r.split(";")[2] for r in secure._rules(secure.sddl(p))[1]}
            check(f"only admins can write {p.relative_to(root)}",
                  who == {"SY": "FA", "BA": "FA", "BU": "0x1200a9"}, str(who))

        # 2. As a non-elevated process of the same user (basic-user token)
        probe = root / "probe.txt"
        probe.write_text("")
        icacls(probe, "/grant", "*S-1-5-32-545:F")
        bat = root / "try.cmd"
        bat.write_text(f'@echo off\r\n(echo x>"{d}\\planted.json") 2>nul && echo created>>"{probe}"\r\n'
                       f'(echo x>>"{d}\\state.json") 2>nul && echo changed>>"{probe}"\r\n'
                       f'type "{d}\\state.json" >nul 2>nul && echo readable>>"{probe}"\r\necho ran>>"{probe}"\r\n')
        subprocess.run([secure.system_exe("runas.exe"), "/trustlevel:0x20000",
                        f'{secure.system_exe("cmd.exe")} /c "{bat}"'], capture_output=True)
        for _ in range(50):
            if "ran" in probe.read_text():
                break
            time.sleep(0.2)
        got = probe.read_text().split()
        check("non-admin process ran", "ran" in got, " ".join(got))
        check("non-admin can't create files in the folder", "ran" in got and "created" not in got)
        check("non-admin can't change the undo file", "ran" in got and "changed" not in got)
        check("non-admin can still read it (status)", "readable" in got)

        # 3. The folder itself planted by another account, or as a junction
        for name, plant in (("planted", lambda p: (p.mkdir(), (p / "state.json").write_text("evil"), give_away(p))),
                            ("junction", lambda p: _winapi.CreateJunction(str(victim), str(p)))):
            p = root / name
            plant(p)
            secure.lock_data_dir(p)
            check(f"{name} data folder is replaced by a clean one", os.listdir(p) == []
                  and secure.owner_sid(p) == secure.ADMINS and not secure.is_link(p))
        for name, sddl in (("deny", "D:P(D;OICI;FA;;;WD)"), ("empty", "D:P")):
            p = root / f"shut-{name}"
            p.mkdir()
            give_away(p)
            subprocess.run([secure.system_exe("WindowsPowerShell\\v1.0\\powershell.exe"), "-NoProfile", "-Command",
                            f"$a=New-Object Security.AccessControl.DirectorySecurity; "
                            f"$a.SetSecurityDescriptorSddlForm('{sddl}','Access'); "
                            f"[IO.Directory]::SetAccessControl('{p}',$a)"], capture_output=True)
            shut = secure._inspect(p)
            secure.lock_data_dir(p)
            check(f"a folder that shuts admins out ({name}) is replaced",
                  shut[0] == "foreign" and secure._inspect(p)[0] == "locked", shut[1])
        check("junction target is still untouched", icacls(victim) + icacls(victim / "f.txt") == victim_acl)

        # 4. An admin run ignores an environment that points elsewhere
        os.environ.pop("OPENTWEAKS_SANDBOX", None)
        os.environ["OPENTWEAKS_HOME"] = os.environ["ProgramData"] = str(root / "evil")
        real = engine.data_dir()
        check("environment can't move the data folder", "evil" not in str(real), str(real))
        check("real data folder is locked", secure._inspect(real)[0] == "locked", secure.sddl(real))
        st = engine.State()
        check("real undo file still loads", not st.notice and not st.read_only, f"{len(st.ids())} tweak(s)")
        os.environ["OPENTWEAKS_SANDBOX"] = "1"
        dg = None
        dg = engine.device_guard()
        check("VBS check works as admin", dg is not None, str(dg))
    except Exception as e:  # noqa: BLE001
        check("no unexpected error", False, f"{type(e).__name__}: {e}")
    finally:
        for p in root.rglob("*"):
            if secure.is_link(p) and p.is_dir():
                os.rmdir(p)
        icacls(root, "/setowner", f"*{secure.ADMINS}", "/T", "/C", "/Q")
        shutil.rmtree(root, ignore_errors=True)
        check("cleaned up", not root.exists())
        if len(sys.argv) > 1:
            Path(sys.argv[1]).write_text("\n".join(out), encoding="utf-8")
    return any(x.startswith("FAIL") for x in out)


if __name__ == "__main__":
    sys.exit(main())
