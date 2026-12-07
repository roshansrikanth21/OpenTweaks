"""Draws the app icon and the toggle-switch images into opentweaks/assets.

Run once after changing the look: python tools/make_assets.py  (needs Pillow).
The PNGs are committed, so the app itself does not need Pillow.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "opentweaks" / "assets"
SS = 4  # supersampling factor


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def hexrgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def icon(size: int) -> Image.Image:
    s = size * SS
    grad = Image.new("RGBA", (s, s))
    top, bottom = hexrgb("#5b8cff"), hexrgb("#8a5cff")
    px = grad.load()
    for y in range(s):
        for x in range(s):
            px[x, y] = lerp(top, bottom, (x + y) / (2 * s)) + (255,)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=s * 0.23, fill=255)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    # three slider tracks with knobs at different heights
    bar_w, knob_r = s * 0.075, s * 0.11
    for i, kh in enumerate((0.62, 0.36, 0.52)):
        cx = s * (0.29 + 0.21 * i)
        d.rounded_rectangle((cx - bar_w / 2, s * 0.2, cx + bar_w / 2, s * 0.8),
                            radius=bar_w / 2, fill=(255, 255, 255, 120))
        cy = s * kh
        d.ellipse((cx - knob_r, cy - knob_r, cx + knob_r, cy + knob_r), fill=(255, 255, 255, 255))
    return img.resize((size, size), Image.LANCZOS)


SWITCH = {  # track, knob, knob position (0 left, 0.5 middle, 1 right)
    "on": ("#3ecf8e", "#ffffff", 1.0),
    "off": ("#3a4250", "#c9ced8", 0.0),
    "partial": ("#f5b84a", "#ffffff", 0.5),
    "na": ("#252a33", "#4a515e", 0.0),
}


def switch(state: str, scale: float) -> Image.Image:
    w, h = round(42 * scale), round(22 * scale)
    track, knob, pos = SWITCH[state]
    W, H = w * SS, h * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, W - 1, H - 1), radius=H / 2, fill=hexrgb(track) + (255,))
    pad = H * 0.16
    r = H / 2 - pad
    cx = pad + r + (W - 2 * (pad + r)) * pos
    d.ellipse((cx - r, H / 2 - r, cx + r, H / 2 + r), fill=hexrgb(knob) + (255,))
    return img.resize((w, h), Image.LANCZOS)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    big = icon(256)
    big.save(OUT / "icon.png")
    big.save(OUT / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    icon(36).save(OUT / "logo.png")
    icon(72).save(OUT / "logo@2x.png")
    icon(84).save(OUT / "logo_lg.png")
    icon(168).save(OUT / "logo_lg@2x.png")
    for st in SWITCH:
        switch(st, 1).save(OUT / f"switch_{st}.png")
        switch(st, 2).save(OUT / f"switch_{st}@2x.png")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
