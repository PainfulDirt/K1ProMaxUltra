#!/usr/bin/env python3
"""Contact sheet: contact.py OUT.png TITLE dir1 [dir2 ...] (labels = file names)."""
import os, sys
from PIL import Image, ImageDraw, ImageFont

out, title, dirs = sys.argv[1], sys.argv[2], sys.argv[3:]
cols, tw, th = 4, 400, 240
items = []
for d in dirs:
    for f in sorted(os.listdir(d)):
        if f.endswith(".png"):
            items.append((os.path.basename(d.rstrip("/")) + "/" + f[:-4], os.path.join(d, f)))
rows = (len(items) + cols - 1) // cols
pad, lab = 12, 22
W = cols * (tw + pad) + pad
H = 50 + rows * (th + lab + pad) + pad
sheet = Image.new("RGB", (W, H), (20, 24, 30))
dr = ImageDraw.Draw(sheet)
try:
    font = ImageFont.truetype("DejaVuSans.ttf", 15)
    tfont = ImageFont.truetype("DejaVuSans-Bold.ttf", 22)
except OSError:
    font = tfont = ImageFont.load_default()
dr.text((pad, 12), title, fill=(255, 179, 0), font=tfont)
for i, (name, path) in enumerate(items):
    r, c = divmod(i, cols)
    x, y = pad + c * (tw + pad), 50 + r * (th + lab + pad)
    im = Image.open(path).convert("RGB").resize((tw, th), Image.LANCZOS)
    sheet.paste(im, (x, y + lab))
    dr.text((x, y + 2), name, fill=(220, 220, 220), font=font)
sheet.save(out)
print(out, len(items), "screens")
