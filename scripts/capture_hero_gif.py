"""Rebuild docs/pixel-loop.gif from the interactive three.js hero.

The hero (docs/hero/index.html) is a deterministic 8-second timeline:
window.tick(t) renders any phase t in [0,1). This script freezes 48 phases
via ?t=, captures the canvas at the 480x270 mosaic source resolution, and
assembles the 960x540 nearest-neighbour-upscaled GIF the README embeds.

Usage (from the repository root, with the dev extras installed):
    python scripts/capture_hero_gif.py [--frames 48] [--out docs/pixel-loop.gif]

Prereqs: pip install playwright pillow && playwright install chromium
"""

from __future__ import annotations

import argparse
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "docs" / "hero" / "index.html"
BASE_W, BASE_H = 480, 270          # mosaic source resolution (matches hero)
SCALE = 2                          # README GIF is 960x540
FRAME_MS = 160                     # 48 frames x 160ms ~= the 8s live loop


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--frames", type=int, default=48)
    ap.add_argument("--out", default=str(ROOT / "docs" / "pixel-loop.gif"))
    args = ap.parse_args()

    from PIL import Image
    from playwright.sync_api import sync_playwright

    frames: list[Image.Image] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-gl=swiftshader"])
        page = browser.new_page(viewport={"width": BASE_W, "height": BASE_H})
        for i in range(args.frames):
            t = i / args.frames
            page.goto(HERO.as_uri() + f"?clean&t={t:.6f}", wait_until="load")
            page.wait_for_function("window.__ready === true", timeout=15000)
            png = page.locator("canvas").screenshot(type="png")
            im = Image.open(io.BytesIO(png)).convert("RGB")
            if im.size != (BASE_W, BASE_H):
                im = im.resize((BASE_W, BASE_H), Image.NEAREST)
            frames.append(im.resize((BASE_W * SCALE, BASE_H * SCALE),
                                    Image.NEAREST))
        browser.close()

    # adaptive palette per frame keeps the flat mosaic tones exact
    quant = [f.quantize(colors=64, method=Image.MEDIANCUT, dither=Image.NONE)
             for f in frames]
    out = Path(args.out)
    quant[0].save(out, save_all=True, append_images=quant[1:],
                  duration=FRAME_MS, loop=0, disposal=1, optimize=True)
    print(f"wrote {out} ({out.stat().st_size / 1024:.0f} KB, "
          f"{len(frames)} frames, {BASE_W * SCALE}x{BASE_H * SCALE})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())