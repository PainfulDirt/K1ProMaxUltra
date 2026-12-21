# Bed screws: how far to turn each bed levelling screw (FG8, FG24)
#
# Pure math at module level (no Klipper imports), usable on a PC:
#   fit_plane(pts)            least squares z = a (x-cx) + b (y-cy) + c (Fit)
#   predict / predict_err     the plane at a point, and its standard error
#                             there (grows with the distance from the centroid:
#                             a small mesh extrapolated to the screws is honest)
#   fit_saddle(pts, fit)      d of z = plane + d (x-cx)(y-cy): the bed twist
#   mesh_points(params, m)    (x, y, z) of a probed matrix, NaN dropped,
#                             thinned to at most 400 points
#   shape_map / shape_at      the glass shape (plane removed) on a 6 x 6 grid
#                             in um, bilinear lookup in mm
#   screw_heights(a, b, ...)  the plane's height at the screws
#   estimate(entries)         error-weighted mean of (a, b, err)
#   turn_words / advice       turns per screw: m = target - h (+ raises the
#                             corner), CW when (m > 0) == cw_raises
#   classify_jump             a tilt change between prints, named as a Z belt
#                             tooth skip when the lead screws are known
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections
import math

Fit = collections.namedtuple("Fit", "a b c cx cy rms inv n")

MAX_POINTS = 400
FRACTION_DENOMS = (2, 3, 4, 5, 6, 8)
GENERIC_JUMP = "possible Z belt tooth skip or knock"


# --- plane fit -------------------------------------------------------------
def fit_plane(pts):
    """Least squares z = a (x - cx) + b (y - cy) + c over pts [(x, y, z)].
    Raises ValueError with fewer than 6 points or points (nearly) on a
    line."""
    n = len(pts)
    if n < 6:
        raise ValueError("too few points (%d)" % (n,))
    cx = sum(p[0] for p in pts) / n
    cy = sum(p[1] for p in pts) / n
    sxx = sxy = syy = sxz = syz = sz = 0.0
    for x, y, z in pts:
        dx, dy = x - cx, y - cy
        sxx += dx * dx
        sxy += dx * dy
        syy += dy * dy
        sxz += dx * z
        syz += dy * z
        sz += z
    det = sxx * syy - sxy * sxy
    if sxx <= 0.0 or syy <= 0.0 or det < 1e-6 * sxx * syy:
        raise ValueError("points on a line")
    a = (sxz * syy - syz * sxy) / det
    b = (syz * sxx - sxz * sxy) / det
    c = sz / n
    res = [z - (a * (x - cx) + b * (y - cy) + c) for x, y, z in pts]
    rms = math.sqrt(sum(r * r for r in res) / max(1, n - 3))
    inv = (syy / det, -sxy / det, sxx / det)   # of [[sxx, sxy], [sxy, syy]]
    return Fit(a, b, c, cx, cy, rms, inv, n)


def predict(fit, x, y):
    return fit.a * (x - fit.cx) + fit.b * (y - fit.cy) + fit.c


def predict_err(fit, x, y, sigma):
    """Standard error of the fitted plane at (x, y) for noise sigma."""
    dx, dy = x - fit.cx, y - fit.cy
    inv = fit.inv
    lever = (1.0 / fit.n + inv[0] * dx * dx + 2.0 * inv[1] * dx * dy
             + inv[2] * dy * dy)
    return sigma * math.sqrt(max(lever, 0.0))


def fit_saddle(pts, fit):
    """d of z = plane + d (x - cx)(y - cy), from the plane's residuals."""
    num = den = 0.0
    for x, y, z in pts:
        u = (x - fit.cx) * (y - fit.cy)
        num += (z - predict(fit, x, y)) * u
        den += u * u
    return num / den if den > 0.0 else 0.0


# --- mesh --------------------------------------------------------------------
def _finite(v):
    if v is None or isinstance(v, bool):
        return False
    try:
        f = float(v)
    except (TypeError, ValueError):
        return False
    return not (math.isnan(f) or math.isinf(f))


