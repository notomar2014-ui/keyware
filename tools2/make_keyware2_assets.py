"""Generate Keyware 2's binary logo assets in CI.

The snapshot push that lands keyware2/ is UTF-8 only, so logo.png,
logo-dark.png and keyware.ico cannot ride in it. They are derived here
from the v1 logo already in the repo (ui/assets/keyware_256.png),
converted to pure greyscale (Keyware 2 is black & white only), with
logo-dark.png inverted. Deterministic; safe to re-run.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "ui" / "assets" / "keyware_256.png"
OUT = ROOT / "keyware2" / "ui" / "assets"


def main() -> int:
    if not SRC.exists():
        raise SystemExit(f"missing {SRC} (v1 logo expected in repo)")
    base = Image.open(SRC).convert("RGBA")
    if base.size != (256, 256):
        base = base.resize((256, 256), Image.LANCZOS)
    grey = ImageOps.grayscale(base.convert("RGB")).convert("RGBA")
    grey.putalpha(base.getchannel("A"))
    OUT.mkdir(parents=True, exist_ok=True)
    grey.save(OUT / "logo.png")
    dark_rgb = ImageOps.invert(grey.convert("RGB")).convert("RGBA")
    dark_rgb.putalpha(base.getchannel("A"))
    dark_rgb.save(OUT / "logo-dark.png")
    grey.save(
        OUT / "keyware.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    for name in ("logo.png", "logo-dark.png", "keyware.ico"):
        print(f"wrote {OUT / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
