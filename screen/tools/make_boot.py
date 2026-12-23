#!/usr/bin/env python3
"""The K1's boot animation: boot/part0/pic_000.jpg .. pic_044.jpg.

    python3 tools/make_boot.py [OUT_DIR] [--quality Q] [--preview DIR]

What the K1 plays (printer-ro/boot-display/boot_display.c, read off the
printer): /usr/bin/boot_display shows every regular file of
/etc/boot-display/part0/ (-> /usr/data/boot-display/part0) in alphabetical
order through the hardware JPEG decoder at 480x800, 13 frames/s, and loops
the last part until GrumpyScreen's start kills it. So: 45 frames that loop
seamlessly (3.5 s), cut at any frame.

Design (800x480, then stored like the originals: portrait, turned 90 degrees
clockwise, which PIL's rotate(90, expand=True) undoes): "K1 Max" over a
thin print plate on the screen's dark background; a cyan LiDAR line sweeps
across, lights the letters as it passes and leaves a row of scan points on
the plate that fade out. Calm frames before and after the sweep are the
same picture, so the loop has no seam.

Format as the originals: baseline JFIF, 4:2:0, standard Huffman tables, no
progressive / optimise / restart markers / EXIF. The quality is chosen so
the 45 frames together are about as large as the originals (834 523 bytes).
Needs numpy and Pillow (on the PC, not on the printer)."""
import argparse
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT = os.path.join(ROOT, "src/lvgl/scripts/built_in_font/Montserrat-Medium.ttf")

W, H = 800, 480            # designed landscape, as the panel is seen
FRAMES = 45
FPS = 13
SWEEP = (6, 30)            # frames of the sweep: [start, end)

BG = (0x0A, 0x0E, 0x14)
SURFACE = (0x16, 0x1C, 0x24)
DIVIDER = (0x2A, 0x34, 0x41)
TEXT = (0xFF, 0xFF, 0xFF)
TEXT_DIM = (0x9A, 0xA5, 0xB1)
ACCENT = (0xFF, 0xB3, 0x00)
INFO = (0x29, 0xB6, 0xF6)
LASER_CORE = (0xE6, 0xF7, 0xFF)

TITLE_SIZE = 112
PLATE_Y = 318              # the plate's top edge
PLATE_X = (176, 624)
LINE_TOP = 104             # the laser line runs from here down to the plate
DOT_STEP = 14              # scan point spacing on the plate
DOT_DECAY = 0.72           # a point keeps this much of its light per frame


def font(size):
    return ImageFont.truetype(FONT, size)


SWEEP_X = (118, 682)        # the line travels from just left to just right of the plate


def ease(t):
    """ease in-out (sine): slow at the ends, never faster than ~40 px/frame"""
    return 0.5 - 0.5 * math.cos(math.pi * t)


def laser_x(f):
    """x of the laser line in frame f, None outside the sweep"""
    a, b = SWEEP
    if not a <= f < b:
        return None
    t = (f - a) / float(b - a - 1)
    return SWEEP_X[0] + ease(t) * (SWEEP_X[1] - SWEEP_X[0])


def laser_alpha(f):
    """the line fades in over its first 3 frames and out over its last 3"""
    a, b = SWEEP
    return max(0.0, min(1.0, (f - a + 1) / 3.0, (b - f) / 3.0))