def mesh_points(params, matrix, max_points=MAX_POINTS):
    """(x, y, z) of a probed matrix (rows along Y, columns along X, over
    params min_x..max_x, min_y..max_y). NaN and None are dropped; more than
    max_points grid points are thinned with a stride of
    ceil(sqrt(n / max_points)) in both directions."""
    ny = len(matrix)
    nx = max([len(r) for r in matrix] or [0])
    if not nx or not ny:
        return []
    x0, x1 = float(params["min_x"]), float(params["max_x"])
    y0, y1 = float(params["min_y"]), float(params["max_y"])
    stride = max(1, int(math.ceil(math.sqrt(float(nx * ny) / max_points))))
    pts = []
    for j in range(0, ny, stride):
        y = y0 + (y1 - y0) * j / (ny - 1) if ny > 1 else y0
        row = matrix[j]
        for i in range(0, min(nx, len(row)), stride):
            v = row[i]
            if not _finite(v):
                continue
            x = x0 + (x1 - x0) * i / (nx - 1) if nx > 1 else x0
            pts.append((x, y, float(v)))
    return pts


def _cell(v, nodes):
    """(index of the lower node, fraction) of v on nodes, clamped."""
    n = len(nodes)
    if n < 2 or nodes[-1] == nodes[0]:
        return 0, 0.0
    v = min(max(v, nodes[0]), nodes[-1])
    for i in range(n - 1):
        if v <= nodes[i + 1] or i == n - 2:
            span = nodes[i + 1] - nodes[i]
            f = (v - nodes[i]) / span if span else 0.0
            return i, min(max(f, 0.0), 1.0)
    return n - 2, 1.0


def shape_map(pts, fit, n=6):
    """The residuals of the plane fit averaged onto an n x n grid over the
    points' footprint (each point spreads over its four nodes with bilinear
    weights). {"xs", "ys", "z": rows along Y of int um}."""
    xmin = min(p[0] for p in pts)
    xmax = max(p[0] for p in pts)
    ymin = min(p[1] for p in pts)
    ymax = max(p[1] for p in pts)
    xs = [xmin + (xmax - xmin) * i / (n - 1) for i in range(n)]
    ys = [ymin + (ymax - ymin) * j / (n - 1) for j in range(n)]
    acc = [[0.0] * n for _ in range(n)]
    wsum = [[0.0] * n for _ in range(n)]
    for x, y, z in pts:
        r = z - predict(fit, x, y)
        i, fx = _cell(x, xs)
        j, fy = _cell(y, ys)
        for jj, wy in ((j, 1.0 - fy), (j + 1, fy)):
            for ii, wx in ((i, 1.0 - fx), (i + 1, fx)):
                w = wx * wy
                if w > 0.0:
                    acc[jj][ii] += w * r
                    wsum[jj][ii] += w
    z = [[int(round(1000.0 * acc[j][i] / wsum[j][i])) if wsum[j][i] > 0.0
          else 0 for i in range(n)] for j in range(n)]
    return {"xs": [round(v, 1) for v in xs], "ys": [round(v, 1) for v in ys],
            "z": z}


def shape_at(shape, x, y):
    """The shape map at (x, y), bilinear, clamped to its grid; in mm."""
    xs, ys, z = shape["xs"], shape["ys"], shape["z"]
    i, fx = _cell(x, xs)
    j, fy = _cell(y, ys)
    i1 = min(i + 1, len(xs) - 1)
    j1 = min(j + 1, len(ys) - 1)
    z0 = z[j][i] * (1.0 - fx) + z[j][i1] * fx
    z1 = z[j1][i] * (1.0 - fx) + z[j1][i1] * fx
    return (z0 * (1.0 - fy) + z1 * fy) / 1000.0


# --- screws ------------------------------------------------------------------
def screw_heights(a, b, screws, ref):
    """Height of the plane (slopes a, b) at each screw, 0 at ref."""
    return [a * (x - ref[0]) + b * (y - ref[1]) for x, y in screws]


def estimate(entries):
    """Error-weighted mean of entries [(a, b, err)]: weights 1/err^2,
    err = 1/sqrt(sum 1/err^2). {"a", "b", "err", "n"}."""
    sw = sa = sb = 0.0
    n = 0
    for a, b, err in entries:
        w = 1.0 / max(float(err), 1e-6) ** 2
        sw += w
        sa += w * a
        sb += w * b
        n += 1
    if not n:
        raise ValueError("no entries")
    return {"a": sa / sw, "b": sb / sw, "err": 1.0 / math.sqrt(sw), "n": n}


def _fraction(turns):
    """'1/5' when turns is within 0.02 of n/d (d in 2..8), else None."""
    best = None
    for d in FRACTION_DENOMS:
        for k in range(1, d):
            diff = abs(turns - float(k) / d)
            if best is None or diff < best[0] - 1e-12:
                best = (diff, k, d)
    if best is not None and best[0] <= 0.02:
        return "%d/%d" % (best[1], best[2])
    return None


