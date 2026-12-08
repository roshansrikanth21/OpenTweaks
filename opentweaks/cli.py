"""Command line: python -m opentweaks <command> (no command opens the GUI)."""
from __future__ import annotations

import argparse
import sys
import time

from . import __version__, bench, booster, engine, reg, timer

COLORS = {"on": "\x1b[32m", "off": "\x1b[90m", "partial": "\x1b[33m", "n/a": "\x1b[90m"}
RESET = "\x1b[0m"


def _status_line(eng: engine.Engine, t: engine.Tweak) -> str:
    s = eng.status(t)
    c = COLORS.get(s, "")
    return (f"{c}{s:>7}{RESET}  {t.id:<30} {t.risk:<6} {t.impact:<6} "
            f"{t.evidence:<11} {t.name}")


def cmd_list(eng, args):
    print(f"{'state':>7}  {'id':<30} {'risk':<6} {'impact':<6} {'evidence':<11} name")
    cat = None
    for t in eng.catalog:
        if args.category and t.category.lower() != args.category.lower():
            continue
        if t.category != cat:
            cat = t.category
            print(f"\n== {cat} ==")
        print(_status_line(eng, t))
        if args.verbose:
            print(f"           {t.description}")
            if t.notes:
                print(f"           note: {t.notes}")
            if t.default_off_reason:
                print(f"           not in presets: {t.default_off_reason}")
            for a in t.actions:
                print(f"           - {a.describe()}")
    return 0


def _pick(eng, args) -> list[engine.Tweak]:
    if getattr(args, "preset", None):
        return eng.preset(args.preset)
    missing = [i for i in args.ids if i not in eng.by_id]
    if missing:
        print("unknown tweak id(s): " + ", ".join(missing), file=sys.stderr)
        sys.exit(2)
    return [eng.by_id[i] for i in args.ids]


def cmd_apply(eng, args):
    picked = _pick(eng, args)
    if not picked:
        print("nothing selected")
        return 2
    if not args.yes:
        print("Will apply:")
        for t in picked:
            print(f"  {t.id:<30} risk {t.risk:<6} {t.name}")
        if input("Continue? [y/N] ").strip().lower() != "y":
            return 1
    if args.restore_point:
        ok, msg = engine.create_restore_point()
        print(f"restore point: {msg}")
    fails = 0
    for t in picked:
        r = eng.apply(t.id)
        fails += not r.ok
        print(f"{'ok ' if r.ok else 'ERR'} {t.id}" + (f"  ({r.message})" if r.message else ""))
    return 1 if fails else 0


def cmd_revert(eng, args):
    results = eng.revert_all() if args.all else [eng.revert(i) for i in args.ids]
    fails = 0
    for r in results:
        fails += not r.ok
        print(f"{'ok ' if r.ok else 'ERR'} undo {r.tweak_id}" + (f"  ({r.message})" if r.message else ""))
    if not results:
        print("nothing to undo")
    return 1 if fails else 0


def cmd_status(eng, args):
    applied = eng.state.ids()
    print(f"OpenTweaks {__version__}  Windows build {engine.windows_build()}  "
          f"admin={engine.is_admin()}  sandbox={reg.sandboxed()}")
    print(f"state file: {eng.state.path}")
    print(f"{len(applied)} tweak(s) applied by OpenTweaks")
    for i in applied:
        t = eng.by_id.get(i)
        if t:
            print(_status_line(eng, t))
        else:
            print(f"  {i} (not in catalog any more; undo still possible)")
    drift = [i for i in applied if i in eng.by_id and eng.status(eng.by_id[i]) != "on"]
    if drift:
        print("\nNot fully on (an apply stopped part-way, or Windows Update or another app "
              "changed them back): " + ", ".join(drift))
        print("Apply them again, or undo with `revert <id>`.")
    return 0


def cmd_restore_point(eng, args):
    ok, msg = engine.create_restore_point()
    print(msg)
    return 0 if ok else 1


def cmd_timer(eng, args):
    q = timer.query()
    print(f"timer resolution: current {q['current_ms']:.4f} ms, "
          f"finest {q['finest_ms']:.4f} ms, default {q['coarsest_ms']:.4f} ms")
    m = timer.measure_sleep(args.samples)
    print(f"Sleep(1) now:     mean {m['mean_ms']:.3f} ms  p99 {m['p99_ms']:.3f} ms  "
          f"max {m['max_ms']:.3f} ms")
    if args.hold:
        with timer.Hold(args.hold) as h:
            print(f"holding {h.granted:.4f} ms")
            m2 = timer.measure_sleep(args.samples)
            print(f"Sleep(1) held:    mean {m2['mean_ms']:.3f} ms  p99 {m2['p99_ms']:.3f} ms  "
                  f"max {m2['max_ms']:.3f} ms")
            print("Keeping it while this runs. Ctrl+C to release.")
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
        print("released")
    return 0


