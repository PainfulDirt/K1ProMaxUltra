"""LIDAR_MICROSCOPE's picture: many close-up photos of the LiDAR module's
camera put together to one large picture of the plate or of a printed surface.
Runs in lidar_service.py on the helper, never on the printer (numpy, PIL).

One photo shows 31 x 23 mm, but the module's light is strong only in the
middle: every photo gives the CELL around the bright spot, the head steps by
one cell. Placed by the commanded positions. Scale, rotation and lens
distortion come from three photos 2.5 mm apart taken at the start of every
run: they see the same details, so how far each part of the picture moved
gives the lens (`lens`). Without enough texture NOMINAL is used.

The picture: right = printer +X, up = printer +Y, as seen from above.
"""
import math
import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np  # noqa: E402

import lidar_xycheck as xc  # noqa: E402

W, H = 1600, 1200
CELL = (12.0, 10.0)     # mm of the plate one photo contributes, at most
SPOT = (740.0, 780.0)   # row, col of the light's bright spot
BLEND = 0.3             # mm on each side of a cell that fade into the next
MAX_PHOTOS = 150        # ~5 s each
EXPOSURE = (200, 4000)
STEP = 2.5              # mm between the lens photos
PX = 0.02               # mm per pixel of the picture
MAX_PX = 30e6           # pixels; larger areas get a coarser PX
MIN_PAIRS = 24          # tiles for the lens
REACH = 16              # px; printed lines repeat every ~22
LENS_RMS = 0.025        # mm
LENS_SIDES = 0.05       # detail across / along: lines only, no lens
LENS_OFF = 0.06         # of NOMINAL: more is a wrong match, not a camera
MIN_LIGHT = 0.08        # of the bright spot: darker corners aren't lifted more


# --- the lens ----------------------------------------------------------------
def _terms(rc):
    """Polynomial terms of picture points (n, 2: row, col), without the
    constant: the photo's centre is the origin."""
    y, x = (rc[:, 0] - H / 2.0) / 800.0, (rc[:, 1] - W / 2.0) / 800.0
    return np.stack([y, x, y * y, x * y, x * x,
                     y ** 3, y * y * x, y * x * x, x ** 3], 1)


# picture +col = printer -X, +row = printer +Y (plate mm from the centre)
NOMINAL = np.zeros((9, 2))
NOMINAL[1, 0], NOMINAL[0, 1] = -800 * xc.MM_PX, 800 * xc.MM_PX


def tiles(a, b, guess, reach=REACH, step=128):
    """Matching points of two prepared photos: (points in a, points in b)."""
    t, h, w = xc.TILE, a.shape[0], a.shape[1]
    gr, gc = int(round(guess[0])), int(round(guess[1]))
    pa, pb = [], []
    for r in range(max(0, -gr), min(h, h - gr) - t + 1, step):
        for c in range(max(0, -gc), min(w, w - gc) - t + 1, step):
            dr, dc, q = xc.tile_shift(
                a[r:r + t, c:c + t],
                b[r + gr:r + gr + t, c + gc:c + gc + t], reach)
            if q >= 0.3 and max(abs(dr), abs(dc)) < reach:
                # halved, so neither photo's tile centre is favoured
                pa.append((r + t / 2.0 - dr / 2.0, c + t / 2.0 - dc / 2.0))
                pb.append((r + t / 2.0 + gr + dr / 2.0,
                           c + t / 2.0 + gc + dc / 2.0))
    return np.array(pa).reshape(-1, 2), np.array(pb).reshape(-1, 2)


def sides(p):
    """How much detail a prepared photo has along its emptier direction, 0-1
    of the other one: printed lines alone (~0) don't tell a move along them."""
    gy, gx = np.gradient(p)
    a, b, c = (float((v * w).mean()) for v, w in (
        (gy, gy), (gx, gx), (gy, gx)))
    d = math.hypot((a - b) / 2.0, c)
    return max(0.0, (a + b) / 2.0 - d) / max((a + b) / 2.0 + d, 1e-9)


