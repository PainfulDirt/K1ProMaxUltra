# Bed screw watch: how far to turn each bed levelling screw (FG8, FG24).
# Named bed_screw_watch ([bed_screw_watch]) because Klipper's own
# extras/bed_screws.py and extras/bed_tilt.py are other modules.
#
# Pure math at module level (no Klipper imports), usable on a PC:
#   fit_plane(pts)            least squares z = a (x-cx) + b (y-cy) + c (Fit)
#   predict / predict_err     the plane at a point, and its standard error
#                             there (grows with the distance from the centroid:
#                             a small mesh extrapolated to the screws is honest)
#   beyond(foot, x, y)        how far a point lies beyond the mesh; the glass
#                             shape adds SHAPE_ERR of error for each half mesh
#                             size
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
#   moved_screws              the screw whose single turn explains a tilt
#                             change (both, for opposite corners), else none
#
# Feature A (FG8): BED_SCREWS_RECORD (from _START_PRINT_BED_MESH, never raises)
# fits the active mesh with a plane and appends an entry to variables.cfg
# bed_tilt (slopes um/m, rms/err um, source lidarN|probe, bed C, plate,
# twist-table time, footprint, used, saddle). A mesh of 240 x 240 mm or more
# refreshes the plate's shape map; a mesh under min_span gets it subtracted
# (no map of this plate: not used). A change at a screw beyond jump against the
# last used entries of the same class (source kind, plate, twist table, bed
# 10 C) opens a warning; the next print withdraws it (back) or confirms it
# (and the baseline moves to the jump). Advice (status advice/text, shown by
# MAINTENANCE_STATUS) once min_prints entries since the baseline agree and the
# span is above advise_above. A corrupt bed_tilt is reset with one message;
# without [save_variables] the history lives for the session only. Strings
# are stored reduced to [A-Za-z0-9_.-] so SAVE_VARIABLE VALUE="..." is safe.
#   BED_SCREWS_RECORD [SOURCE=]   BED_SCREWS_STATUS [ALL=1]
#   SCREWS_ADJUSTED [NOTE=]       BED_SCREWS_SHAPE
# Screws: screw1.. of [bed_screw_watch] (physical positions), else those of
# [screws_tilt_adjust] when it has use_probe_xy_offsets: True.
#
# Feature B (FG24): SCREWS_TILT_TOUCH [BED=] [SOAK=300] [CLEAN=1] [PASSES=]
# [SAMPLES=] [REF=auto|mean|<screw>] [DIRECTION=CW|CCW] measures the bed at
# the screws with nozzle touches (load cells, no probe offset). Refused while
# printing or paused, without [load_cell_probe]/[twist_touch]/[probe], with a
# screw, the zero reference, the probe spot or the park position outside the
# travel, or a leg of the route through a [keep_out] zone (check_segment) -
# all before anything heats or moves; G28 when not homed. BED= (0, or 40-130
# C): M140/M190,
# then wait until start_report's bed_stable_since is SOAK s old (error after
# SOAK + 30 min). CLEAN=1: nozzle to _LOAD_CELL_TOUCH_Z touch_temp (a cooling
# wait never below 40 C), _TOUCH_NOZZLE_WIPE; the clean check (load cell vs
# Microprobe at the zero reference, min/max_difference) runs always, CLEAN=1
# wipes once more when it fails. Mesh off, one discard tap, passes alternate
# direction, bed heater off for each tap; twist_touch.fit_twist takes the
# drift out; passes that disagree by more than touch_max_diff get one extra
# pass and the median, else an error. Report with advice(), stored as
# bed_tilt touch, nozzle parked at Z50 X153 Y10. Any failure: lift to Z5,
# mesh, heater targets (only when still what the run set), part fan and
# G-code state restored, command_error.
# ITERATE=1: a levelling session of short commands (state in memory, gone on
# restart, SCREWS_ADJUSTED or after 30 min): each round reports what every
# advised screw did ("rear left: +0.130 mm (advised +0.140)", inverted
# direction, did not follow) and opens an action:prompt (Measure again with
# the first round's BED=, Done = SCREWS_ADJUSTED, Cancel = CANCEL=1). With
# BED= the bed target stays on between rounds; it goes back on Done, Cancel,
# a failed or non-iterate run, level, or 10 min unanswered (never during a
# print, never when someone changed it). Span below TOL: "level within",
# new baseline, prompt closed. Every run and SCREWS_ADJUSTED drop
# nozzle_wipe's strip height (the bed may have moved under the strip, so
# NOZZLE_SCRUB must not press against it). LEARN=<screw>: a quarter turn clockwise
# between two rounds gives cw_raises and pitch; nothing is written.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections
import importlib
import logging
import math
import re
import sys
import time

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


def beyond(foot, x, y):
    """How far (x, y) lies beyond a mesh (foot: min_x, max_x, min_y, max_y),
    in halves of the mesh's size; 0 on it."""
    out = [max(0.0, abs(v - (lo + hi) / 2.0) / ((hi - lo) / 2.0) - 1.0)
           if hi > lo else 0.0
           for v, lo, hi in ((x, foot[0], foot[1]), (y, foot[2], foot[3]))]
    return math.hypot(*out)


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


def moved_screws(da, db, screws, rel=0.3):
    """Which single screw explains the tilt change (da, db), as [(screw,
    mm)] (+ raised), best first. The bed rests on springs at the screws: a
    turn of screw i by m settles it to the least squares plane through the
    screw heights (m at i, 0 at the others). The height offset of a change
    is unknown (the mesh is zero-referenced), so the slopes are compared,
    at the screws relative to their centroid: a screw is named when its
    single move explains the change within rel of the largest change at
    every screw. Opposite corners of a rectangle explain it equally (one
    up, the other down): both are returned. [] when none does (more than
    one screw moved, or no change)."""
    n = len(screws)
    cx = sum(x for x, _ in screws) / n
    cy = sum(y for _, y in screws) / n
    sxx = sum((x - cx) ** 2 for x, _ in screws)
    syy = sum((y - cy) ** 2 for _, y in screws)
    sxy = sum((x - cx) * (y - cy) for x, y in screws)
    det = sxx * syy - sxy * sxy
    o = [da * (x - cx) + db * (y - cy) for x, y in screws]
    big = max(abs(v) for v in o)
    if big < 1e-9 or det <= 0.0:
        return []
    found = []
    for i, (xi, yi) in enumerate(screws):
        ex, ey = xi - cx, yi - cy
        ga, gb = (syy * ex - sxy * ey) / det, (sxx * ey - sxy * ex) / det
        u = [ga * (x - cx) + gb * (y - cy) for x, y in screws]
        uu = sum(v * v for v in u)
        if uu <= 0.0:
            continue
        m = sum(a * b for a, b in zip(o, u)) / uu
        res = max(abs(a - m * b) for a, b in zip(o, u))
        if res <= rel * big:
            found.append((round(res, 6), i, m))
    found.sort()
    return [(i, m) for _, i, m in found]


# --- storage ---------------------------------------------------------------
VERSION = 1
DEFAULT_NAMES = ("front left", "front right", "rear right", "rear left")
DEFAULT_REF = (153.0, 173.3)
FULL_SHAPE = 240.0          # mm both ways: the mesh refreshes the shape map
SIGMA_MIN = 0.010           # mm: noise floor of a fit
# mm per half mesh size beyond the mesh (beyond()): the glass isn't flat, a
# small mesh lies on a slope of its shape, which the scatter of its points
# doesn't show. 12 LiDAR meshes of 47-130 mm against one of 239 x 179 and one of
# 219 x 193 mm (2026-12-22 to 31, shape map subtracted): 16 um rms at the screws
SHAPE_ERR = 0.015
JUMP_HISTORY = 5            # entries a jump is judged against
ADVICE_HISTORY = 8          # entries the advice is averaged over
LIDAR_INFO_AGE = 120.0      # s: lidar.mesh_info younger than this names it
STAMP = "%Y-%m-%dT%H:%M:%S"
# a history entry
(E_TIME, E_A, E_B, E_RMS, E_ERR, E_POINTS, E_SOURCE, E_BED, E_PLATE,
 E_TWIST, E_FOOT, E_USED, E_SADDLE) = range(13)


def clean_text(s, keep=""):
    """s reduced to [A-Za-z0-9_.-] (and the characters in keep); anything
    else becomes "_". Stored strings never hold a space or a quote."""
    out = []
    for ch in str(s):
        ok = ("a" <= ch <= "z" or "A" <= ch <= "Z" or "0" <= ch <= "9"
              or ch in "_.-" or ch in keep)
        out.append(ch if ok else "_")
    return "".join(out)