def _print_stats(label, st):
    print(f"[{label}] {st['frames']} frames over {st['seconds']:.1f}s: "
          f"avg {st['avg_fps']:.1f} fps, 1% low {st['p1_low_fps']:.1f}, "
          f"0.1% low {st['p01_low_fps']:.1f}, stdev {st['frametime_stdev_ms']:.2f} ms, "
          f"stutters {st['stutters']}")


def cmd_bench(eng, args):
    if args.bench_cmd == "record":
        r = bench.record(args.process, args.seconds, args.label, delay=args.delay)
        _print_stats(args.label, r["stats"])
    elif args.bench_cmd == "analyze":
        r = bench.analyze(args.csv, args.label, args.process)
        print(f"app: {r['app']}")
        _print_stats(args.label, r["stats"])
    elif args.bench_cmd == "list":
        for s in bench.sessions():
            st = s["stats"]
            print(f"{s['recorded']}  {s['label']:<12} {s['app']:<34} "
                  f"avg {st['avg_fps']:7.1f}  1% {st['p1_low_fps']:7.1f}")
    elif args.bench_cmd == "compare":
        c = bench.compare(args.a, args.b)
        print(f"{c['a']} ({c['runs_a']} run(s))  vs  {c['b']} ({c['runs_b']} run(s))")
        for r in c["rows"]:
            mark = "better" if r["better"] else ("worse" if abs(r["delta_pct"]) > 0.05 else "same")
            print(f"  {r['metric']:<20} {r['a']:10.2f} -> {r['b']:10.2f}  "
                  f"{r['delta_pct']:+6.1f}%  {mark}")
        noise = max(r["noise_pct"] for r in c["rows"][:3])
        if c["runs_a"] < 3 or c["runs_b"] < 3:
            print("\nRecord 3+ runs of each to tell a real change from run-to-run noise.")
        elif noise:
            print(f"\nRun-to-run spread in '{c['a']}': up to {noise:.1f}%. "
                  "Changes smaller than that are noise.")
    return 0


def cmd_boost(eng, args):
    cfg = booster.load_config()
    if args.mode:
        cfg["mode"] = args.mode
    b = booster.Booster(cfg)
    b.start()
    print("Ctrl+C to stop (paused apps are resumed).")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        b.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="opentweaks", description="Open-source Windows tweaks with undo.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("list", help="show every tweak and whether it is on")
    s.add_argument("-c", "--category")
    s.add_argument("-v", "--verbose", action="store_true")

    s = sub.add_parser("apply", help="apply tweaks by id or a preset")
    s.add_argument("ids", nargs="*")
    s.add_argument("--preset", choices=list(engine.PRESETS))
    s.add_argument("-y", "--yes", action="store_true", help="don't ask")
    s.add_argument("--restore-point", action="store_true")

    s = sub.add_parser("revert", help="undo tweaks by id, or --all")
    s.add_argument("ids", nargs="*")
    s.add_argument("--all", action="store_true")

    sub.add_parser("status", help="what OpenTweaks has changed, and anything reset since")
    sub.add_parser("restore-point", help="create a System Restore point")

    s = sub.add_parser("timer", help="measure the timer, optionally hold a finer one")
    s.add_argument("--hold", type=float, metavar="MS", help="e.g. 0.5")
    s.add_argument("--samples", type=int, default=200)

    s = sub.add_parser("bench", help="before/after benchmarks with PresentMon")
    bs = s.add_subparsers(dest="bench_cmd", required=True)
    r = bs.add_parser("record")
    r.add_argument("process", help="game exe, e.g. FortniteClient-Win64-Shipping.exe")
    r.add_argument("--seconds", type=int, default=60)
    r.add_argument("--label", default="run")
    r.add_argument("--delay", type=int, default=0)
    a = bs.add_parser("analyze")
    a.add_argument("csv")
    a.add_argument("--label", default="imported")
    a.add_argument("--process")
    bs.add_parser("list")
    c = bs.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")

    s = sub.add_parser("boost", help="pause chosen apps while a game runs")
    s.add_argument("--mode", choices=["suspend", "close"])

    sub.add_parser("gui", help="open the window")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd in (None, "gui"):
        from . import gui
        return gui.main()
    if args.cmd == "revert" and not args.all and not args.ids:
        print("give tweak ids or --all", file=sys.stderr)
        return 2
    if args.cmd == "apply" and not args.preset and not args.ids:
        print("give tweak ids or --preset", file=sys.stderr)
        return 2
    eng = engine.Engine()
    handler = {
        "list": cmd_list, "apply": cmd_apply, "revert": cmd_revert, "status": cmd_status,
        "restore-point": cmd_restore_point, "timer": cmd_timer, "bench": cmd_bench,
        "boost": cmd_boost,
    }[args.cmd]
    try:
        return handler(eng, args)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