def lens(photos):
    """photos: [(x, y, prepared)], the first one is the reference -> {"k":
    polynomial picture -> mm on the plate, "n": points, "rms": mm} or None
    when the plate gives too little texture."""
    x0, y0, a = photos[0]
    if sides(a) < LENS_SIDES:
        return None
    A, v = [], []
    for x, y, b in photos[1:]:
        dx, dy = x - x0, y - y0
        # the head goes +X: the picture's details go to higher columns
        m = xc.pair_shift(a, b, (-dy / xc.MM_PX, dx / xc.MM_PX), reach=REACH)
        if m is None:
            return None
        pa, pb = tiles(a, b, m["d"])
        A.append(_terms(pa) - _terms(pb))
        v.append(np.tile((dx, dy), (len(pa), 1)))
    A, v = np.concatenate(A), np.concatenate(v)
    # the cubic terms are small: held down where few tiles say anything
    hold = np.diag([0.0] * 2 + [0.02] * 3 + [0.05] * 4)
    ok = np.ones(len(A), bool)
    for _ in range(6):
        if ok.sum() < MIN_PAIRS:
            return None
        k = np.linalg.lstsq(np.r_[A[ok], hold], np.r_[v[ok], np.zeros((9, 2))],
                            rcond=None)[0]
        e = np.hypot(*(A @ k - v).T)
        ok = e < max(0.01, 3.0 * float(np.median(e[ok])))
    rms = float(np.sqrt((e[ok] ** 2).mean())) if ok.any() else 1.0
    if ok.sum() < max(MIN_PAIRS, len(ok) / 2) or rms > LENS_RMS or np.abs(
            k[:2] - NOMINAL[:2]).max() > LENS_OFF * 800 * xc.MM_PX:
        return None
    return {"k": k, "n": int(ok.sum()), "rms": rms}


def to_mm(k, rc):
    """Picture points -> mm on the plate from the photo's centre."""
    return _terms(np.asarray(rc, float).reshape(-1, 2)) @ k


def to_px(k, mm):
    """The inverse, by a few Newton steps (the lens is nearly linear)."""
    mm = np.asarray(mm, float).reshape(-1, 2)
    inv = np.linalg.inv(k[:2] / 800.0)
    rc = mm @ inv + (H / 2.0, W / 2.0)
    for _ in range(8):
        rc = rc + (mm - to_mm(k, rc)) @ inv
    return rc


# --- the plan ----------------------------------------------------------------
# the bright spot, mm from the photo's centre (a slightly turned camera moves
# it by a fraction of a mm: the cells stay where the plan puts them)
AIM = tuple(float(v) for v in to_mm(NOMINAL, SPOT)[0])


def scale(area):
    """mm per pixel for an area (x0, y0, x1, y1)."""
    return max(PX, ((area[2] - area[0]) * (area[3] - area[1])
                    / MAX_PX) ** 0.5)


def plan(area):
    """{"cell": (mm, mm), "cells": where on the plate the photos' centres go,
    in a serpentine, "lens": the three for the lens}."""
    x0, y0, x1, y1 = (float(v) for v in area)
    if not (x1 - x0 >= 5.0 and y1 - y0 >= 5.0):
        raise ValueError("the area must be at least 5 x 5 mm")
    # the ramps at the edge of the area lie outside it
    n = [max(1, math.ceil((b - a + 2 * BLEND) / c - 1e-6))
         for a, b, c in ((x0, x1, CELL[0]), (y0, y1, CELL[1]))]
    if n[0] * n[1] > MAX_PHOTOS:
        raise ValueError("%d photos, at most %d: choose a smaller area"
                         % (n[0] * n[1], MAX_PHOTOS))
    cw, ch = (x1 - x0 + 2 * BLEND) / n[0], (y1 - y0 + 2 * BLEND) / n[1]
    cells = [(x0 - BLEND + (i + 0.5) * cw - AIM[0],
              y0 - BLEND + (j + 0.5) * ch - AIM[1])
             for j in range(n[1])
             for i in (range(n[0]) if j % 2 == 0 else reversed(range(n[0])))]
    mid = min(cells, key=lambda p: math.hypot(
        p[0] + AIM[0] - (x0 + x1) / 2.0, p[1] + AIM[1] - (y0 + y1) / 2.0))
    return {"cell": (cw, ch), "cells": cells,
            "lens": [mid, (mid[0] - STEP, mid[1]), (mid[0], mid[1] - STEP)]}