def gcode_safe(s):
    """s for a G-code line (MAINTENANCE_STATUS: RESPOND MSG="..."): klippy
    cuts a line at ';' and '#' starts a comment too, '*' a checksum; a '"'
    ends the quoted MSG. Each of them becomes a space ('"' a "'")."""
    s = str(s).replace('"', "'")
    for ch in ";#*":
        s = s.replace(ch, " ")
    return s


def to_literal(v):
    """A Python literal of v without spaces or double quotes, for
    SAVE_VARIABLE VALUE="...". Strings are cleaned (":" kept for times)."""
    if isinstance(v, dict):
        return "{%s}" % (",".join("%s:%s" % (to_literal(k), to_literal(v[k]))
                                  for k in sorted(v)),)
    if isinstance(v, (list, tuple)):
        return "[%s]" % (",".join(to_literal(x) for x in v),)
    if v is None or isinstance(v, bool):
        return repr(v)
    if isinstance(v, int):
        return repr(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return "None"
        return repr(round(v, 6))
    return repr(clean_text(v, keep=":"))


def new_tilt():
    return {"v": VERSION, "base": None, "hist": [], "shape": None,
            "touch": None, "flag": None}


def _num_ok(v, allow_none=False):
    if v is None:
        return allow_none
    return isinstance(v, (int, float)) and not isinstance(v, bool) and \
        _finite(v)


def _entry_ok(e):
    if not isinstance(e, (list, tuple)) or len(e) < 12:
        return False
    if not isinstance(e[E_TIME], str) or e[E_USED] not in (0, 1):
        return False
    for i in (E_A, E_B, E_RMS, E_ERR):
        if not _num_ok(e[i], allow_none=not e[E_USED]):
            return False
    return True


def check_tilt(raw):
    """A copy of a stored bed_tilt value, or None when it is not one of
    this version (corrupt, other version, broken entries)."""
    if not isinstance(raw, dict) or raw.get("v") != VERSION:
        return None
    hist = raw.get("hist", [])
    if not isinstance(hist, list) or not all(_entry_ok(e) for e in hist):
        return None
    base = raw.get("base")
    if base is not None and not (isinstance(base, dict) and
                                 isinstance(base.get("time"), str)):
        return None
    shape = raw.get("shape")
    if shape is not None:
        try:
            ok = (len(shape["xs"]) >= 2 and len(shape["ys"]) >= 2
                  and len(shape["z"]) == len(shape["ys"])
                  and all(len(r) == len(shape["xs"]) for r in shape["z"]))
        except (TypeError, KeyError):
            ok = False
        if not ok:
            return None
    flag = raw.get("flag")
    if flag is not None:
        try:
            prev = flag["prev"]
            ok = (isinstance(flag["time"], str) and
                  isinstance(flag["screw"], int) and _num_ok(flag["mm"]) and
                  all(_num_ok(prev[k]) for k in ("a", "b", "err")))
        except (TypeError, KeyError):
            ok = False
        if not ok:
            return None
    out = new_tilt()
    out["base"] = dict(base) if base is not None else None
    out["hist"] = [list(e) + [None] * (13 - len(e)) for e in hist]
    out["shape"] = dict(shape) if shape is not None else None
    touch = raw.get("touch")
    out["touch"] = dict(touch) if isinstance(touch, dict) else None
    out["flag"] = dict(flag) if flag is not None else None
    return out


def entry_fit(e):
    """(a, b, err) of a history entry, in mm/mm and mm."""
    return (e[E_A] / 1e6, e[E_B] / 1e6, max(e[E_ERR], 1) / 1000.0)


def _since_base(tilt):
    base = tilt.get("base")
    t0 = base["time"] if base else ""
    return [e for e in tilt["hist"] if e[E_TIME] >= t0]


def entry_class(e):
    kind = "lidar" if str(e[E_SOURCE]).startswith("lidar") else "probe"
    bed = e[E_BED]
    bed = int(round(bed / 10.0)) * 10 if _num_ok(bed) else None
    return (kind, e[E_PLATE], e[E_TWIST], bed)


# --- feature B ---------------------------------------------------------------
PARK = (153.0, 10.0)        # nozzle parked at the front: the knobs are free
SOAK_GIVE_UP = 1800.0       # s past SOAK: the bed never settled
GCODE_STATE = "_bed_screws"
ITER_AGE = 1800.0           # s: an iterate/LEARN round older than this is gone
BED_MIN = 40.0              # C: lowest BED= (no wait below 40 C)
BED_HOLD = 600.0            # s an iterate session keeps the bed target unanswered
LEARN_MIN = 0.02            # mm: a LEARN change smaller than this tells nothing
TOUCH_Z_VARS = (("min_difference", -0.03), ("max_difference", 0.15),
                ("touch_temp", 150.0))


def median(values):
    s = sorted(values)
    n = len(s)
    if not n:
        raise ValueError("no values")
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def temp_words(t):
    """60.0 -> '60', 60.5 -> '60.5' (heater targets in G-code lines)."""
    return ("%.1f" % (t,)).rstrip("0").rstrip(".")


class _Bed:
    """The bed heater target during a run: what the run set last, and
    whether someone else has changed it since (the run then leaves it)."""

    def __init__(self, owner):
        self.owner = owner
        self.ok = owner.printer.lookup_object("heater_bed", None) is not None
        self.last = self.target() if self.ok else None

    def target(self):
        return self.owner._target("heater_bed")

    def foreign(self):
        return self.ok and self.target() != self.last

    def set(self, t, wait=False):
        words = temp_words(t)
        self.owner._run("%s S%s" % ("M190" if wait else "M140", words))
        self.last = float(words)


class BedScrews:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        self._read_config(config)
        self.mem = new_tilt()       # without save_variables: this session
        self._cache = None
        self._cache_src = None
        self._wall = time.time
        self.iter = None            # SCREWS_TILT_TOUCH ITERATE/LEARN state
        # the bed target an iterate/LEARN session keeps between its rounds:
        # {orig, set, until}; restored on Done, cancel or BED_HOLD s unanswered
        self.bed_session = None
        self._bed_timer = self.reactor.register_timer(self._bed_timeout,
                                                      self.reactor.NEVER)
        self.printer.register_event_handler("klippy:ready", self._ready)
        for cmd in ("BED_SCREWS_RECORD", "BED_SCREWS_STATUS",
                    "SCREWS_ADJUSTED", "BED_SCREWS_SHAPE",
                    "SCREWS_TILT_TOUCH"):
            self.gcode.register_command(
                cmd, getattr(self, "cmd_" + cmd),
                desc=getattr(self, "cmd_%s_help" % (cmd,)))

    # config ----------------------------------------------------------------
    @staticmethod
    def _screws_of(section):
        screws, names = [], []
        for i in range(1, 100):
            p = section.getfloatlist("screw%d" % (i,), None, count=2)
            if p is None:
                break
            default = (DEFAULT_NAMES[i - 1] if i <= len(DEFAULT_NAMES)
                       else "screw %d" % (i,))
            name = section.get("screw%d_name" % (i,), default)
            screws.append((float(p[0]), float(p[1])))
            names.append(" ".join(gcode_safe(name).split()) or default)
        return screws, names

    def _read_config(self, config):
        screws, names = self._screws_of(config)
        if not screws:
            sta = None
            if config.has_section("screws_tilt_adjust"):
                sta = config.getsection("screws_tilt_adjust")
            if sta is None or not sta.getboolean("use_probe_xy_offsets",
                                                 False):
                raise config.error(
                    "[bed_screw_watch]: give screw1.. (physical positions), or"
                    " [screws_tilt_adjust] with use_probe_xy_offsets: True")
            screws, names = self._screws_of(sta)
        if len(screws) < 3:
            raise config.error("[bed_screw_watch]: at least 3 screws needed")
        self.screws, self.names = screws, names
        self.pitch = config.getfloat("pitch", 0.7, above=0.0)
        self.cw_raises = config.getboolean("cw_raises", True)
        self.deadband = config.getfloat("deadband", 0.02, minval=0.0)
        self.advise_above = config.getfloat("advise_above", 0.15, minval=0.0)
        self.min_prints = config.getint("min_prints", 3, minval=1)
        self.history = config.getint("history", 30, minval=5)
        self.min_span = config.getfloat("min_span", 120.0, above=0.0)
        self.max_error = config.getfloat("max_error", 0.05, above=0.0)
        self.jump = config.getfloat("jump", 0.08, above=0.0)
        zs = [config.getfloatlist("z_screw%d" % (i,), None, count=2)
              for i in (1, 2, 3)]
        self.z_tooth = config.getfloat("z_tooth", None, above=0.0)
        given = [z for z in zs if z is not None]
        if given and len(given) != 3:
            raise config.error("[bed_screw_watch]: give all of z_screw1..3")
        self.z_screws = [tuple(z) for z in given] or None
        self.touch_passes = config.getint("touch_passes", 2, minval=1,
                                          maxval=10)
        self.touch_samples = config.getint("touch_samples", 3, minval=1,
                                           maxval=10)
        self.touch_max_diff = config.getfloat("touch_max_diff", 0.02,
                                              above=0.0)
        self.touch_z = config.getfloat("touch_z", 3.0, above=0.0, maxval=10.0)
        self.touch_tol = config.getfloat("touch_tol", 0.02, above=0.0)

    # helpers ---------------------------------------------------------------
    def _ready(self):
        self._cache = None

    def _stamp(self):
        return time.strftime(STAMP, time.localtime(self._wall()))

    def _ref(self):
        bm = self.printer.lookup_object("bed_mesh", None)
        try:
            ref = bm.bmc.zero_ref_pos
            if ref is not None:
                return (float(ref[0]), float(ref[1]))
        except Exception:
            pass
        return DEFAULT_REF

    def _variables(self):
        sv = self.printer.lookup_object("save_variables", None)
        if sv is None:
            return None
        return sv.get_status(self.reactor.monotonic())["variables"]

    def _raw_tilt(self):
        """The stored bed_tilt value as it is (None when there is none);
        without save_variables the session's copy."""
        v = self._variables()
        if v is None:
            return self.mem
        return v.get("bed_tilt")

    def _load(self, gcmd=None):
        """(bed_tilt as a fresh copy, was it reset)."""
        raw = self._raw_tilt()
        if raw is None:
            return new_tilt(), False
        tilt = check_tilt(raw)
        if tilt is not None:
            return tilt, False
        logging.warning("bed_screw_watch: bed_tilt unreadable, reset: %r",
                        str(raw)[:200])
        if gcmd is not None:
            gcmd.respond_info("bed screws: bed_tilt was unreadable or of"
                              " another version, starting a new history")
        return new_tilt(), True

    def _save(self, tilt):
        self.mem = tilt
        if self.printer.lookup_object("save_variables", None) is None:
            return
        self.gcode.run_script_from_command(
            'SAVE_VARIABLE VARIABLE=bed_tilt VALUE="%s"' % (to_literal(tilt),))

    def _bed_temp(self):
        heater = self.printer.lookup_object("heater_bed", None)
        if heater is None:
            return None
        st = heater.get_status(self.reactor.monotonic())
        t = st.get("target") or st.get("temperature")
        return int(round(t)) if _num_ok(t) else None

    def _source(self, mesh):
        """lidar<level> for a LiDAR mesh made in the last 2 minutes, else
        probe."""
        try:
            name = mesh.get_profile_name()
        except Exception:
            name = None
        lidar = self.printer.lookup_object("lidar", None)
        if name != "lidar" or lidar is None:
            return "probe"
        try:
            info = lidar.mesh_info.get("lidar") or {}
            t = time.mktime(time.strptime(info["time"], STAMP))
            age = self._wall() - t
            m = re.match(r"lidar level (\d+)", info.get("method", ""))
            if m and -5.0 <= age <= LIDAR_INFO_AGE:
                return "lidar%d" % (int(m.group(1)),)
        except Exception:
            pass
        return "probe"

    def _twist_time(self, source, variables):
        try:
            if source.startswith("lidar"):
                t = (variables.get("lidar_twist") or {}).get("time")
                return clean_text(t, keep=":") if t else None
            h = variables.get("cal_twist_hours")
            return str(h) if h is not None else None
        except Exception:
            return None

    def _sr_step(self, msg):
        sr = self.printer.lookup_object("start_report", None)
        if sr is None:
            return
        try:
            sr.step("tilt", msg=msg)
        except Exception:
            logging.exception("bed_screw_watch: start_report step")

    def _twist4(self, h):
        """What a plane cannot take: (h0 - h1 + h2 - h3) / 4, 4 screws."""
        if len(h) != 4:
            return None
        return (h[0] - h[1] + h[2] - h[3]) / 4.0

    # the estimate ----------------------------------------------------------
    def _estimate(self, tilt):
        """(estimate, its entries) of the last min_prints..8 used entries
        since base; (None, entries) with none."""
        used = [e for e in _since_base(tilt) if e[E_USED]]
        used = used[-ADVICE_HISTORY:]
        if not used:
            return None, used
        return estimate([entry_fit(e) for e in used]), used

    def _moved_words(self, flag):
        """'rear left up 0.40 mm or front right down 0.40 mm', 'screw
        unknown ...', or None for a flag stored before "moved" existed."""
        moved = flag.get("moved")
        if not isinstance(moved, list):
            return None
        words = []
        for item in moved:
            try:
                i, m = int(item[0]), float(item[1])
            except (TypeError, ValueError, IndexError):
                return None
            if not 0 <= i < len(self.names):
                return None
            words.append("%s %s %.2f mm" % (
                self.names[i], "up" if m > 0 else "down", abs(m)))
        if not words:
            return "up to %.2f mm at the screws, screw unknown (more than" \
                " one moved?)" % (abs(flag.get("mm", 0.0)),)
        return " or ".join(words)

    def _flag_text(self, flag):
        i = flag.get("screw", 0)
        name = self.names[i] if 0 <= i < len(self.names) else "a screw"
        moved = self._moved_words(flag)
        if flag.get("lead") and flag.get("teeth"):
            kind = "Z belt: lead screw %d looks %+d tooth off" % (
                flag["lead"], flag["teeth"])
        else:
            kind = GENERIC_JUMP
        when = ("confirmed over 2 prints" if flag.get("confirmed")
                else "since the last print")
        if moved is not None:
            what = "Bed tilt changed: %s" % (moved,)
        else:
            what = "Bed tilt changed by %.2f mm at %s" % (
                abs(flag.get("mm", 0.0)), name)
        return "%s, %s: %s. Check, then SCREWS_ADJUSTED" % (what, when, kind)

    def _words(self, adv):
        parts = []
        for i, m in enumerate(adv["moves"]):
            if i == adv["base"] or abs(m) < self.deadband:
                continue
            parts.append("%s %s" % (self.names[i],
                                    turn_words(m, self.pitch, self.cw_raises)))
        # ", " not "; ": the text goes into RESPOND MSG="..." (gcode_safe)
        text = ", ".join(parts) or "nothing to turn"
        if adv["capped"]:
            text += ", then measure again"
        return text

    def _compute(self, tilt):
        flag = gcode_safe(self._flag_text(tilt["flag"])) if tilt.get(
            "flag") else ""
        st = {"advice": flag, "due": False, "text": "no prints recorded",
              "span": 0.0, "flag": flag, "screws": [], "prints": 0}
        est, used = self._estimate(tilt)
        if est is None:
            return st
        ref = self._ref()
        h = screw_heights(est["a"], est["b"], self.screws, ref)
        adv = advice(h, self.names, self.pitch, self.cw_raises, self.deadband)
        span = adv["span"]
        agree = True
        for e in used:
            a, b, _ = entry_fit(e)
            he = screw_heights(a, b, self.screws, ref)
            if max(abs(x - y) for x, y in zip(he, h)) > self.jump:
                agree = False
        due = (len(used) >= self.min_prints and agree
               and span > self.advise_above and span > 3.0 * est["err"])
        if due:
            text = "span %.2f mm: %s" % (span, self._words(adv))
        else:
            text = "span %.2f mm over %d print%s" % (
                span, len(used), "" if len(used) == 1 else "s")
        screws = []
        for i, m in enumerate(adv["moves"]):
            turn = i != adv["base"] and abs(m) >= self.deadband
            screws.append({
                "name": self.names[i], "mm": round(m, 3),
                "turns": round(abs(m) / self.pitch, 2) if turn else 0.0,
                "dir": ("CW" if (m > 0) == self.cw_raises else "CCW")
                if turn else ""})
        flag, text = gcode_safe(flag), gcode_safe(text)
        st.update({"advice": flag or (text if due else ""), "due": due,
                   "text": text, "span": round(span, 3), "screws": screws,
                   "prints": len(used)})
        return st

    def get_status(self, eventtime):
        try:
            src = self._raw_tilt()
        except Exception:
            src = None
        if self._cache is None or src is not self._cache_src:
            try:
                tilt = check_tilt(src) if src is not None else new_tilt()
                self._cache = self._compute(tilt or new_tilt())
            except Exception:
                logging.exception("bed_screw_watch: status")
                self._cache = {"advice": "", "due": False, "text": "",
                               "span": 0.0, "flag": "", "screws": [],
                               "prints": 0}
            self._cache_src = src
        return self._cache

    # feature A ---------------------------------------------------------------
    cmd_BED_SCREWS_RECORD_help = (
        "Fit the active mesh with a plane and keep it in the tilt history"
        " (bed_tilt); never raises")

    def cmd_BED_SCREWS_RECORD(self, gcmd):
        # called from START_PRINT: whatever goes wrong is a message only
        try:
            self._record(gcmd)
        except Exception as e:
            logging.exception("bed_screw_watch: BED_SCREWS_RECORD")
            try:
                gcmd.respond_info("bed screws: not recorded (%s)" % (e,))
            except Exception:
                pass

    def _mesh_points(self):
        """(mesh, params, points) of the active mesh, or None."""
        bm = self.printer.lookup_object("bed_mesh", None)
        mesh = bm.get_mesh() if bm is not None else None
        if mesh is None:
            return None
        matrix = mesh.get_probed_matrix() or []
        params = mesh.get_mesh_params()
        if len(matrix) < 3 or min(len(r) for r in matrix) < 3:
            return None
        pts = mesh_points(params, matrix)
        if not pts:
            return None
        return mesh, params, pts

    def _record(self, gcmd):
        got = self._mesh_points()
        if got is None:
            gcmd.respond_info("bed screws: no mesh to fit")
            return
        mesh, params, pts = got
        tilt, _ = self._load(gcmd)
        variables = self._variables() or {}
        src = gcmd.get("SOURCE", None)
        source = clean_text(src) if src else self._source(mesh)
        plate = variables.get("lidar_plate")
        plate = clean_text(plate) if plate is not None else None
        stamp = self._stamp()
        foot = [round(float(params[k]), 1)
                for k in ("min_x", "max_x", "min_y", "max_y")]
        wx, wy = foot[1] - foot[0], foot[3] - foot[2]
        ref = self._ref()
        entry = [stamp, None, None, None, None, len(pts), source,
                 self._bed_temp(), plate, self._twist_time(source, variables),
                 foot, 0, None]
        note = ""
        fit = None
        try:
            fit = fit_plane(pts)
        except ValueError as e:
            note = "not used (%s)" % (e,)
        if fit is not None and wx >= FULL_SHAPE and wy >= FULL_SHAPE:
            shape = shape_map(pts, fit)
            shape.update({"plate": plate, "time": stamp})
            tilt["shape"] = shape
            d = fit_saddle(pts, fit)
            tw = self._twist4([d * (x - fit.cx) * (y - fit.cy)
                               for x, y in self.screws])
            entry[E_SADDLE] = int(round(tw * 1000.0)) if tw is not None \
                else None
        no_shape = False
        if fit is not None and (wx < self.min_span or wy < self.min_span):
            shape = tilt.get("shape")
            if shape and shape.get("plate") == plate:
                try:
                    fit = fit_plane([(x, y, z - shape_at(shape, x, y))
                                     for x, y, z in pts])
                except ValueError as e:
                    fit, note = None, "not used (%s)" % (e,)
            else:
                no_shape = True
                note = "not used (small mesh, no shape map of this plate)"
        if fit is not None:
            sigma = max(fit.rms, SIGMA_MIN)
            err = max(math.hypot(predict_err(fit, x, y, sigma),
                                 SHAPE_ERR * beyond(foot, x, y))
                      for x, y in self.screws)
            used = err <= self.max_error and not no_shape
            if not used and not note:
                note = "not used (error %.3f mm at a screw)" % (err,)
            entry[E_A:E_ERR + 1] = [int(round(fit.a * 1e6)),
                                    int(round(fit.b * 1e6)),
                                    int(round(fit.rms * 1000.0)),
                                    int(round(err * 1000.0))]
            entry[E_USED] = 1 if used else 0
        msgs, step = self._judge(tilt, entry, ref)
        tilt["hist"].append(entry)
        tilt["hist"] = tilt["hist"][-self.history:]
        self._save(tilt)
        if fit is not None:
            a, b, _ = entry_fit(entry)
            h = screw_heights(a, b, self.screws, ref)
            span = max(h) - min(h)
            line = ("bed screws: span %.3f mm over the screws (%s, slopes X"
                    " %+d Y %+d um/m, error %d um)" % (
                        span, source, entry[E_A], entry[E_B], entry[E_ERR]))
            if step is None:
                step = "span %.2f mm" % (span,)
        else:
            line = "bed screws: no plane"
            if step is None:
                step = "no plane"
        if note:
            line += ", " + note
            if not msgs:
                step += ", " + note.split(" (")[0]
        gcmd.respond_info(line)
        for m in msgs:
            gcmd.respond_info(m)
        self._sr_step(step)

    def _judge(self, tilt, entry, ref):
        """The jump check of a new entry against the same class since base;
        updates tilt's flag and base. Returns (console lines, start report
        text or None)."""
        if not entry[E_USED]:
            return [], None
        cur = dict(zip(("a", "b", "err"), entry_fit(entry)))
        flag = tilt.get("flag")
        if flag and not flag.get("confirmed"):
            # settled only by an entry of the flagged entry's class (source
            # kind, plate, twist table, bed): another class says nothing
            # about it, the warning stays open
            flagged = [e for e in tilt["hist"] if e[E_TIME] == flag["time"]]
            if flagged and entry_class(flagged[-1]) != entry_class(entry):
                return [], None
            p = flag["prev"]
            prev = {"a": p["a"] / 1e6, "b": p["b"] / 1e6,
                    "err": max(p["err"], 1) / 1000.0}
            if classify_jump(prev, cur, self.screws, ref, self.jump) is None:
                # back at the old level: a one-off, left out from now on
                for e in tilt["hist"]:
                    if e[E_TIME] == flag["time"]:
                        e[E_USED] = 0
                tilt["flag"] = None
                return ["bed screws: the tilt is back where it was, the change"
                        " of %s was a one-off (warning withdrawn)"
                        % (flag["time"],)], None
            flag["confirmed"] = 1
            tilt["base"] = {"time": flag["time"], "reason": "jump"}
            return ["bed screws: " + self._flag_text(flag)], None
        key = entry_class(entry)
        same = [e for e in _since_base(tilt)
                if e[E_USED] and entry_class(e) == key][-JUMP_HISTORY:]
        if not same:
            return [], None
        prev = estimate([entry_fit(e) for e in same])
        r = classify_jump(prev, cur, self.screws, ref, self.jump,
                          self.z_screws, self.z_tooth)
        if r is None:
            return [], None
        kind, d = r
        # the screw that moved, not the one furthest from the zero
        # reference (with the default layout always a front one)
        moved = moved_screws(cur["a"] - prev["a"], cur["b"] - prev["b"],
                             self.screws)
        if moved:
            w, mm = moved[0]
        else:
            w, mm = -1, max(abs(v) for v in d)
        m = re.match(r"Z belt: lead screw (\d+) looks ([+-]\d+)", kind)
        tilt["flag"] = {
            "time": entry[E_TIME], "kind": "jump", "screw": w,
            "mm": round(mm, 3),
            "moved": [[i, round(v, 3)] for i, v in moved],
            "lead": int(m.group(1)) if m else None,
            "teeth": int(m.group(2)) if m else None,
            "confirmed": 0,
            "prev": {"a": round(prev["a"] * 1e6, 1),
                     "b": round(prev["b"] * 1e6, 1),
                     "err": round(prev["err"] * 1000.0, 1)}}
        return (["bed screws: " + self._flag_text(tilt["flag"])],
                "JUMP " + gcode_safe(self._moved_words(tilt["flag"])))

    cmd_BED_SCREWS_STATUS_help = (
        "Screw advice from the tilt history; ALL=1 lists the entries")

    def cmd_BED_SCREWS_STATUS(self, gcmd):
        tilt, _ = self._load(gcmd)
        st = self._compute(tilt)
        base = tilt.get("base")
        lines = ["Bed screws: %d print%s used since %s" % (
            st["prints"], "" if st["prints"] == 1 else "s",
            "%s (%s)" % (base["time"], base.get("reason", "")) if base
            else "the start")]
        est, used = self._estimate(tilt)
        if est is not None:
            h = screw_heights(est["a"], est["b"], self.screws, self._ref())
            adv = advice(h, self.names, self.pitch, self.cw_raises,
                         self.deadband)
            lines.append("  estimate +-%.3f mm, span %.3f mm (advice above"
                         " %.2f mm after %d prints):" % (
                             est["err"], adv["span"], self.advise_above,
                             self.min_prints))
            lines += ["  " + l for l in adv["lines"]]
        lines.append("  %s" % (st["advice"] or st["text"],))
        if st["flag"] and st["flag"] != st["advice"]:
            lines.append("  " + st["flag"])
        shape = tilt.get("shape")
        if shape:
            lines.append("  shape map: plate %s, %s" % (shape.get("plate"),
                                                        shape.get("time")))
        touch = tilt.get("touch")
        if touch:
            lines.append("  last SCREWS_TILT_TOUCH %s, bed %s C: %s" % (
                touch.get("time"), touch.get("bed"), " ".join(
                    "%+.3f" % v for v in touch.get("h", []))))
        if gcmd.get_int("ALL", 0):
            lines.append("  time | source | bed C | plate | slope X/Y um/m |"
                         " rms/err um | points | used")
            for e in tilt["hist"]:
                lines.append("  %s | %s | %s | %s | %s/%s | %s/%s | %s | %d"
                             % (e[E_TIME], e[E_SOURCE], e[E_BED], e[E_PLATE],
                                e[E_A], e[E_B], e[E_RMS], e[E_ERR],
                                e[E_POINTS], e[E_USED]))
        gcmd.respond_info("\n".join(lines))

    cmd_SCREWS_ADJUSTED_help = (
        "The screws were turned: new baseline for the tilt history, open"
        " warning cleared [NOTE=]")

    def cmd_SCREWS_ADJUSTED(self, gcmd):
        tilt, _ = self._load(gcmd)
        base = {"time": self._stamp(), "reason": "SCREWS_ADJUSTED"}
        note = gcmd.get("NOTE", "")
        if note:
            base["note"] = clean_text(note)[:40]
        tilt["base"] = base
        tilt["flag"] = None
        self._bed_moved("bed screws adjusted")
        had = self.iter is not None or self.bed_session is not None
        self.iter = None
        self._end_bed_session(gcmd, "levelling done")
        self._save(tilt)
        gcmd.respond_info("bed screws: new baseline from %s, warning"
                          " cleared" % (base["time"],))
        if had:
            gcmd.respond_raw("// action:prompt_end")

    cmd_BED_SCREWS_SHAPE_help = (
        "Take the plate's shape map from the active full-bed mesh now")

    def cmd_BED_SCREWS_SHAPE(self, gcmd):
        got = self._mesh_points()
        if got is None:
            raise gcmd.error("BED_SCREWS_SHAPE: no mesh to fit")
        mesh, params, pts = got
        if (params["max_x"] - params["min_x"] < FULL_SHAPE or
                params["max_y"] - params["min_y"] < FULL_SHAPE):
            raise gcmd.error("BED_SCREWS_SHAPE: the mesh must cover at least"
                             " %.0f x %.0f mm" % (FULL_SHAPE, FULL_SHAPE))
        try:
            fit = fit_plane(pts)
        except ValueError as e:
            raise gcmd.error("BED_SCREWS_SHAPE: %s" % (e,))
        tilt, _ = self._load(gcmd)
        plate = (self._variables() or {}).get("lidar_plate")
        plate = clean_text(plate) if plate is not None else None
        shape = shape_map(pts, fit)
        shape.update({"plate": plate, "time": self._stamp()})
        tilt["shape"] = shape
        self._save(tilt)
        gcmd.respond_info("bed screws: shape map of plate %s saved (fit rms"
                          " %.0f um)" % (plate, fit.rms * 1000.0))

    # feature B ---------------------------------------------------------------
    cmd_SCREWS_TILT_TOUCH_help = (
        "Measure the bed at the screws with nozzle touches and say how far to"
        " turn them [BED= SOAK= CLEAN= PASSES= SAMPLES= REF= DIRECTION="
        " ITERATE=1 LEARN=<screw> TOL= CANCEL=1]")

    def cmd_SCREWS_TILT_TOUCH(self, gcmd):
        try:
            self._touch(gcmd)
        except self.printer.command_error:
            raise
        except Exception as e:
            # everything was restored on the way out of _touch
            logging.exception("bed_screw_watch: SCREWS_TILT_TOUCH")
            raise gcmd.error("SCREWS_TILT_TOUCH: internal error: %s" % (e,))

    @staticmethod
    def _err(gcmd, msg):
        return gcmd.error("SCREWS_TILT_TOUCH: %s" % (msg,))

    def _run(self, script):
        self.gcode.run_script_from_command(script)

    def _target(self, name):
        obj = self.printer.lookup_object(name, None)
        if obj is None:
            return None
        st = obj.get_status(self.reactor.monotonic())
        return float(st.get("target") or 0.0)

    def _temperature(self, name):
        obj = self.printer.lookup_object(name, None)
        if obj is None:
            return None
        st = obj.get_status(self.reactor.monotonic())
        t = st.get("temperature")
        return float(t) if _num_ok(t) else None

    def _fan_speed(self):
        fan = self.printer.lookup_object("fan", None)
        if fan is None:
            return None
        try:
            return float(fan.get_status(self.reactor.monotonic())
                         .get("speed") or 0.0)
        except Exception:
            return None

    def _touch_var(self, name, default):
        """A variable of gcode_macro _LOAD_CELL_TOUCH_Z, as a float."""
        macro = self.printer.lookup_object(
            "gcode_macro _LOAD_CELL_TOUCH_Z", None)
        try:
            return float(getattr(macro, "variables", {}).get(name, default))
        except (TypeError, ValueError, AttributeError):
            return default

    def _twist_module(self):
        """The twist_touch module (fit_twist, load_cell_probe), found through
        the loaded object, or None."""
        tt = self.printer.lookup_object("twist_touch", None)
        if tt is None:
            return None
        name = type(tt).__module__
        mod = sys.modules.get(name)
        if mod is None:
            try:
                mod = importlib.import_module(name)
            except Exception:
                return None
        if not (hasattr(mod, "fit_twist") and
                hasattr(mod, "load_cell_probe")):
            return None
        return mod

    def _touch_params(self, gcmd):
        bed = gcmd.get_float("BED", 0.0, minval=0.0, maxval=130.0)
        if 0.0 < bed < BED_MIN:
            # a heating wait below the chamber temperature may never end
            raise self._err(gcmd, "BED=%s: give 0 (no bed) or at least %d C"
                            % (temp_words(bed), int(BED_MIN)))
        return {
            "bed": bed if bed > 0.0 else None,
            "soak": gcmd.get_float("SOAK", 300.0, minval=0.0, maxval=3600.0),
            "clean": gcmd.get_int("CLEAN", 1, minval=0, maxval=1),
            "passes": gcmd.get_int("PASSES", self.touch_passes, minval=1,
                                   maxval=10),
            "samples": gcmd.get_int("SAMPLES", self.touch_samples, minval=1,
                                    maxval=10),
            "ref": gcmd.get("REF", None),
            "direction": gcmd.get("DIRECTION", None),
            "iterate": gcmd.get_int("ITERATE", 0, minval=0, maxval=1),
            "learn": self._learn_param(gcmd),
            "tol": gcmd.get_float("TOL", self.touch_tol, above=0.0),
            "cancel": gcmd.get_int("CANCEL", 0, minval=0, maxval=1),
        }

    def _learn_param(self, gcmd):
        s = gcmd.get("LEARN", None)
        if s is None or not s.strip():
            return None
        i = screw_index(s, self.names)
        if i is None:
            raise self._err(gcmd, "no screw %s" % (s,))
        if gcmd.get_int("ITERATE", 0):
            raise self._err(gcmd, "LEARN and ITERATE are separate sessions")
        return i

    def _check_leg(self, gcmd, a, b):
        """keep_out check of the XY move from a to b ((label, (x, y)))."""
        ko = self.printer.lookup_object("keep_out", None)
        if ko is None:
            return
        try:
            ko.check_segment(a[1], b[1])
        except self.printer.command_error as e:
            raise self._err(gcmd, "the move from %s to %s is refused: %s"
                            % (a[0], b[0], e))

    def _precheck(self, gcmd, p):
        """Everything that can be checked before anything moves or heats.
        Returns the zero reference and the probe spot."""
        now = self.reactor.monotonic()
        ps = self.printer.lookup_object("print_stats", None)
        if ps is not None:
            state = ps.get_status(now).get("state")
            if state in ("printing", "paused"):
                raise self._err(gcmd, "not while %s" % (state,))
        mod = self._twist_module()
        lc = mod.load_cell_probe(self.printer) if mod is not None else None
        if lc is None:
            raise self._err(gcmd, "needs [load_cell_probe] and [twist_touch]")
        probe = self.printer.lookup_object("probe", None)
        if probe is None:
            raise self._err(gcmd, "needs [probe] for the clean check")
        try:
            advice([0.0] * len(self.screws), self.names, self.pitch,
                   self.cw_raises, self.deadband, p["ref"] or "auto",
                   p["direction"])
        except ValueError as e:
            raise self._err(gcmd, str(e))
        ref = self._ref()
        x_off, y_off = probe.get_offsets()[:2]
        pin = (ref[0] - x_off, ref[1] - y_off)
        r, pn, pk = ("the zero reference", ref), ("the probe spot", pin), \
            ("the park position", PARK)
        sc = list(zip(self.names, self.screws))
        st = self.printer.lookup_object("toolhead").get_status(now)
        lo, hi = st.get("axis_minimum"), st.get("axis_maximum")
        if lo is not None and hi is not None:
            for name, (x, y) in sc + [r, pn, pk]:
                if not (lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1]):
                    raise self._err(gcmd, "%s (X%.1f Y%.1f) is outside the"
                                    " travel" % (name, x, y))
        legs = [(r, sc[0])] + list(zip(sc, sc[1:])) + [
            (sc[-1], r), (r, pn), (pn, r), (r, pk), (sc[0], pk), (sc[-1], pk)]
        for a, b in legs:
            self._check_leg(gcmd, a, b)
        return ref, pin

    def _soak(self, gcmd, soak):
        """Wait until start_report's bed_stable_since is soak s old (without
        start_report: soak s); an error after soak + 30 min."""
        if soak <= 0.0:
            return
        start = now = self.reactor.monotonic()
        sr = self.printer.lookup_object("start_report", None)
        if sr is None or not hasattr(sr, "bed_stable_since"):
            gcmd.respond_info("SCREWS_TILT_TOUCH: waiting %.0f s for the bed"
                              " to settle" % (soak,))
            while now - start < soak:
                now = self.reactor.pause(min(now + 5.0, start + soak))
            return
        gcmd.respond_info("SCREWS_TILT_TOUCH: waiting until the bed has been"
                          " stable for %.0f s" % (soak,))
        while True:
            since = sr.bed_stable_since
            if since is not None and now - since >= soak:
                return
            if now - start > soak + SOAK_GIVE_UP or self.printer.is_shutdown():
                raise self._err(gcmd, "bed not stable for %.0f s after %.0f s"
                                % (soak, now - start))
            now = self.reactor.pause(now + 5.0)

    def _nozzle_temp(self, temp):
        """Nozzle to temp: M109 when heating, a cooling wait never below
        40 C (as NozzleWipe._temp), heater off for 0."""
        if temp <= 0.0:
            self._run("M104 S0")
            return
        cur = self._temperature("extruder")
        if cur is not None and cur > temp + 5.0:
            self._run("M104 S%.0f\nTEMPERATURE_WAIT SENSOR=extruder"
                      " MAXIMUM=%.0f" % (temp, max(temp + 5.0, 40.0)))
        else:
            self._run("M109 S%.0f" % (temp,))

    def _clean_check(self, gcmd, lc, ref, clean):
        """The nozzle touches at the zero reference, the Microprobe on the
        same spot: diff = probe - nozzle - z_offset within the limits of
        _LOAD_CELL_TOUCH_Z. With clean: one more wipe when it is out."""
        probe = self.printer.lookup_object("probe")
        x_off, y_off, z_off = probe.get_offsets()[:3]
        lo = self._touch_var("min_difference", -0.03)
        hi = self._touch_var("max_difference", 0.15)
        cmd = ("PROBE_RETRY" if self.printer.lookup_object(
            "probe_retry", None) is not None else "PROBE")
        diff = 0.0
        for k in range(2 if clean else 1):
            if k:
                gcmd.respond_info("SCREWS_TILT_TOUCH: clean check %+.3f mm,"
                                  " wiping once more" % (diff,))
                self._run("_TOUCH_NOZZLE_WIPE")
            try:
                self._run("G90\nG0 Z5 F900\nG0 X%.2f Y%.2f F9000\n"
                          "G0 Z%.2f F900\nLOAD_CELL_PROBE SAMPLES=1\n"
                          "G0 Z5 F900" % (ref[0], ref[1], self.touch_z))
                z_lc = lc.last_z_result
                self._run("G0 X%.2f Y%.2f F9000\n%s SAMPLES=3"
                          " SAMPLES_RESULT=median\nG0 Z5 F900"
                          % (ref[0] - x_off, ref[1] - y_off, cmd))
            except self.printer.command_error as e:
                self._lift()
                raise self._err(gcmd, "clean check failed: %s" % (e,))
            diff = probe.last_z_result - z_lc - z_off
            if lo <= diff <= hi:
                return diff
        raise self._err(gcmd, "nozzle not clean (diff %+.3f)" % (diff,))

    def _lift(self):
        """Off the bed after a failure; a failing lift must not hide it."""
        try:
            self._run("G0 Z5 F900")
        except Exception:
            logging.exception("bed_screw_watch: lift")

    def _tap(self, xy, samples, bed, lc, median_of=True):
        """One visit: above the spot, down to touch_z, bed heater off for
        the tap (back on only if nobody set it meanwhile), up again."""
        self._run("G0 Z5 F900\nG0 X%.2f Y%.2f F9000\nG0 Z%.2f F900"
                  % (xy[0], xy[1], self.touch_z))
        on = None
        if bed.ok and not bed.foreign():
            t = bed.target()
            if t > 0.0:
                bed.set(0.0)
                self._run("G4 P300")
                on = t
        try:
            self._run("LOAD_CELL_PROBE SAMPLES=%d%s" % (
                samples, " SAMPLES_RESULT=median" if median_of else ""))
        finally:
            if on is not None and bed.target() == 0.0:
                bed.set(on)
        self._run("G0 Z5 F900")
        return lc.last_z_result

    def _pass(self, gcmd, k, samples, bed, lc, meas):
        n = len(self.screws)
        for i in (range(n) if k % 2 == 0 else range(n - 1, -1, -1)):
            try:
                z = self._tap(self.screws[i], samples, bed, lc)
            except self.printer.command_error as e:
                self._lift()
                raise self._err(gcmd, "tap failed at %s: %s"
                                % (self.names[i], e))
            meas.append((i, k, self.reactor.monotonic(), z))

    def _fit_touches(self, gcmd, mod, meas, passes, samples, bed, lc):
        n = len(self.screws)
        try:
            h, offsets, drift, res = mod.fit_twist(meas, n, passes)
        except ValueError as e:
            raise self._err(gcmd, "the touches can't be fitted (%s)" % (e,))
        spread = [max(r) - min(r) if r else 0.0 for r in res]
        bad = [i for i in range(n) if spread[i] > self.touch_max_diff]
        if not bad:
            return list(h), {"passes": passes, "spread": max(spread),
                             "drift": drift, "extra": False}
        gcmd.respond_info(
            "SCREWS_TILT_TOUCH: the passes disagree at %s (%.3f mm), one"
            " extra pass" % (", ".join(self.names[i] for i in bad),
                             max(spread)))
        self._pass(gcmd, passes, samples, bed, lc, meas)
        passes += 1
        try:
            h, offsets, drift, res = mod.fit_twist(meas, n, passes)
        except ValueError as e:
            raise self._err(gcmd, "the touches can't be fitted (%s)" % (e,))
        t0 = meas[0][2]
        vals = [[] for _ in range(n)]
        for i, k, t, d in meas:
            vals[i].append(d - offsets[k] - drift * (t - t0))
        for i, v in enumerate(vals):
            if not any(abs(a - b) <= self.touch_max_diff
                       for j, a in enumerate(v) for b in v[j + 1:]):
                raise self._err(gcmd, "%s: touches disagree by %.3f mm -"
                                " dirty nozzle or plate not seated"
                                % (self.names[i], max(v) - min(v)))
        # refit without the touches far from their screw's median (an
        # outlier also pulls the pass offsets); the medians if that fails
        med = [median(v) for v in vals]
        kept = [m for m in meas if abs(m[3] - offsets[m[1]] - drift * (
            m[2] - t0) - med[m[0]]) <= self.touch_max_diff]
        try:
            h, _, drift, res = mod.fit_twist(kept, n, passes)
            h = list(h)
            spread = max(max(r) - min(r) for r in res if r)
        except (ValueError, IndexError, ZeroDivisionError):
            h = med
            spread = max(max(v) - min(v) for v in vals)
        return h, {"passes": passes, "drift": drift, "extra": True,
                   "spread": spread}

    def measure(self, gcmd, passes=None, samples=None, clean=1, bed=None):
        """Screw heights by nozzle touch (mm, + = that corner high). With
        clean: nozzle to touch_temp and _TOUCH_NOZZLE_WIPE first; the clean
        check runs always. Mesh off for the taps (restored in finally), one
        discard tap at the zero reference, passes alternating direction, the
        bed heater off just for each tap. Raises command_error; the caller
        restores heaters, fan and G-code state. Returns (heights, info:
        passes, spread, drift mm/s, extra)."""
        passes = passes or self.touch_passes
        samples = samples or self.touch_samples
        mod = self._twist_module()
        lc = mod.load_cell_probe(self.printer) if mod is not None else None
        if lc is None:
            raise self._err(gcmd, "needs [load_cell_probe] and [twist_touch]")
        if bed is None:
            bed = _Bed(self)
        ref = self._ref()
        if clean:
            self._nozzle_temp(self._touch_var("touch_temp", 150.0))
            self._run("_TOUCH_NOZZLE_WIPE")
        self._clean_check(gcmd, lc, ref, clean)
        bm = self.printer.lookup_object("bed_mesh", None)
        old = bm.get_mesh() if bm is not None else None
        meas = []   # (screw, pass, time, z)
        if bm is not None:
            bm.set_mesh(None)
        try:
            self._run("G90\nG0 Z5 F900")
            # the first tap after a wipe reads off: thrown away
            try:
                self._tap(ref, 1, bed, lc, median_of=False)
            except self.printer.command_error as e:
                self._lift()
                raise self._err(gcmd, "tap failed at the zero reference: %s"
                                % (e,))
            for k in range(passes):
                self._pass(gcmd, k, samples, bed, lc, meas)
            return self._fit_touches(gcmd, mod, meas, passes, samples, bed,
                                     lc)
        finally:
            if bm is not None:
                bm.set_mesh(old)

    def _touch(self, gcmd):
        p = self._touch_params(gcmd)
        if p["cancel"]:
            self._cancel(gcmd)
            return
        if (self.iter is not None and
                self.reactor.monotonic() - self.iter["time"] > ITER_AGE):
            self.iter = None
        mode = ("learn" if p["learn"] is not None else
                "iterate" if p["iterate"] else None)
        prev = self.iter
        if prev is not None and (prev["mode"] != mode or
                                 prev["learn"] != p["learn"]):
            prev = None
        if (mode == "iterate" and prev is not None and p["ref"] is None
                and p["direction"] is None):
            p["ref"], p["direction"] = prev["ref"], prev["direction"]
        ref, pin = self._precheck(gcmd, p)
        # screws may have been turned since the last wipe (between rounds
        # always): its strip height no longer holds for NOZZLE_SCRUB
        self._bed_moved("bed screws may have been turned")
        toolhead = self.printer.lookup_object("toolhead")
        # the bed target a session kept from its last round: this run owns
        # it now (no timer meanwhile) and restores the session's original
        sess, self.bed_session = self.bed_session, None
        self.reactor.update_timer(self._bed_timer, self.reactor.NEVER)
        bed = _Bed(self)
        bed0 = bed.last
        if sess is not None and bed.last == sess["set"]:
            bed0 = sess["orig"]
        carry = p["bed"] if p["bed"] is not None else \
            (prev or {}).get("bed")
        ext0 = self._target("extruder")
        fan0 = self._fan_speed()
        touch_temp = self._touch_var("touch_temp", 150.0)
        self._touching = False
        keep = False
        self._run("SAVE_GCODE_STATE NAME=%s\nG90" % (GCODE_STATE,))
        try:
            homed = toolhead.get_status(self.reactor.monotonic()).get(
                "homed_axes", "")
            if not all(a in homed for a in "xyz"):
                self._run("G28")
                homed = toolhead.get_status(self.reactor.monotonic()).get(
                    "homed_axes", "")
                if not all(a in homed for a in "xyz"):
                    raise self._err(gcmd, "X, Y and Z must be homed")
            start = tuple(toolhead.get_position()[:2])
            self._check_leg(gcmd, ("the current position", start),
                            ("the zero reference", ref))
            if p["bed"] is not None:
                bed.set(p["bed"])
                bed.set(p["bed"], wait=True)
                self._soak(gcmd, p["soak"])
            self._touching = True
            h, info = self.measure(gcmd, p["passes"], p["samples"],
                                   p["clean"], bed)
            bed_c = p["bed"] if p["bed"] is not None else \
                self._temperature("heater_bed")
            adv = self._touch_report(gcmd, p, h, info, bed_c)
            if mode == "iterate":
                keep = self._iterate_round(gcmd, p, prev, h, info, bed_c,
                                           adv, carry)
            elif mode == "learn":
                keep = self._learn_round(gcmd, p, prev, h, info, bed_c,
                                         carry)
            else:
                self._store_touch(gcmd, h, info, bed_c)
                self._park()
        except Exception:
            if self._touching:
                self._lift()
            raise
        finally:
            keep_bed = (keep and bed.ok and not bed.foreign()
                        and bed.target() != bed0)
            self._touch_restore(gcmd, bed, bed0, ext0, fan0, touch_temp,
                                p["clean"], keep_bed)
            if keep_bed:
                until = self.reactor.monotonic() + BED_HOLD
                self.bed_session = {"orig": bed0, "set": bed.target(),
                                    "until": until}
                self.reactor.update_timer(self._bed_timer, until)

    def _park(self):
        self._run("G0 Z50 F900\nG0 X%.2f Y%.2f F9000" % PARK)

    def _bed_moved(self, why):
        """The bed may have moved under nozzle_wipe's strip: drop the strip
        height its NOZZLE_SCRUB presses against."""
        nw = self.printer.lookup_object("nozzle_wipe", None)
        fn = getattr(nw, "invalidate_strip", None)
        if fn is None:
            return
        try:
            fn(why)
        except Exception:
            logging.exception("bed_screw_watch: nozzle_wipe strip")

    # iterate mode and LEARN --------------------------------------------------
    def _advised(self, adv):
        return [0.0 if i == adv["base"] or abs(m) < self.deadband else m
                for i, m in enumerate(adv["moves"])]

    def _followup(self, prev, h):
        """What each advised screw did since the last round, the base's (or
        the mean's) change taken out."""
        old, ob, n = prev["heights"], prev["base"], len(h)
        if ob is None:
            dbase = (sum(h) - sum(old)) / n
        else:
            dbase = h[ob] - old[ob]
        out = []
        for i, a in enumerate(prev["moves"]):
            if not a:
                continue
            c = (h[i] - old[i]) - dbase
            line = "%s: %+.3f mm (advised %+.3f)" % (self.names[i], c, a)
            if c * a < 0.0 and abs(c) > 0.03:
                line += (", direction looks inverted: set cw_raises: %s"
                         % (not self.cw_raises,))
            elif c * a < 0.5 * a * a:
                line += ", did not follow, check that screw"
            out.append(line)
        return out

    def _prompt(self, gcmd, texts, buttons):
        gcmd.respond_raw("// action:prompt_begin Bed screws")
        for t in texts:
            gcmd.respond_raw("// action:prompt_text %s" % (t,))
        for label, cmd in buttons:
            gcmd.respond_raw("// action:prompt_footer_button %s|%s"
                             % (label, cmd))
        gcmd.respond_raw("// action:prompt_show")

    @staticmethod
    def _bed_arg(carry):
        return " BED=%s" % (temp_words(carry),) if carry else ""

    def _iterate_round(self, gcmd, p, prev, h, info, bed_c, adv, carry):
        """Returns whether the session goes on (the bed target is kept)."""
        rnd = prev["round"] + 1 if prev is not None else 1
        lines = []
        if prev is not None:
            lines.append("Bed screws round %d, changes since round %d:"
                         % (rnd, prev["round"]))
            lines += self._followup(prev, h)
        if adv["span"] < p["tol"]:
            moved = prev is not None
            lines.append("level within %.2f mm" % (p["tol"],))
            if moved:
                lines.append("Z zero has moved with the screws: the next"
                             " print's True Zero takes care of it; G28 Z"
                             " before moving Z by hand")
            self._store_touch(gcmd, h, info, bed_c, base=moved)
            self.iter = None
            self._park()
            gcmd.respond_info("\n".join(lines))
            gcmd.respond_raw("// action:prompt_end")
            return False
        self._store_touch(gcmd, h, info, bed_c)
        moves = self._advised(adv)
        self.iter = {"mode": "iterate", "round": rnd,
                     "time": self.reactor.monotonic(), "heights": list(h),
                     "moves": moves, "base": adv["base"], "learn": None,
                     "ref": p["ref"], "direction": p["direction"],
                     "bed": carry}
        self._park()
        again = "SCREWS_TILT_TOUCH ITERATE=1 CLEAN=0" + self._bed_arg(carry)
        lines.append("Bed screws round %d: turn the screws as advised, then"
                     " %s (Measure again), SCREWS_ADJUSTED (Done) or"
                     " SCREWS_TILT_TOUCH CANCEL=1" % (rnd, again))
        gcmd.respond_info("\n".join(lines))
        texts = ["Round %d, span %.3f mm (level below %.2f mm):"
                 % (rnd, adv["span"], p["tol"])]
        texts += ["%s: %s" % (self.names[i],
                              turn_words(m, self.pitch, self.cw_raises))
                  for i, m in enumerate(moves) if m]
        texts.append("Turn the screws, then Measure again")
        self._prompt(gcmd, texts, [
            ("Measure again", again), ("Done", "SCREWS_ADJUSTED"),
            ("Cancel", "SCREWS_TILT_TOUCH CANCEL=1")])
        return True

    def _learn_round(self, gcmd, p, prev, h, info, bed_c, carry):
        """LEARN=<screw>: round 1 asks for a quarter turn clockwise, round 2
        says which way clockwise moves that corner and how far. Returns
        whether the session goes on."""
        i = p["learn"]
        name = self.names[i]
        self._store_touch(gcmd, h, info, bed_c)
        self._park()
        again = "SCREWS_TILT_TOUCH LEARN=%s CLEAN=0%s" % (
            name.replace(" ", "_"), self._bed_arg(carry))
        ask = ("Turn %s a quarter turn clockwise (seen from the side you"
               " turn it), then Measure again" % (name,))
        buttons = [("Measure again", again),
                   ("Cancel", "SCREWS_TILT_TOUCH CANCEL=1")]
        if prev is None:
            self.iter = {"mode": "learn", "round": 1,
                         "time": self.reactor.monotonic(),
                         "heights": list(h), "moves": [0.0] * len(h),
                         "base": None, "learn": i, "ref": None,
                         "direction": None, "bed": carry}
            gcmd.respond_info("bed screws: %s (%s)" % (ask, again))
            self._prompt(gcmd, [ask], buttons)
            return True
        old = prev["heights"]
        c = (h[i] - old[i]) - median([h[k] - old[k] for k in range(len(h))
                                      if k != i])
        if abs(c) < LEARN_MIN:
            prev["time"] = self.reactor.monotonic()
            msg = ("%s did not change (%+.3f mm): did the screw turn? %s"
                   % (name, c, ask))
            gcmd.respond_info("bed screws: %s (%s)" % (msg, again))
            self._prompt(gcmd, [msg], buttons)
            return True
        self.iter = None
        gcmd.respond_info(
            "%s: %+.3f mm per quarter turn clockwise: cw_raises %s, pitch"
            " %.2f\nNothing was written: set cw_raises and pitch in"
            " [bed_screw_watch] by hand. %s was turned: turn it back, or run"
            " SCREWS_ADJUSTED" % (name, c, c > 0.0, 4.0 * abs(c), name))
        gcmd.respond_raw("// action:prompt_end")
        return False

    def _printing(self):
        ps = self.printer.lookup_object("print_stats", None)
        if ps is None:
            return False
        state = ps.get_status(self.reactor.monotonic()).get("state")
        return state in ("printing", "paused")

    def _end_bed_session(self, gcmd, why, from_timer=False):
        """The bed target back to what it was before the session, if it is
        still what the session set and no print owns the bed."""
        s, self.bed_session = self.bed_session, None
        if not from_timer:
            self.reactor.update_timer(self._bed_timer, self.reactor.NEVER)
        if s is None:
            return
        try:
            if self._printing() or self._target("heater_bed") != s["set"]:
                return
            script = "M140 S%s" % (temp_words(s["orig"]),)
            msg = "bed screws: %s, bed heater back to %s C" % (
                why, temp_words(s["orig"]))
            if from_timer:
                self.gcode.run_script(script)
                self.gcode.respond_info(msg)
            else:
                self._run(script)
                gcmd.respond_info(msg)
        except Exception:
            logging.exception("bed_screw_watch: bed heater restore")

    def _bed_timeout(self, eventtime):
        s = self.bed_session
        if s is None:
            return self.reactor.NEVER
        if eventtime < s["until"]:
            return s["until"]
        self._end_bed_session(None, "no answer for %d minutes"
                              % (int(BED_HOLD / 60.0),), from_timer=True)
        return self.reactor.NEVER

    def _cancel(self, gcmd):
        had = self.iter is not None or self.bed_session is not None
        self.iter = None
        self._end_bed_session(gcmd, "levelling cancelled")
        gcmd.respond_info("bed screws: levelling session cancelled" if had
                          else "bed screws: no levelling session open")
        gcmd.respond_raw("// action:prompt_end")

    def _touch_restore(self, gcmd, bed, bed0, ext0, fan0, touch_temp,
                       clean, keep_bed=False):
        """Heaters and fan back to how they were (a heater only when its
        target is still what this run set; keep_bed: the bed's stays for the
        session), then the G-code state."""
        try:
            if bed.ok and not keep_bed:
                if bed.foreign():
                    gcmd.respond_info(
                        "SCREWS_TILT_TOUCH: the bed target was changed during"
                        " the run (now %s C), left as it is"
                        % (temp_words(bed.target()),))
                elif bed0 is not None and bed.target() != bed0:
                    bed.set(bed0)
        except Exception:
            logging.exception("bed_screw_watch: bed heater restore")
        try:
            # with clean the wipe sets its own temperatures (a failed one
            # may leave the wipe or cool temperature): back to ext0, but a
            # heater turned off meanwhile (hotend_guard) is not turned on
            cur = self._target("extruder")
            if (clean and ext0 is not None and cur is not None
                    and cur != ext0 and (cur > 0.0 or ext0 <= 0.0)):
                self._run("M104 S%.0f" % (ext0,))
        except Exception:
            logging.exception("bed_screw_watch: extruder restore")
        try:
            fan = self._fan_speed()
            if fan0 is not None and fan is not None and \
                    abs(fan - fan0) > 0.004:
                self._run("M106 S%d" % (int(round(fan0 * 255.0)),))
        except Exception:
            logging.exception("bed_screw_watch: fan restore")
        try:
            self._run("RESTORE_GCODE_STATE NAME=%s" % (GCODE_STATE,))
        except Exception:
            logging.exception("bed_screw_watch: G-code state restore")

    def _touch_report(self, gcmd, p, h, info, bed_c):
        adv = advice(h, self.names, self.pitch, self.cw_raises,
                     self.deadband, p["ref"] or "auto", p["direction"])
        lines = ["Bed screws by nozzle touch (bed %s C, %d passes%s, spread"
                 " %d um, drift %+d um/min):" % (
                     temp_words(bed_c) if bed_c is not None else "?",
                     info["passes"], ", one extra" if info["extra"] else "",
                     int(round(info["spread"] * 1000.0)),
                     int(round(info["drift"] * 60000.0)))]
        lines += ["  " + l for l in adv["lines"]]
        tw = self._twist4(h)
        line = "  span %.3f mm" % (adv["span"],)
        if tw is not None:
            line += ", of which twist %.3f mm" % (abs(tw),)
        lines.append(line)
        if p["bed"] is None:
            lines.append("  measured at %s C; the tilt at print temperature"
                         " can differ" % (temp_words(bed_c)
                                          if bed_c is not None else "?",))
        lines.append("  (directions for cw_raises %s, pitch %.2f mm)"
                     % (self.cw_raises, self.pitch))
        gcmd.respond_info("\n".join(lines))
        return adv

    def _store_touch(self, gcmd, h, info, bed_c, base=False):
        tilt, _ = self._load(gcmd)
        stamp = self._stamp()
        tilt["touch"] = {"time": stamp,
                         "bed": int(round(bed_c)) if bed_c is not None
                         else None,
                         "h": [round(v, 6) for v in h],
                         "spread": round(info["spread"], 4)}
        if base:
            tilt["base"] = {"time": stamp, "reason": "SCREWS_TILT_TOUCH"}
            tilt["flag"] = None
        self._save(tilt)


def load_config(config):
    return BedScrews(config)
