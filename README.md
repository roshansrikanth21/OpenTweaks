<p align="center">
  <img src="opentweaks/assets/logo_lg@2x.png" width="96" alt="OpenTweaks logo">
</p>

<h1 align="center">OpenTweaks</h1>

<p align="center">
  <b>A free, open-source Windows tweaker for games: every change can be undone, every tweak is rated honestly, and a built-in benchmark shows whether it did anything.</b>
</p>

<p align="center">
  <img alt="Windows 10 / 11" src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows&logoColor=white">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white">
  <img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-3ecf8e">
  <img alt="33 tweaks" src="https://img.shields.io/badge/tweaks-33-5b8cff">
</p>

<p align="center">
  <img src="docs/tweaks.png" alt="The Tweaks page: a list of tweaks with on/off switches, risk and evidence labels, and a detail panel" width="900">
</p>

Paid "FPS tweakers" charge around $15 a month for a few hundred registry edits, and almost all of
those are documented Windows settings. OpenTweaks applies the ones that matter, says plainly how
much each one is likely to help, and lets you measure the result yourself.

## Features

| | |
|---|---|
| **33 tweaks in 7 categories** | Gaming, power, input, network, background apps, visual effects, and security trade-offs. [Full list](docs/TWEAKS.md). |
| **Honest ratings** | Each tweak shows its risk (low / medium / high), likely impact, and evidence: `proven`, `situational`, or `weak` (popular, but benchmarks rarely show a difference). |
| **Undo** | The original value is saved before each change, in `%ProgramData%\OpenTweaks\state.json`, so the backup survives restarts. **Undo all** puts every value back and removes registry keys OpenTweaks created. |
| **Read-back** | Every switch shows the real state of your PC, including settings that were already on before OpenTweaks. `status` tells you if Windows Update reset something. |
| **Benchmark** | Records frame times with [PresentMon](https://github.com/GameTechDev/PresentMon). Reports average FPS, 1% and 0.1% lows, frame-time spread and stutters, compares *before* against *after*, and tells you when a difference is just run-to-run noise. It also imports PresentMon and CapFrameX CSVs. |
| **Timer resolution** | Measures how long `Sleep(1)` really takes and can hold 0.5 ms. Paid tools sell this as an "input delay reducer". |
| **Game booster** | When a game starts, it pauses or politely closes the apps you choose, then brings them back when the game exits. If OpenTweaks is killed meanwhile, Windows 11 resumes them right away, and on Windows 10 the next start does. Launchers, anti-cheat and Windows itself are never touched. |
| **Presets** | *Safe* (low risk only) and *balanced* (low + medium). On a laptop, tweaks that cost battery life are left out. High-risk tweaks, and tweaks with mixed results, are never in a preset and ask before they apply. |
| **Sandbox mode** | Set `OPENTWEAKS_SANDBOX=1` to send every change to a throwaway registry key instead of Windows. |

OpenTweaks changes no game files and injects nothing into games.

<table>
  <tr>
    <td><img src="docs/benchmark.png" alt="Benchmark page comparing before and after runs"></td>
    <td><img src="docs/timer.png" alt="Timer resolution page"></td>
  </tr>
  <tr>
    <td><img src="docs/booster.png" alt="Game booster page"></td>
    <td><img src="docs/about.png" alt="About page"></td>
  </tr>
</table>

## Download

Get **OpenTweaks.exe** from the [latest release](https://github.com/roshansrikanth21/OpenTweaks/releases/latest).
It's a single file with nothing to install, and it asks for administrator rights when it starts.

The exe isn't code-signed, so Windows SmartScreen may say it "protected your PC" the first time.
Click **More info → Run anyway**, or build it yourself from source (see [Build](#build)).
Each release lists the file's SHA-256 so you can check your download:

```powershell
Get-FileHash .\OpenTweaks.exe -Algorithm SHA256
```

## Run from source

You need Windows 10 or 11 and [Python 3.10+](https://www.python.org/downloads/).

```powershell
git clone https://github.com/roshansrikanth21/OpenTweaks.git
cd OpenTweaks
pip install psutil
python -m opentweaks
```

Most tweaks change machine-wide settings, so the window offers to restart itself as administrator.
Before your first change, press **Restore point** to create a System Restore point.

### Command line

```powershell
python -m opentweaks list -v                     # every tweak, its state and what it changes
python -m opentweaks apply --preset safe --restore-point
python -m opentweaks apply hags-on game-dvr-off
python -m opentweaks status                      # what we changed, and what Windows reset
python -m opentweaks import-undo <folder>        # add your own undo backups from an older data folder
python -m opentweaks revert --all
python -m opentweaks timer --hold 0.5
python -m opentweaks bench record FortniteClient-Win64-Shipping.exe --seconds 60 --label before
python -m opentweaks bench compare before after
python -m opentweaks boost --mode suspend
```

### Try it without touching Windows

```powershell
$env:OPENTWEAKS_SANDBOX = "1"
python -m opentweaks
```

Every registry, service and power-plan change then goes to `HKCU\Software\OpenTweaksSandbox`, and
the booster only says what it would pause or close.

## How to test a tweak properly

1. Play the same scene or replay for 60 seconds and record a `before` run, three times.
2. Apply the tweak, and restart if it says so.
3. Record `after` three times, then compare `before` with `after`.
4. If the change is smaller than the run-to-run spread it reports, the tweak did nothing on your PC. Undo it.

PresentMon isn't bundled. Download it free from
[GameTechDev/PresentMon](https://github.com/GameTechDev/PresentMon/releases) (Intel, MIT licence)
and choose it on the Benchmark page (or pass `--presentmon <path>` to `bench record`). OpenTweaks
keeps its own copy in its data folder and only ever runs that copy.

## Build

```powershell
pip install psutil pyinstaller
.\build.cmd        # runs the tests, then builds dist\OpenTweaks.exe
```

The exe is a single file that asks for administrator rights when it starts.

## Adding a tweak

Tweaks are JSON files in [`opentweaks/catalog/`](opentweaks/catalog). For example:

```json
{
  "id": "game-dvr-off",
  "name": "Background recording off",
  "description": "What it changes, in plain words.",
  "risk": "low", "impact": "medium", "evidence": "proven",
  "restart": "none",
  "notes": "Anything a user should know.",
  "actions": [
    {"type": "registry", "hive": "HKCU", "path": "System\\GameConfigStore",
     "values": {"GameDVR_Enabled": ["dword", 0]}},
    {"type": "service", "service": "DiagTrack", "start": "disabled"},
    {"type": "powerplan", "plan": "high"}
  ]
}
```

- A `*` in a registry path applies the change to every existing subkey at that level, for example every network adapter.
- `null` as a value deletes it.
- `{"type": "registry_kv", ..., "name": "Value", "key": "A", "value": "1"}` sets one pair inside a `A=1;B=2;` string and keeps the rest.
- Tweaks with `"risk": "high"` must have a `default_off_reason`.
- `laptop_off_reason` leaves a tweak out of the sets on laptops.
- To drop an action from a released tweak, mark it `"retired": true` instead of deleting it, so older backups can still be undone.

Run the tests with `python -m unittest discover -s tests`. They apply every tweak in the sandbox
and check that undo leaves the registry exactly as it was. Then regenerate the list with
`python tools/catalog_doc.py`.

## Project layout

```
opentweaks/
  catalog/      tweak definitions (JSON)
  assets/       icon and switch images (drawn by tools/make_assets.py)
  engine.py     apply / undo / status, saved state, presets
  actions.py    registry, service and power-plan actions
  reg.py        registry access and the sandbox redirect
  secure.py     admin-only data folder, full paths for Windows' own tools
  bench.py      PresentMon capture and frame-time statistics
  timer.py      timer resolution query, hold and Sleep(1) measurement
  instance.py   one copy at a time
  booster.py    pause or close apps while a game runs
  gui.py        the window
  cli.py        the command line
tests/          sandboxed tests
```

## Disclaimer

OpenTweaks changes Windows settings. Every change can be undone, and the high-risk ones ask first,
but you use it at your own risk. Create a restore point before applying a set.

## Licence

[MIT](LICENSE)
