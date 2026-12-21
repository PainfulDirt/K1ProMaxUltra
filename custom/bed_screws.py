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
# Screws: screw1.. of [bed_screws] (physical positions), else those of
# [screws_tilt_adjust] when it has use_probe_xy_offsets: True.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections
import logging
import math
import re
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


# --- storage ---------------------------------------------------------------
VERSION = 1
DEFAULT_NAMES = ("front left", "front right", "rear right", "rear left")
DEFAULT_REF = (153.0, 173.3)
FULL_SHAPE = 240.0          # mm both ways: the mesh refreshes the shape map
SIGMA_MIN = 0.010           # mm: noise floor of a fit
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
        self.printer.register_event_handler("klippy:ready", self._ready)
        for cmd in ("BED_SCREWS_RECORD", "BED_SCREWS_STATUS",
                    "SCREWS_ADJUSTED", "BED_SCREWS_SHAPE"):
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
            names.append(str(name).replace('"', "'").strip() or default)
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
                    "[bed_screws]: give screw1.. (physical positions), or"
                    " [screws_tilt_adjust] with use_probe_xy_offsets: True")
            screws, names = self._screws_of(sta)
        if len(screws) < 3:
            raise config.error("[bed_screws]: at least 3 screws needed")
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
            raise config.error("[bed_screws]: give all of z_screw1..3")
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
        logging.warning("bed_screws: bed_tilt unreadable, reset: %r",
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
            logging.exception("bed_screws: start_report step")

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

    def _flag_text(self, flag):
        i = flag.get("screw", 0)
        name = self.names[i] if 0 <= i < len(self.names) else "a screw"
        if flag.get("lead") and flag.get("teeth"):
            kind = "Z belt: lead screw %d looks %+d tooth off" % (
                flag["lead"], flag["teeth"])
        else:
            kind = GENERIC_JUMP
        when = ("confirmed over 2 prints" if flag.get("confirmed")
                else "since the last print")
        return ("Bed tilt changed by %.2f mm at %s, %s: %s. Check, then"
                " SCREWS_ADJUSTED" % (abs(flag.get("mm", 0.0)), name, when,
                                      kind))

    def _words(self, adv):
        parts = []
        for i, m in enumerate(adv["moves"]):
            if i == adv["base"] or abs(m) < self.deadband:
                continue
            parts.append("%s %s" % (self.names[i],
                                    turn_words(m, self.pitch, self.cw_raises)))
        text = "; ".join(parts) or "nothing to turn"
        if adv["capped"]:
            text += ", then measure again"
        return text

    def _compute(self, tilt):
        flag = self._flag_text(tilt["flag"]) if tilt.get("flag") else ""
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
                logging.exception("bed_screws: status")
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
            logging.exception("bed_screws: BED_SCREWS_RECORD")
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
            err = max(predict_err(fit, x, y, sigma) for x, y in self.screws)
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
        w = max(range(len(d)), key=lambda i: abs(d[i]))
        m = re.match(r"Z belt: lead screw (\d+) looks ([+-]\d+)", kind)
        tilt["flag"] = {
            "time": entry[E_TIME], "kind": "jump", "screw": w,
            "mm": round(d[w], 3),
            "lead": int(m.group(1)) if m else None,
            "teeth": int(m.group(2)) if m else None,
            "confirmed": 0,
            "prev": {"a": round(prev["a"] * 1e6, 1),
                     "b": round(prev["b"] * 1e6, 1),
                     "err": round(prev["err"] * 1000.0, 1)}}
        return (["bed screws: " + self._flag_text(tilt["flag"])],
                "JUMP %+.2f mm %s" % (d[w], self.names[w]))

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
        self.iter = None
        self._save(tilt)
        gcmd.respond_info("bed screws: new baseline from %s, warning"
                          " cleared" % (base["time"],))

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


def load_config(config):
    return BedScrews(config)
