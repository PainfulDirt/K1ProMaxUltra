#!/usr/bin/env python3
"""Before/after contact sheet: contact_pairs.py OUT.png BEFORE_DIR AFTER_DIR

States that exist in both folders (same file name) are shown as pairs,
stock left, redesign right; screens that only exist after the redesign
follow in a grid of their own."""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

out, bdir, adir = sys.argv[1:4]
before = {f for f in os.listdir(bdir) if f.endswith(".png")}
after = sorted(f for f in os.listdir(adir) if f.endswith(".png"))
pairs = sorted(f for f in after if f in before)
new = [f for f in after if f not in before]

tw, th, pad, lab = 400, 240, 12, 22
cols = 4
try:
    font = ImageFont.truetype("DejaVuSans.ttf", 15)
    tfont = ImageFont.truetype("DejaVuSans-Bold.ttf", 22)
except OSError:
    font = tfont = ImageFont.load_default()

prow = (len(pairs) + 1) // 2  # two pairs per row
nrow = (len(new) + cols - 1) // cols
W = cols * (tw + pad) + pad + pad  # extra gap between the two pairs
H = 50 + prow * (th + lab + pad) + 50 + nrow * (th + lab + pad) + pad
sheet = Image.new("RGB", (W, H), (20, 24, 30))
dr = ImageDraw.Draw(sheet)


def tile(path, x, y, name, colour=(220, 220, 220)):
    im = Image.open(path).convert("RGB").resize((tw, th), Image.LANCZOS)
    sheet.paste(im, (x, y + lab))
    dr.text((x, y + 2), name, fill=colour, font=font)


dr.text((pad, 12), "K1 Max screen: stock GrumpyScreen 12bbc11 (left) vs redesign (right), same states",
        fill=(255, 179, 0), font=tfont)
for i, f in enumerate(pairs):
    r, c = divmod(i, 2)
    x = pad + c * (2 * (tw + pad) + pad)
    y = 50 + r * (th + lab + pad)
    tile(os.path.join(bdir, f), x, y, "before  " + f[:-4], (154, 165, 177))
    tile(os.path.join(adir, f), x + tw + pad, y, "after  " + f[:-4], (255, 255, 255))
y0 = 50 + prow * (th + lab + pad) + 10
dr.text((pad, y0), "New screens and states (redesign only)", fill=(255, 179, 0), font=tfont)
for i, f in enumerate(new):
    r, c = divmod(i, cols)
    extra = pad if c >= 2 else 0
    tile(os.path.join(adir, f), pad + c * (tw + pad) + extra, y0 + 40 + r * (th + lab + pad), f[:-4])
sheet.save(out, optimize=True)
print("%s: %d pairs, %d new" % (out, len(pairs), len(new)))