def next_exposure(img, exposure):
    """The exposure for the next test photo, or None: this one is right. Aims
    at grey 210 for the brightest 2 % around the light's bright spot."""
    r, c = (int(v) for v in SPOT)
    p = float(np.percentile(img[r - 250:r + 250, c - 300:c + 300], 98))
    if p >= 250.0:                      # clipped: how much is unknown
        new = exposure / 3.0
    elif 150.0 <= p:
        return None
    else:
        new = exposure * min(4.0, 210.0 / max(p, 1.0))
    new = int(min(max(new, EXPOSURE[0]), EXPOSURE[1]))
    return None if abs(new - exposure) < 0.1 * exposure else new


# --- the light ---------------------------------------------------------------
def light(images, cell=CELL):
    """(H x W: how bright each part of a photo is lit, 0-1; the grey level of
    a well lit bright detail), from the photos (an iterable)."""
    from PIL import Image
    n, p = 25, 16
    small, some, count = 0.0, [], 0
    r, c = (int(v) for v in SPOT)
    dr, dc = int(cell[1] / 2 / xc.MM_PX), int(cell[0] / 2 / xc.MM_PX)
    for im in images:
        small = small + im.reshape(H // n, n, W // n, n).mean((1, 3))
        some.append(im[r - dr:r + dr:9, c - dc:c + dc:9])
        count += 1
    big = np.pad(small / count, p, mode="edge")
    q = -2.0 * np.pi ** 2 * 3.0 ** 2 * (
        np.fft.fftfreq(big.shape[0])[:, None] ** 2
        + np.fft.rfftfreq(big.shape[1])[None] ** 2)
    s = np.fft.irfft2(np.fft.rfft2(big) * np.exp(q), big.shape)[p:-p, p:-p]
    s = np.maximum(s / max(float(s.max()), 1.0), MIN_LIGHT)
    lit = np.asarray(Image.fromarray(s.astype(np.float32)).resize(
        (W, H), Image.BILINEAR))
    top = np.percentile(np.stack(some)
                        / lit[r - dr:r + dr:9, c - dc:c + dc:9], 99.0)
    return lit, max(float(top), 1.0)


# --- the picture -------------------------------------------------------------
def _grid(n, m):
    """n values from m evenly spread ones: the matrix of the interpolation."""
    t = np.linspace(0, m - 1, n)
    i = np.minimum(t.astype(int), m - 2)
    out = np.zeros((n, m), np.float32)
    out[np.arange(n), i], out[np.arange(n), i + 1] = 1 - (t - i), t - i
    return out


def compose(photos, area, cell, k, loader, px=None):
    """The picture of the area (plate mm x0, y0, x1, y1), uint8. photos: [(x,
    y, key)], x/y = where on the plate the photo's centre is (plan());
    loader(key) -> float32 H x W; k = the lens."""
    px = px or scale(area)
    w = int(round((area[2] - area[0]) / px))
    h = int(round((area[3] - area[1]) / px))
    hx, hy = cell[0] / 2.0 + BLEND, cell[1] / 2.0 + BLEND
    lit, top = light((loader(p[2])
                      for p in photos[::max(1, len(photos) // 24)]), cell)
    gain = 235.0 / top / lit
    out = np.zeros((h, w), np.uint8)
    for x, y, key in photos:
        # the cell's middle in the picture, its pixels, their mm from there
        cx, cy = (x + AIM[0] - area[0]) / px, (area[3] - y - AIM[1]) / px
        c0, c1 = max(0, int(cx - hx / px)), min(w, int(cx + hx / px) + 1)
        r0, r1 = max(0, int(cy - hy / px)), min(h, int(cy + hy / px) + 1)
        if c1 - c0 < 2 or r1 - r0 < 2:
            continue
        u = (np.arange(c0, c1) + 0.5 - cx) * px
        v = (cy - np.arange(r0, r1) - 0.5) * px
        # the lens is smooth: exact on a coarse grid, linear in between
        gu, gv = np.linspace(u[0], u[-1], 17), np.linspace(v[0], v[-1], 15)
        g = to_px(k, np.stack([np.tile(gu + AIM[0], 15),
                               np.repeat(gv + AIM[1], 17)], 1)
                  ).astype(np.float32).reshape(15, 17, 2)
        up, left = _grid(len(v), 15), _grid(len(u), 17).T
        r = np.clip(up @ g[:, :, 0] @ left, 0, H - 1.01)
        c = np.clip(up @ g[:, :, 1] @ left, 0, W - 1.01)
        im = loader(key) * gain
        ri, ci = r.astype(np.int32), c.astype(np.int32)
        r, c = r - ri, c - ci
        val = (im[ri, ci] * (1 - r) + im[ri + 1, ci] * r) * (1 - c) \
            + (im[ri, ci + 1] * (1 - r) + im[ri + 1, ci + 1] * r) * c
        # neighbouring cells' ramps add up to 1
        fade = np.outer(np.clip((hy - np.abs(v)) / (2 * BLEND), 0, 1),
                        np.clip((hx - np.abs(u)) / (2 * BLEND), 0, 1))
        part = out[r0:r1, c0:c1]
        part[:] = np.minimum(part + np.minimum(val, 255.0) * fade + 0.5,
                             255.0).astype(np.uint8)
    return out


def caption(pic, area, px, text=""):
    """The picture (a PIL image) with a line below it: a scale bar, where on
    the plate it is, text."""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.fromarray(pic)
    size = max(16, min(48, im.width // 40))
    font = ImageFont.load_default(size)
    out = Image.new("L", (im.width, im.height + 2 * size), 0)
    out.paste(im, (0, 0))
    d = ImageDraw.Draw(out)
    mm = max(m for m in (1, 2, 5, 10, 20, 50) if m == 1
             or m / px <= im.width / 4.0)
    y = im.height + size
    d.rectangle((size // 2, y - 3, size // 2 + mm / px, y + 3), fill=255)
    d.text((size + mm / px, im.height + size // 3), "%d mm   X%.0f-%.0f"
           " Y%.0f-%.0f   %s" % (mm, area[0], area[2], area[1], area[3],
                                  text), fill=255, font=font)
    return out


# --- one run -----------------------------------------------------------------
class Job:
    """One LIDAR_MICROSCOPE: photos come in, finish() makes the picture."""

    def __init__(self, name, area, loader=xc.load):
        self.name, self.area = name, tuple(float(v) for v in area)
        self.plan, self.loader = plan(self.area), loader
        self.photos = {"lens": {}, "cell": {}}      # kind -> i -> path

    def add(self, kind, i, path):
        want = self.plan["lens" if kind == "lens" else "cells"]
        if kind not in self.photos or not 0 <= i < len(want):
            raise ValueError("no such photo in this job")
        self.photos[kind][i] = path

    def lens(self, saved=None):
        """(lens, how it was found): this run's photos, else the saved one,
        else the module's nominal mounting."""
        got = self.photos["lens"]
        if len(got) == 3:
            k = lens([p + (xc.prepare(self.loader(got[i])),)
                      for i, p in enumerate(self.plan["lens"])])
            if k:
                return k["k"], "measured"
        if saved is not None:
            return np.array(saved, float).reshape(9, 2), "saved"
        return NOMINAL, "nominal"

    def finish(self, saved=None):
        """-> (PIL image, {"mm_px", "lens", "k", "photos", "missing"})."""
        cells = self.plan["cells"]
        got = [(p[0], p[1], self.photos["cell"][i])
               for i, p in enumerate(cells) if i in self.photos["cell"]]
        if not got:
            raise ValueError("no photos")
        k, how = self.lens(saved)
        px = scale(self.area)
        pic = compose(got, self.area, self.plan["cell"], k, self.loader, px)
        return caption(pic, self.area, px, "%.3f mm/px" % (px,)), {
            "mm_px": round(px, 4), "lens": how, "k": k.tolist(),
            "photos": len(got), "missing": len(cells) - len(got)}
