#!/usr/bin/env python3
"""Previews of the boot animation as the panel shows it (landscape), made
from the stored JPEGs (so JPEG artefacts are in them too):
    python3 tools/boot_previews.py [FRAMES_DIR] [OUT_DIR]
writes contact.png (all frames, numbered), preview.gif (13 frames/s,
looping) and before.png (an original Pellcorp frame, for comparison)."""
import glob
import os
import sys

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "boot/part0")
out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "screens/boot")
os.makedirs(out, exist_ok=True)


def landscape(path):
    # stored portrait like the originals; rotate(90) is how the panel shows it
    with Image.open(path) as im:
        return im.convert("RGB").rotate(90, expand=True)


files = sorted(glob.glob(os.path.join(src, "pic_*.jpg")))
frames = [landscape(f) for f in files]

# contact sheet
cols, tw, th, pad, lab = 5, 320, 192, 10, 20
rows = (len(frames) + cols - 1) // cols
try:
    font = ImageFont.truetype("DejaVuSans.ttf", 14)
except OSError:
    font = ImageFont.load_default()
sheet = Image.new("RGB", (pad + cols * (tw + pad), pad + rows * (th + lab + pad)), (40, 44, 52))
d = ImageDraw.Draw(sheet)
for i, im in enumerate(frames):
    x = pad + (i % cols) * (tw + pad)
    y = pad + (i // cols) * (th + lab + pad)
    d.text((x, y + 2), "%s  (%.2f s)" % (os.path.basename(files[i]), i / 13.0), fill=(220, 220, 220), font=font)
    sheet.paste(im.resize((tw, th), Image.LANCZOS), (x, y + lab))
sheet.save(os.path.join(out, "contact.png"))

# GIF at 13 frames/s: GIF counts in 1/100 s, so mix 80 and 70 ms frames to
# the same 3.46 s loop
n = len(frames)
total_cs = round(n * 100 / 13.0)
long_n = total_cs - 7 * n
durs = [80 if (i * long_n) // n != ((i + 1) * long_n) // n else 70 for i in range(n)]
# one palette for all frames (from a strip of the busiest ones), so the
# unchanged parts of the picture keep exactly their colours between frames
busy = [frames[i] for i in range(0, n, max(1, n // 9))]
strip = Image.new("RGB", (frames[0].width, frames[0].height * len(busy)))
for k, im in enumerate(busy):
    strip.paste(im, (0, k * frames[0].height))
palette = strip.quantize(colors=255, method=Image.MEDIANCUT)
pal = [im.quantize(palette=palette, dither=Image.FLOYDSTEINBERG) for im in frames]
pal[0].save(os.path.join(out, "preview.gif"), save_all=True, append_images=pal[1:],
            duration=durs, loop=0, optimize=False, disposal=1)

orig = os.path.join(ROOT, "printer-ro/boot-display/part0/pic_020.jpg")
if os.path.exists(orig):
    landscape(orig).save(os.path.join(out, "before.png"))
print("%d frames -> %s (contact.png, preview.gif %d ms, before.png)" % (n, out, sum(durs)))
