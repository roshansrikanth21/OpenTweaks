"""Writes docs/TWEAKS.md from the catalog: python tools/catalog_doc.py"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from opentweaks import engine  # noqa: E402

RESTART = {"none": "–", "reboot": "restart", "logoff": "sign out"}


def main():
    tweaks = engine.load_catalog()
    out = ["# Tweak catalog", "",
           "Every tweak OpenTweaks ships, generated from `opentweaks/catalog/` by `tools/catalog_doc.py`.",
           "**Risk** is how likely it is to cause a problem. **Evidence** is how well its effect is "
           "documented or measured: `proven`, `situational` (helps on some PCs) or `weak` "
           "(popular, rarely measurable).", ""]
    cat = None
    for t in tweaks:
        if t.category != cat:
            cat = t.category
            out += ["", f"## {cat}", "",
                    "| Tweak | Risk | Impact | Evidence | Restart | In presets |",
                    "|---|---|---|---|---|---|"]
        desc = t.description.replace("|", "\\|")
        out.append(f"| **{t.name}**<br>{desc} | {t.risk} | {t.impact} | {t.evidence} | "
                   f"{RESTART[t.restart]} | {'no' if t.default_off_reason else 'not on laptops' if t.laptop_off_reason else 'yes'} |")
    (ROOT / "docs" / "TWEAKS.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrote docs/TWEAKS.md ({len(tweaks)} tweaks)")


if __name__ == "__main__":
    main()
