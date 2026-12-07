"""Before/after benchmarking with Intel PresentMon (MIT licence).

PresentMon records the time between every frame a game presents. From that we
get average FPS, 1% and 0.1% lows and stutter counts, and can compare runs
labelled e.g. "before" and "after". Run each label 3+ times: run-to-run noise
in most games is 2-5%, so smaller differences are not a real result.
"""
from __future__ import annotations

import csv
import glob
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

from .engine import data_dir

FRAMETIME_COLUMNS = ("MsBetweenPresents", "msBetweenPresents", "FrameTime")


def bench_dir() -> Path:
    d = data_dir() / "bench"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _settings_path() -> Path:
    return data_dir() / "settings.json"


def set_presentmon(path: str) -> None:
    p = _settings_path()
    s = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    s["presentmon"] = path
    p.write_text(json.dumps(s, indent=2), encoding="utf-8")


def find_presentmon() -> str | None:
    env = os.environ.get("OPENTWEAKS_PRESENTMON")
    if env and Path(env).is_file():
        return env
    try:
        saved = json.loads(_settings_path().read_text(encoding="utf-8")).get("presentmon")
        if saved and Path(saved).is_file():
            return saved
    except (OSError, ValueError):
        pass
    roots = [Path(sys.executable).parent, Path(sys.executable).parent / "tools",
             Path(__file__).resolve().parent.parent / "tools", data_dir() / "tools"]
    for r in roots:
        hits = sorted(glob.glob(str(r / "PresentMon*.exe")))
        if hits:
            return hits[-1]
    for name in ("PresentMon.exe", "PresentMon"):
        if (p := shutil.which(name)):
            return p
    return None


# ------------------------------------------------------------------ analysis

def read_frametimes(csv_path: str | Path, process: str | None = None) -> tuple[str, list[float]]:
    """Returns (application, frametimes in ms). If the capture holds several
    processes, uses `process` or the one with the most frames."""
    by_app: dict[str, list[float]] = {}
    with open(csv_path, newline="", encoding="utf-8", errors="replace") as f:
        rows = csv.DictReader(f)
        col = next((c for c in FRAMETIME_COLUMNS if c in (rows.fieldnames or [])), None)
        if col is None:
            raise ValueError(f"no frame-time column in {csv_path}; "
                             f"expected one of {', '.join(FRAMETIME_COLUMNS)}")
        for row in rows:
            try:
                v = float(row[col])
            except (TypeError, ValueError):
                continue
            if v > 0 and math.isfinite(v):
                by_app.setdefault(row.get("Application") or "?", []).append(v)
    if not by_app:
        raise ValueError(f"no frames in {csv_path}")
    if process:
        key = next((a for a in by_app if a.lower() == process.lower()), None)
        if key is None:
            raise ValueError(f"{process} not in capture (found: {', '.join(by_app)})")
    else:
        key = max(by_app, key=lambda a: len(by_app[a]))
    return key, by_app[key]


def _pct(sorted_vals: list[float], p: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def stats(frametimes: list[float]) -> dict:
    ft = sorted(frametimes)
    n = len(ft)
    total = sum(ft)
    median = _pct(ft, 0.5)
    worst1 = ft[-max(1, n // 100):]
    return {
        "frames": n,
        "seconds": total / 1000,
        "avg_fps": 1000 * n / total,
        "p1_low_fps": 1000 / _pct(ft, 0.99),         # 99th percentile frame time
        "p01_low_fps": 1000 / _pct(ft, 0.999),
        "worst1_avg_fps": 1000 * len(worst1) / sum(worst1),
        "frametime_median_ms": median,
        "frametime_stdev_ms": statistics.pstdev(ft) if n > 1 else 0.0,
        "stutters": sum(1 for v in frametimes if v > 2 * median),
    }


def save_session(label: str, st: dict, app: str, source: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)
    path = bench_dir() / f"{stamp}_{safe}.json"
    n = 2
    while path.exists():
        path = bench_dir() / f"{stamp}_{safe}_{n}.json"
        n += 1
    path.write_text(json.dumps({"label": label, "app": app, "source": str(source),
                                "recorded": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "stats": st}, indent=2), encoding="utf-8")
    return path


def sessions() -> list[dict]:
    out = []
    for p in sorted(bench_dir().glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d["file"] = str(p)
            out.append(d)
        except (OSError, ValueError):
            continue
    return out


def analyze(csv_path: str, label: str = "imported", process: str | None = None) -> dict:
    app, ft = read_frametimes(csv_path, process)
    st = stats(ft)
    path = save_session(label, st, app, csv_path)
    return {"app": app, "stats": st, "file": str(path)}


METRICS = ("avg_fps", "p1_low_fps", "p01_low_fps", "frametime_stdev_ms", "stutters")
LOWER_IS_BETTER = {"frametime_stdev_ms", "stutters"}


def compare(label_a: str, label_b: str) -> dict:
    """Averages every session with each label and returns per-metric deltas."""
    groups = {label_a: [], label_b: []}
    for s in sessions():
        if s["label"] in groups:
            groups[s["label"]].append(s["stats"])
    for lab, runs in groups.items():
        if not runs:
            raise ValueError(f"no sessions labelled '{lab}'")
    rows = []
    for m in METRICS:
        a = statistics.mean(r[m] for r in groups[label_a])
        b = statistics.mean(r[m] for r in groups[label_b])
        spread_a = (statistics.pstdev(r[m] for r in groups[label_a]) / a * 100) if a else 0
        delta = ((b - a) / a * 100) if a else 0.0
        better = (delta < 0) if m in LOWER_IS_BETTER else (delta > 0)
        rows.append({"metric": m, "a": a, "b": b, "delta_pct": delta,
                     "better": better, "noise_pct": spread_a})
    return {"a": label_a, "b": label_b, "runs_a": len(groups[label_a]),
            "runs_b": len(groups[label_b]), "rows": rows}


# ------------------------------------------------------------------ capture

def record(process: str, seconds: int, label: str, presentmon: str | None = None,
           delay: int = 0) -> dict:
    """Captures `seconds` of frames from a running game with PresentMon 2.x.
    Needs admin (or membership of 'Performance Log Users')."""
    exe = presentmon or find_presentmon()
    if not exe:
        raise FileNotFoundError(
            "PresentMon not found. Download PresentMon from "
            "https://github.com/GameTechDev/PresentMon/releases and put the .exe in "
            f"{data_dir() / 'tools'} or set OPENTWEAKS_PRESENTMON.")
    out_csv = bench_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}_{label}.csv"
    args = [exe, "--process_name", process, "--output_file", str(out_csv),
            "--timed", str(seconds), "--terminate_after_timed",
            "--stop_existing_session", "--v1_metrics", "--no_console_stats"]
    if delay:
        args += ["--delay", str(delay)]
    proc = subprocess.run(args, capture_output=True, text=True, errors="replace",
                          timeout=seconds + delay + 60, creationflags=0x08000000)
    if not out_csv.exists():
        raise RuntimeError("PresentMon wrote no capture. Is the game running and "
                           f"named {process}? Output: {(proc.stderr or proc.stdout).strip()[:400]}")
    return analyze(str(out_csv), label, process)