def turn_words(m, pitch, cw_raises):
    """'raise 0.14 mm = CW 00:12 (1/5 turn)': m in mm (+ raises the
    corner), the time format as Klipper's (whole turns:minutes of a turn)."""
    turns = abs(m) / pitch
    whole = int(turns)
    mins = int(round((turns - whole) * 60.0))
    if mins == 60:
        whole, mins = whole + 1, 0
    cw = (m > 0) == bool(cw_raises)
    frac = _fraction(turns) if turns < 1.0 else None
    if frac is not None:
        tail = "(%s turn)" % (frac,)
    elif turns >= 1.0:
        tail = "(%.2f turns)" % (turns,)
    else:
        tail = "(%.2f turn)" % (turns,)
    return "%s %.2f mm = %s %02d:%02d %s" % (
        "raise" if m > 0 else "lower", abs(m), "CW" if cw else "CCW", whole,
        mins, tail)


def screw_index(ref, names):
    """Index of a screw given by name (case and _/space ignored) or by its
    1-based number; None if there is no such screw."""
    if isinstance(ref, int) and not isinstance(ref, bool):
        return ref - 1 if 1 <= ref <= len(names) else None
    s = str(ref).strip()
    if s.isdigit():
        k = int(s)
        return k - 1 if 1 <= k <= len(names) else None
    key = s.lower().replace("_", " ")
    for i, name in enumerate(names):
        if name.lower().replace("_", " ") == key:
            return i
    return None


def advice(heights, names, pitch, cw_raises, deadband, ref="auto",
           direction=None):
    """Turns that bring the screws to one height (see the turn convention).
    ref: auto (the median screw, the lower of the two middle ones), mean,
    or a screw (name or 1-based number); direction CW or CCW: the extreme
    screw, so that every turn goes that way. Moves above one turn (pitch)
    are capped. Returns {"base", "target", "moves", "capped", "span",
    "lines"}; base is None for mean."""
    n = len(heights)
    if direction is not None and str(direction).strip():
        d = str(direction).strip().upper()
        if d not in ("CW", "CCW"):
            raise ValueError("DIRECTION must be CW or CCW")
        # every move raises when (CW) == cw_raises: then the highest screw
        # is the base, else the lowest
        raise_all = (d == "CW") == bool(cw_raises)
        pick = max if raise_all else min
        base = pick(range(n), key=lambda i: heights[i])
    else:
        r = str(ref).strip().lower() if ref is not None else "auto"
        if r in ("", "auto"):
            order = sorted(range(n), key=lambda i: heights[i])
            base = order[(n - 1) // 2]
        elif r == "mean":
            base = None
        else:
            base = screw_index(ref, names)
            if base is None:
                raise ValueError("no screw %s" % (ref,))
    mean = sum(heights) / n
    target = mean if base is None else heights[base]
    moves, lines = [], []
    capped = False
    what = "the mean" if base is None else "the base"
    for i, h in enumerate(heights):
        m = target - h
        cap = abs(m) > pitch
        if cap:
            m = math.copysign(pitch, m)
            capped = True
        moves.append(m)
        if i == base:
            words = "base"
        elif abs(m) < deadband:
            words = "leave (within %g of %s)" % (deadband, what)
        else:
            words = turn_words(m, pitch, cw_raises)
            if cap:
                words += ", then measure again"
        lines.append("%-12s %+.3f mm   %s" % (names[i], h - mean, words))
    return {"base": base, "target": target, "moves": moves, "capped": capped,
            "span": max(heights) - min(heights), "lines": lines}


def classify_jump(prev, cur, screws, ref, jump, z_screws=None, tooth=None):
    """Tilt change from prev to cur ({"a", "b", "err"}): None when no screw
    moved by max(jump, 4 hypot(errs)), else (kind, change at each screw)."""
    da, db = cur["a"] - prev["a"], cur["b"] - prev["b"]
    d = [da * (x - ref[0]) + db * (y - ref[1]) for x, y in screws]
    worst = max(abs(v) for v in d)
    limit = max(jump, 4.0 * math.hypot(prev["err"], cur["err"]))
    if worst < limit:
        return None
    kind = GENERIC_JUMP
    if z_screws and tooth:
        h = [da * x + db * y for x, y in z_screws]
        for i in range(3):
            j, k = [o for o in range(3) if o != i]
            if abs(h[j] - h[k]) < 0.03:
                step = h[i] - (h[j] + h[k]) / 2.0
                teeth = int(round(step / tooth))
                if teeth != 0 and abs(step - teeth * tooth) < 0.03:
                    kind = "Z belt: lead screw %d looks %+d tooth off" % (
                        i + 1, teeth)
    return kind, d
