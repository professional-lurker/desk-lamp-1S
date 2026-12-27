"""Puts the pictures into ../icon.ico.   python make.py DIR

DIR holds 16.png, 20.png ... 256.png, drawn with any SVG program: small.svg up to 40 pixels, large.svg above."""
import struct
import sys
from pathlib import Path

SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
pictures = [(Path(sys.argv[1]) / f"{n}.png").read_bytes() for n in SIZES]
head, at = struct.pack("<HHH", 0, 1, len(SIZES)), 6 + 16 * len(SIZES)
for n, p in zip(SIZES, pictures):
    head += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(p), at)
    at += len(p)
Path(__file__).resolve().parent.with_name("icon.ico").write_bytes(head + b"".join(pictures))