def base():
    """the calm picture: float RGB array, and the title's coverage mask"""
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    # a soft lift towards the middle, so the black is not flat
    r = np.sqrt(((xx - W / 2) / (W * 0.62)) ** 2 + ((yy - H * 0.46) / (H * 0.62)) ** 2)
    lift = np.clip(1.0 - r, 0, 1) ** 1.6
    img = np.empty((H, W, 3), np.float32)
    for c in range(3):
        img[..., c] = BG[c] + lift * (SURFACE[c] - BG[c]) * 0.9
    # fixed fine grain against banding (the same in every frame: calm frames
    # stay identical)
    rng = np.random.default_rng(20261223)
    img += rng.normal(0, 0.9, (H, W, 1)).astype(np.float32)

    # title: "K1" white, "Max" amber, one line, centred
    f = font(TITLE_SIZE)
    words = [("K1", TEXT), ("Max", ACCENT)]
    gap = int(TITLE_SIZE * 0.28)
    widths = [f.getbbox(w)[2] - f.getbbox(w)[0] for w, _ in words]
    total = sum(widths) + gap
    x = (W - total) // 2
    asc = f.getbbox("K1Max")
    y = PLATE_Y - 46 - asc[3]
    mask = Image.new("L", (W, H), 0)
    colour = Image.new("RGB", (W, H), (0, 0, 0))
    md, cd = ImageDraw.Draw(mask), ImageDraw.Draw(colour)
    for (w, c), wd in zip(words, widths):
        ox = x - f.getbbox(w)[0]
        md.text((ox, y), w, font=f, fill=255, stroke_width=1, stroke_fill=255)
        cd.text((ox, y), w, font=f, fill=c, stroke_width=1, stroke_fill=c)
        x += wd + gap
    m = np.asarray(mask, np.float32)[..., None] / 255.0
    col = np.asarray(colour, np.float32)
    # colour image is dark at the antialiased edges: divide out the coverage
    col = np.where(m > 0.02, col / np.maximum(m, 1e-3), 0)
    img = img * (1 - m) + np.clip(col, 0, 255) * m

    # the plate: a thin surface bar with a divider edge
    p = Image.new("L", (W, H), 0)
    pd = ImageDraw.Draw(p)
    pd.rounded_rectangle((PLATE_X[0], PLATE_Y, PLATE_X[1], PLATE_Y + 10), radius=5, fill=255)
    pm = np.asarray(p, np.float32)[..., None] / 255.0
    img = img * (1 - pm) + np.array(SURFACE, np.float32) * pm
    e = Image.new("L", (W, H), 0)
    ImageDraw.Draw(e).line((PLATE_X[0] + 5, PLATE_Y, PLATE_X[1] - 5, PLATE_Y), fill=255, width=2)
    em = np.asarray(e, np.float32)[..., None] / 255.0
    img = img * (1 - em) + np.array(DIVIDER, np.float32) * em

    # caption
    c = Image.new("L", (W, H), 0)
    cf = font(17)
    text = "S T A R T I N G   U P"
    bb = cf.getbbox(text)
    ImageDraw.Draw(c).text(((W - (bb[2] - bb[0])) // 2 - bb[0], PLATE_Y + 44), text, font=cf, fill=255)
    cm = np.asarray(c, np.float32)[..., None] / 255.0 * 0.85
    img = img * (1 - cm) + np.array(TEXT_DIM, np.float32) * cm
    return img, m[..., 0]


def dots():
    xs = np.arange(PLATE_X[0] + 12, PLATE_X[1] - 11, DOT_STEP, dtype=np.float32)
    return xs


def frame(f, calm, title_mask, dot_xs):
    img = calm.copy()
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)

    # scan points: lit in the frame the line passes them, then
    # DOT_DECAY ** (frames since) of that light
    lit_at = np.full(len(dot_xs), -1, np.int32)
    for g in range(SWEEP[0], SWEEP[1]):
        lx = laser_x(g)
        prev = laser_x(g - 1) if g > SWEEP[0] else -1e9
        hit = (dot_xs > prev) & (dot_xs <= lx)
        lit_at = np.where(hit & (lit_at < 0), g, lit_at)
    age = f - lit_at
    light = np.where((lit_at >= 0) & (age >= 0), DOT_DECAY ** np.maximum(age, 0), 0.0)
    light = np.where(light < 0.02, 0.0, light)
    py = PLATE_Y + 5
    for x, l in zip(dot_xs, light):
        if l <= 0:
            continue
        d2 = (xx - x) ** 2 + (yy - py) ** 2
        g = np.exp(-d2 / (2 * 2.2 ** 2)) * l + np.exp(-d2 / (2 * 7.0 ** 2)) * 0.35 * l
        img += g[..., None] * np.array(INFO, np.float32) * 1.1

    lx = laser_x(f)
    if lx is not None:
        a = laser_alpha(f)
        # vertical extent: from LINE_TOP to the plate, soft ends
        vt = np.clip((yy - LINE_TOP) / 26.0, 0, 1) * np.clip((PLATE_Y + 6 - yy) / 3.0, 0, 1)
        dx = xx - lx
        prev = laser_x(f - 1) if f > SWEEP[0] else lx - 1
        direction = 1.0 if lx >= prev else -1.0
        behind = np.clip(-dx * direction, 0, None)
        core = np.exp(-(dx ** 2) / (2 * 1.1 ** 2))
        glow = np.exp(-(dx ** 2) / (2 * 6.0 ** 2)) * 0.55
        halo = np.exp(-(dx ** 2) / (2 * 30.0 ** 2)) * 0.10
        # motion trail behind the line (13 fps: hides the step between frames)
        trail = np.where(dx * direction < 0, np.exp(-behind / 34.0) * 0.22, 0)
        field = (glow + halo + trail) * vt * a
        img += field[..., None] * np.array(INFO, np.float32)
        img = img * (1 - (core * vt * a)[..., None]) + np.array(LASER_CORE, np.float32) * (core * vt * a)[..., None]
        # letters light up where the line is on them and just behind it
        lit = np.exp(-(dx ** 2) / (2 * 5.0 ** 2)) + np.where(dx * direction < 0, np.exp(-behind / 22.0), 0) * 0.8
        lit = np.clip(lit, 0, 1) * title_mask * a
        tint = np.array((0x9E, 0xE3, 0xFF), np.float32)
        img = img * (1 - 0.75 * lit[..., None]) + tint * (0.75 * lit[..., None])
        # where the line meets the plate: a bright spot
        d2 = (xx - lx) ** 2 + (yy - (PLATE_Y + 3)) ** 2
        spot = (np.exp(-d2 / (2 * 2.5 ** 2)) + 0.45 * np.exp(-d2 / (2 * 10.0 ** 2))) * a
        img = img * (1 - np.clip(spot, 0, 1)[..., None] * 0.6) + np.array(LASER_CORE, np.float32) * (np.clip(spot, 0, 1)[..., None] * 0.6)
        img += (0.5 * np.exp(-d2 / (2 * 24.0 ** 2)) * a)[..., None] * np.array(INFO, np.float32) * 0.6
    return Image.fromarray(np.clip(img + 0.5, 0, 255).astype(np.uint8), "RGB")


def structure(path):
    """the JPEG's segments up to the scan: [(name, length)], SOF0 size and
    sampling; what the K1's hardware decoder sees"""
    import struct
    d = open(path, "rb").read()
    assert d[:2] == b"\xff\xd8", "no SOI"
    names = {0xE0: "APP0", 0xE1: "APP1", 0xDB: "DQT", 0xC0: "SOF0", 0xC2: "SOF2",
             0xC4: "DHT", 0xDA: "SOS", 0xDD: "DRI", 0xFE: "COM"}
    i, segs, sof = 2, [], None
    while i < len(d):
        m = d[i + 1]
        n = struct.unpack(">H", d[i + 2:i + 4])[0]
        seg = d[i + 4:i + 2 + n]
        segs.append((names.get(m, hex(m)), n))
        if m == 0xC0:
            h, w, nc = struct.unpack(">HHB", seg[1:6])
            sof = (w, h, [(seg[6 + 3 * k], seg[7 + 3 * k] >> 4, seg[7 + 3 * k] & 15)
                          for k in range(nc)])
        if m == 0xDA:
            break
        i += 2 + n
    return segs, sof


def to_panel(landscape):
    """landscape (as seen) -> portrait as stored, like the original frames"""
    return landscape.rotate(-90, expand=True)


def save_jpeg(img, path, quality):
    img.save(path, "JPEG", quality=quality, subsampling=2, optimize=False,
             progressive=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default=os.path.join(ROOT, "boot/part0"))
    ap.add_argument("--quality", type=int, default=0, help="0 = fit the originals' total size")
    ap.add_argument("--target", type=int, default=834523, help="bytes for all frames (the originals')")
    ap.add_argument("--preview", help="also write landscape PNGs here")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    calm, tmask = base()
    xs = dots()
    land = [frame(f, calm, tmask, xs) for f in range(FRAMES)]
    portrait = [to_panel(im) for im in land]

    def total(q):
        import io
        n = 0
        for im in portrait:
            b = io.BytesIO()
            save_jpeg(im, b, q)
            n += b.tell()
        return n

    q = a.quality
    if q == 0:  # the highest quality whose total stays within the target
        q = 60
        for cand in range(95, 59, -1):
            if total(cand) <= a.target:
                q = cand
                break
    for old in os.listdir(a.out):
        if old.startswith("pic_") and old.endswith(".jpg"):
            os.remove(os.path.join(a.out, old))
    for i, im in enumerate(portrait):
        save_jpeg(im, os.path.join(a.out, "pic_%03d.jpg" % i), q)
    if a.preview:
        os.makedirs(a.preview, exist_ok=True)
        for i, im in enumerate(land):
            im.save(os.path.join(a.preview, "f%03d.png" % i))
    ref = structure(os.path.join(ROOT, "printer-ro/boot-display/part0/pic_000.jpg"))
    for i in range(FRAMES):
        p = os.path.join(a.out, "pic_%03d.jpg" % i)
        got = structure(p)
        if got != ref:
            sys.exit("%s: JPEG structure %s differs from the originals' %s" % (p, got, ref))
        with Image.open(p) as im:
            if im.size != (480, 800) or im.mode != "RGB" or im.info.get("progressive"):
                sys.exit("%s: %s %s, not 480x800 baseline RGB" % (p, im.size, im.mode))
            im.load()
    print("structure: as the originals (%s; %dx%d, sampling %s)"
          % (" ".join("%s/%d" % sg for sg in ref[0]), ref[1][0], ref[1][1], ref[1][2]))
    sizes = [os.path.getsize(os.path.join(a.out, "pic_%03d.jpg" % i)) for i in range(FRAMES)]
    print("quality %d: %d frames, %d..%d bytes, total %d (target %d)"
          % (q, FRAMES, min(sizes), max(sizes), sum(sizes), a.target))


if __name__ == "__main__":
    sys.exit(main())
