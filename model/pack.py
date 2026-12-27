"""Turns the renders into scene.json, the picture data the app loads.   python pack.py RENDER_DIR"""
import base64
import io
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

src, out = Path(sys.argv[1]), Path(__file__).resolve().parent.parent / "scene.json"
GAIN = {"room": 1.6, "led": 1.2}
rng = np.random.default_rng(1)


def encode(a, quality=93):
    """Square roots keep the dark tones; a trace of noise hides steps between shades."""
    v = np.sqrt(np.clip(a, 0, 1)) * 255 + rng.uniform(-.5, .5, a.shape[:2] + (1,))
    f = io.BytesIO()
    Image.fromarray(np.clip(v + .5, 0, 255).astype("uint8")).save(f, "JPEG", quality=quality, subsampling=0, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(f.getvalue()).decode()


load = lambda n: np.load(src / f"{n}.npy")
images = {p + k.capitalize(): encode(load(f"{p}_{k}") / GAIN[k]) for p in ("wide", "near") for k in GAIN}
mask = np.clip(load("near_glow").mean(2), 0, 1)
bloom = np.zeros_like(mask)
for r, amount in ((8, .5), (26, .35), (70, .3)):                      # the soft halo a bright strip has to the eye
    im = Image.fromarray(mask).convert("F").resize((mask.shape[1] // 4, mask.shape[0] // 4), Image.BOX)
    b = np.asarray(im)
    k = np.exp(-.5 * (np.arange(-60, 61) / (r / 4 * mask.shape[1] / 1160)) ** 2)
    k /= k.sum()
    b = np.apply_along_axis(lambda x: np.convolve(np.pad(x, 60), k, "valid"), 0, b)
    b = np.apply_along_axis(lambda x: np.convolve(np.pad(x, 60), k, "valid"), 1, b)
    bloom += amount * np.asarray(Image.fromarray(b.astype("f")).resize(mask.shape[::-1], Image.BICUBIC))
images["nearGlow"] = encode(np.dstack([mask, bloom, np.zeros_like(mask)]), 88)
strip = {k: [round(float(v), 4) for v in load(f"wide_{k}")[235:275, 200:480].mean((0, 1))] for k in GAIN}   # wall just above the lamp
out.write_text(json.dumps({"wide": [-1.2, 1.4, -.25, 1.55], "near": [-.15, .43, -.075, .515], "gain": [GAIN["room"], GAIN["led"]], "wall": strip, "images": images}), encoding="utf-8")
print("mask max", mask.max().round(2), "bloom max", bloom.max().round(2), "wall", strip, {k: len(v) // 1024 for k, v in images.items()}, "total KB", out.stat().st_size // 1024)
