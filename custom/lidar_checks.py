# Pure checks shared by the LiDAR plugin (lidar.py, Kalico) and the helper
# service (helper/lidar_service.py, which imports lidar.py as "lidar").
#
# Standard library only, Python 3.7 compatible, never imports lidar.py.
# Functions that work through rows or strips take tick=None and call it once
# per row or strip (the service passes lidar._tick to share the CPU).
#
# Lives in pellcorp-overrides/custom and is linked next to lidar.py.
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import math
import re

# a JSON number (bool is refused even though it is an int in Python)
NUMBER = (int, float)


class BadReply(ValueError):
    """A service reply without a key the caller reads, or with a value of
    the wrong type."""


def _type_names(types):
    return " or ".join(t.__name__ for t in types)


def check_reply(res, spec):
    """res, unchanged, if every (path, type) or (path, type, min_len) of
    spec holds; else BadReply naming the first one that doesn't.

    path is dotted ("drift.plane": res["drift"]["plane"]); type is a type
    or a tuple of types (NUMBER for int/float; include type(None) for a
    value that may be null); min_len is the least len() of a value that has
    one."""
    if not isinstance(res, dict):
        raise BadReply("reply is not an object (%s)" % (type(res).__name__,))
    for item in spec:
        path, want = item[0], item[1]
        min_len = item[2] if len(item) > 2 else None
        v = res
        done = []
        for k in path.split("."):
            if not isinstance(v, dict):
                raise BadReply("%s: expected dict at %s, got %s" % (
                    path, ".".join(done), type(v).__name__))
            if k not in v:
                raise BadReply("missing %s" % (path,))
            v = v[k]
            done.append(k)
        wants = want if isinstance(want, tuple) else (want,)
        if not isinstance(v, wants) or (isinstance(v, bool)
                                        and bool not in wants
                                        and object not in wants):
            raise BadReply("%s: expected %s, got %s" % (
                path, _type_names(wants), type(v).__name__))
        if min_len is not None and hasattr(v, "__len__") \
                and len(v) < min_len:
            raise BadReply("%s: expected at least %d items, got %d" % (
                path, min_len, len(v)))
    return res


def check_each(items, spec, what):
    """check_reply on every item of a list of objects; BadReply names the
    item as what[i]. Returns items."""
    if not isinstance(items, list):
        raise BadReply("%s: expected list, got %s" % (
            what, type(items).__name__))
    for i, it in enumerate(items):
        try:
            check_reply(it, spec)
        except BadReply as e:
            raise BadReply("%s[%d]: %s" % (what, i, e))
    return items


def nozzle_wait_script(current, target):
    """G-code that brings the nozzle to target and waits for it, cooling
    included (M109 does not wait while the nozzle cools). Mirrors
    nozzle_wipe._temp: target 0 turns the heater off without a wait (a wait
    for MAXIMUM=5 never ends); the floor of 40 keeps a low target's wait
    reachable."""
    if target <= 0:
        return "M104 S0"
    if current > target + 5:
        return ("M104 S%.0f\nTEMPERATURE_WAIT SENSOR=extruder MAXIMUM=%.0f"
                % (target, max(target + 5, 40)))
    return "M109 S%.0f" % (target,)


# file names (moved from helper/lidar_service.py, which imports them back)
_NAME_OK = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z")


class BadName(ValueError):
    pass


def safe_name(v, what="name"):
    """A request value used as a file name under --data: only
    [A-Za-z0-9_.-], no leading dot, no '/' (raises BadName)."""
    v = str(v)
    if not _NAME_OK.match(v) or ".." in v:
        raise BadName("bad %s %r (allowed: A-Z a-z 0-9 _ . -, no leading"
                      " dot)" % (what, v))
    return v


def valid_timing(t):
    """True if t, a saved lidar_timing entry [period, latency, window
    start, window end], is plausible: a period between 0.05 and 1 s and a
    window that starts before it ends."""
    try:
        return (len(t) >= 4 and 0.05 < float(t[0]) < 1.0
                and float(t[2]) < float(t[3]))
    except (TypeError, ValueError):
        return False


# --- learned first-layer correction map (FL1) ------------------------------
# corrmap.json v2: {"version": 2, "cell": 10.0, "plates": {plate: {"i,j":
# [mean_mm, n]}}}; cell (i, j) covers X i*cell..(i+1)*cell, Y likewise, n =
# the prints that saw it, mean_mm = thickness - median there (positive: too
# thick, the nozzle is too high, the mesh goes down). v1 (one map, keys the
# cell centres in mm) becomes plate "unknown".
CORRMAP_CELL = 10.0


def _num(v):
    return isinstance(v, NUMBER) and not isinstance(v, bool) and \
        math.isfinite(v)


def corrmap_migrate(doc):
    """A corrmap.json document as v2 (v2 passes through unchanged; an
    unreadable one becomes an empty map)."""
    if isinstance(doc, dict) and doc.get("version") == 2 and \
            isinstance(doc.get("plates"), dict):
        return doc
    cell = CORRMAP_CELL
    if isinstance(doc, dict) and _num(doc.get("cell")) and doc["cell"] > 0:
        cell = float(doc["cell"])
    out = {"version": 2, "cell": cell, "plates": {}}
    cells = doc.get("cells") if isinstance(doc, dict) else None
    if not isinstance(cells, dict):
        return out
    old = {}
    for k, v in cells.items():
        try:
            x, y = [float(a) for a in str(k).split(",")]
        except ValueError:
            continue
        # v1 keys: the cell centre in mm ("%d,%d" of (i + 0.5) * cell)
        old["%d,%d" % (int(math.floor(x / cell)),
                       int(math.floor(y / cell)))] = v
    out["plates"]["unknown"] = old
    if doc.get("updated") is not None:
        out["updated"] = doc["updated"]
    return out


def corrmap_grid(cells, min_prints=3, clamp=0.05):
    """{(i, j): mm} from a plate's cells: only cells seen in >= min_prints
    prints, the mean of those taken out (the map moves no layer up or down
    as a whole, the Z offset does that), each clamped to +-clamp."""
    if not isinstance(cells, dict):
        return {}
    kept = {}
    for k, v in cells.items():
        try:
            i, j = [int(a) for a in str(k).split(",")]
        except ValueError:
            continue
        if not isinstance(v, (list, tuple)) or len(v) < 2:
            continue
        mean, n = v[0], v[1]
        if not (_num(mean) and _num(n)) or n < min_prints:
            continue
        kept[(i, j)] = float(mean)
    if not kept:
        return {}
    avg = sum(kept.values()) / len(kept)
    return dict((k, round(max(-clamp, min(clamp, v - avg)), 5))
                for k, v in kept.items())


def corrmap_at(grid, x, y, cell=CORRMAP_CELL):
    """The map at (x, y) mm: bilinear between the cell centres ((i + 0.5)
    * cell, (j + 0.5) * cell); a cell not in grid counts as 0 (D11)."""
    fx = x / cell - 0.5
    fy = y / cell - 0.5
    i0, j0 = int(math.floor(fx)), int(math.floor(fy))
    tx, ty = fx - i0, fy - j0
    g = grid.get
    return ((1 - tx) * (1 - ty) * g((i0, j0), 0.0)
            + tx * (1 - ty) * g((i0 + 1, j0), 0.0)
            + (1 - tx) * ty * g((i0, j0 + 1), 0.0)
            + tx * ty * g((i0 + 1, j0 + 1), 0.0))


# --- plate check (FL2) ------------------------------------------------------
def _median(v):
    v = sorted(v)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else 0.5 * (v[m - 1] + v[m])


def _line(pts):
    """Least squares h = a + b * y over [(y, h)] -> (a, b)."""
    n = len(pts)
    my = sum(p[0] for p in pts) / n
    mh = sum(p[1] for p in pts) / n
    syy = sum((p[0] - my) ** 2 for p in pts)
    if syy == 0:
        return mh, 0.0
    b = sum((p[0] - my) * (p[1] - mh) for p in pts) / syy
    return mh - b * my, b


PLATE_MIN_GROUPS = 5     # seen groups a row needs to be judged
PLATE_REFIT = 0.05       # mm: groups further off the line leave the fit
PLATE_PASSES = 2


def _plate_row_flags(row, threshold, edge_mm):
    """(x, step, {i: (y, residual)}) of one row, or None for a row that
    can't be judged (malformed, fewer than PLATE_MIN_GROUPS seen groups)."""
    try:
        x, y0, step, hs = row
        x, y0, step = float(x), float(y0), float(step)
        hs = list(hs)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y0) and math.isfinite(step)
            and step != 0):
        return None
    pts = [(i, y0 + i * step, float(h)) for i, h in enumerate(hs)
           if _num(h)]
    if len(pts) < PLATE_MIN_GROUPS:
        return None
    a, b = _line([(p[1], p[2]) for p in pts])
    for _ in range(PLATE_PASSES):
        keep = [(p[1], p[2]) for p in pts
                if abs(p[2] - (a + b * p[1])) <= PLATE_REFIT]
        if len(keep) < PLATE_MIN_GROUPS:
            return None
        a, b = _line(keep)
    first, last = pts[0][0], pts[-1][0]
    edge = edge_mm / abs(step) + 1e-9      # in groups
    flags = {}
    for i, y, h in pts:
        r = h - (a + b * y)
        if r > threshold and i - first > edge and last - i > edge:
            flags[i] = (y, r)
    return x, step, flags


def plate_debris(rows, threshold=0.10, edge_mm=1.0, tick=None):
    """Something lying on the plate in LiDAR profiles.

    rows: [(x, y0, step_mm, heights)], one profile per row at position x;
    heights[i] (mm, None = not seen) lies at y0 + i * step_mm (1 mm groups).
    Each row gets a straight line (least squares, refitted twice without the
    groups more than 0.05 mm off it); a group more than `threshold` above it
    and more than edge_mm from the row's first and last seen group is
    flagged. Debris is two flagged groups next to each other in one row, or
    a flagged group with one within a group of it in the next row (rows
    sorted by x, "next" no further than twice the median row spacing). A
    dent (below the line) is never debris. Returns [(x, y, residual_mm)] of
    every flagged group that is part of debris. tick() once per row."""
    judged = []
    for row in rows or ():
        if tick is not None:
            tick()
        r = _plate_row_flags(row, threshold, edge_mm)
        if r is not None:
            judged.append(r)
    judged.sort(key=lambda r: r[0])
    gaps = [b[0] - a[0] for a, b in zip(judged, judged[1:])
            if b[0] - a[0] > 0]
    spacing = _median(gaps)
    hit = set()
    for k, (x, step, flags) in enumerate(judged):
        for i in flags:
            if i - 1 in flags or i + 1 in flags:
                hit.add((k, i))
        if not flags or k + 1 >= len(judged) or spacing is None:
            continue
        nx, nstep, nflags = judged[k + 1]
        if not nflags or nx - x > 2.0 * spacing:
            continue
        tol = max(abs(step), abs(nstep)) * 1.001
        for i, (y, r) in flags.items():
            for j, (ny, nr) in nflags.items():
                if abs(ny - y) <= tol:
                    hit.add((k, i))
                    hit.add((k + 1, j))
    out = []
    for k, i in sorted(hit):
        x, step, flags = judged[k]
        y, r = flags[i]
        out.append((x, y, r))
    return out


def plate_mismatch(exposure, learned, factor=4.0):
    """True when the laser exposure this job needed is `factor` times the
    one learned for the plate, or less than 1/factor of it (a different
    plate on the bed than the job says). False when either is unknown."""
    if not (_num(exposure) and _num(learned)) or exposure <= 0 \
            or learned <= 0:
        return False
    return max(exposure / learned, learned / exposure) >= factor


# --- LiDAR glass soak (FL3) --------------------------------------------------
def soak_change(prev, cur):
    """How much the bed moved between two checks, in mm: the largest change
    of a spot relative to the first (home) spot, max over k >= 1 of
    |(cur[k] - cur[0]) - (prev[k] - prev[0])|; the bed rising or falling as
    a whole (and the LiDAR's own drift) cancels. Spots without a reading
    (None) in either check are left out; None when nothing is left to
    compare (or the home spot has no reading)."""
    if not prev or not cur or len(prev) != len(cur) or \
            not (_num(prev[0]) and _num(cur[0])):
        return None
    worst = None
    for k in range(1, len(cur)):
        if _num(prev[k]) and _num(cur[k]):
            d = abs((cur[k] - cur[0]) - (prev[k] - prev[0]))
            worst = d if worst is None or d > worst else worst
    return worst


def soak_settled(history, threshold=0.012, needed=2):
    """True when the last `needed` changes (soak_change, oldest first) are
    all below threshold; an unknown change (None) is not settled."""
    if needed < 1 or len(history) < needed:
        return False
    return all(_num(c) and c < threshold for c in history[-needed:])


def soak_back(history, since, threshold=0.012, needed=2, noise=2.0):
    """The other way to be settled: the bed is within threshold of where it
    was `needed` checks ago (since: soak_change to that reading, None =
    none), and the changes in between (history, soak_change per check, the
    last `needed` of them) are no larger than noise * threshold. One reading
    scatters by 5-10 um, so single changes over the threshold on a glass that
    stands still kept the soak going (2026-12-28: 10 checks where 3 would
    do); steps the same way add up in `since`, a bed that left and came back
    shows in history."""
    if not _num(since) or since >= threshold:
        return False
    return all(_num(c) and c < noise * threshold for c in history[-needed:])


# --- purge patch check (FL4) -------------------------------------------------
def purge_patch_xy(print_min, print_max, reach, w=20.0, d=12.0, margin=8.0):
    """Where to print the w x d mm purge patch: its front-left corner (x, y),
    `margin` mm from the print area (print_min / print_max: (x, y)), tried
    in front of it, left of it, right of it, then behind it; the first that
    lies wholly inside reach (xmin, xmax, ymin, ymax). None when none fits
    or an input is not numbers."""
    try:
        x0, y0 = float(print_min[0]), float(print_min[1])
        x1, y1 = float(print_max[0]), float(print_max[1])
        rx0, rx1, ry0, ry1 = [float(v) for v in reach]
        w, d, margin = float(w), float(d), float(margin)
    except (TypeError, ValueError, IndexError):
        return None
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1, rx0, rx1, ry0,
                                          ry1, w, d, margin)):
        return None
    for x, y in ((x0, y0 - margin - d),          # front
                 (x0 - margin - w, y0),          # left
                 (x1 + margin, y0),              # right
                 (x0, y1 + margin)):             # back
        if rx0 <= x and x + w <= rx1 and ry0 <= y and y + d <= ry1:
            return (x, y)
    return None


# --- PA calibration beside the print (PA_Calibration switch) ------------------
# the calibration's area around its origin (X, Y = the first PA line's start,
# helper/lidar_pa_flow.py plan_pa_flow with TESTS=PA): prime line on the left,
# 9 lines, the laser strip's end on the right
PA_AREA = (-14.0, -2.0, 24.0, 122.0)


def print_keepout(area, polygons, margin, run):
    """The box the start of a print uses: the first layer (area: x0, y0, x1,
    y1 with brim and skirt, plus the objects' outlines) with `margin` mm
    around it, where the purge line goes, wide enough for a purge line of
    `run` mm centred on any of its sides."""
    xs = [area[0], area[2]] + [p[0] for poly in polygons for p in poly]
    ys = [area[1], area[3]] + [p[1] for poly in polygons for p in poly]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    dx = max(0.0, (run - (x1 - x0)) / 2.0)
    dy = max(0.0, (run - (y1 - y0)) / 2.0)
    return (x0 - max(margin, dx), y0 - max(margin, dy),
            x1 + max(margin, dx), y1 + max(margin, dy))


def pa_spots(busy, reach, plate, ref=None, step=10.0):
    """Origins (x, y) where the PA calibration fits beside the print, best
    first. busy: print_keepout's box; reach (xmin, xmax, ymin, ymax): the
    origins nozzle and laser both reach; plate (x0, y0, x1, y1): the area
    must lie on it. Best = the bed mesh (print, spot and the zero reference
    point ref in one box) grows least, then nearest to the print's middle."""
    ax0, ay0, ax1, ay1 = PA_AREA
    lo_x, hi_x = max(reach[0], plate[0] - ax0), min(reach[1], plate[2] - ax1)
    lo_y, hi_y = max(reach[2], plate[1] - ay0), min(reach[3], plate[3] - ay1)
    if not (lo_x <= hi_x and lo_y <= hi_y):
        return []

    def axis(lo, hi, extra):
        vals = set([round(lo, 1), round(hi, 1)])
        v = math.ceil(lo / step) * step
        while v <= hi:
            vals.add(round(v, 1))
            v += step
        vals.update(round(e, 1) for e in extra)
        return sorted(v for v in vals if lo <= v <= hi)
    cx, cy = (busy[0] + busy[2]) / 2.0, (busy[1] + busy[3]) / 2.0
    # right against the box and centred on it, besides the grid
    xs = axis(lo_x, hi_x, (busy[0] - ax1 - 0.1, busy[2] - ax0 + 0.1,
                           cx - (ax0 + ax1) / 2.0))
    ys = axis(lo_y, hi_y, (busy[1] - ay1 - 0.1, busy[3] - ay0 + 0.1,
                           cy - (ay0 + ay1) / 2.0))
    bx0, by0, bx1, by1 = busy
    if ref is not None:
        bx0, bx1 = min(bx0, ref[0]), max(bx1, ref[0])
        by0, by1 = min(by0, ref[1]), max(by1, ref[1])
    out = []
    for x in xs:
        a0, a1 = x + ax0, x + ax1
        for y in ys:
            b0, b1 = y + ay0, y + ay1
            if a0 < busy[2] and a1 > busy[0] and b0 < busy[3] \
                    and b1 > busy[1]:
                continue
            box = (max(bx1, a1) - min(bx0, a0)) * (max(by1, b1)
                                                   - min(by0, b0))
            d = math.hypot((a0 + a1) / 2.0 - cx, (b0 + b1) / 2.0 - cy)
            out.append((round(box, 1), round(d, 1), x, y))
    return [(x, y) for _, _, x, y in sorted(out)]


def pa_inline_moves(gcode):
    """The PA lines of plan_pa_flow's G-code (what it prints between
    EXCLUDE_OBJECT_START and _END) for use inside another print: only moves
    and PA changes, these with FORCE=1 (the SET_PRESSURE_ADVANCE macro puts
    the saved PA in the place of a print's own values). ValueError for
    anything else in there."""
    out, inside, ended = [], False, False
    for line in gcode:
        line = line.strip()
        if line.startswith("EXCLUDE_OBJECT_START"):
            inside = True
        elif line.startswith("EXCLUDE_OBJECT_END"):
            ended = inside
            break
        elif not inside or not line or line.startswith(";"):
            continue
        elif line.startswith("SET_PRESSURE_ADVANCE ADVANCE="):
            out.append(line + " FORCE=1")
        elif line.startswith(("G0 ", "G1 ")):
            out.append(line)
        else:
            raise ValueError("unexpected line in the PA lines: %s" % (line,))
    if not ended or not out:
        raise ValueError("no PA lines in the plan")
    return out


def purge_offset(measured_mm, height_mm, bias_mm, clamp=0.05, reject=0.15):
    """The Z offset change a purge patch asks for: thickness = measured -
    bias (the LiDAR's bias on this plate and filament, None = 0); the
    change is height - thickness (thicker than sliced: the nozzle goes
    down), clamped to +-clamp, None when it is further off than `reject`
    (a bad reading, not a Z offset). -> (change or None, thickness or
    None); (None, None) when the inputs are not numbers."""
    if bias_mm is None:
        bias_mm = 0.0
    if not (_num(measured_mm) and _num(height_mm) and _num(bias_mm)):
        return None, None
    t = measured_mm - bias_mm
    diff = height_mm - t
    if abs(diff) > reject:
        return None, round(t, 4)
    return round(max(-clamp, min(clamp, diff)), 4), round(t, 4)


# --- mid-print layer check (FL5) ---------------------------------------------
def surface_height(dist_mm, nozzle_z, zero_dist_mm):
    """The height above the plate of what the LiDAR sees: zero_dist_mm is
    its distance with the nozzle on the plate (lidar_zero_log), so a
    surface dist_mm away with the nozzle at nozzle_z is this high."""
    return zero_dist_mm + nozzle_z - dist_mm


def zero_dist(zero_log):
    """The median LiDAR distance with the nozzle on the plate over the
    lidar_zero_log entries ([stamp, dist, extruder, bed]); None when
    there is no usable entry."""
    if not isinstance(zero_log, (list, tuple)):
        return None
    vals = [float(e[1]) for e in zero_log
            if isinstance(e, (list, tuple)) and len(e) >= 2 and _num(e[1])]
    return _median(vals)


LAYER_MIN_HEIGHTS = 5


def layer_verdict(heights, top_mm, slack=0.3, low=0.5, high=0.3):
    """One object's top surface against the expected top (mm): "no_data"
    with fewer than 5 seen heights, "low" when the median is more than
    slack + low below it, "high" when it is more than `high` above it,
    else "ok". -> (verdict, median or None)."""
    h = [float(v) for v in heights or () if _num(v)]
    if len(h) < LAYER_MIN_HEIGHTS or not _num(top_mm):
        return "no_data", None
    med = _median(h)
    if med < top_mm - slack - low:
        return "low", med
    if med > top_mm + high:
        return "high", med
    return "ok", med


# --- belt and pulley check from photos (LIDAR_XY_CHECK) ----------------------
# mm of belt a row must cover: the check takes a running straight line over
# +-45 mm off, so less than this leaves nothing to judge
XY_MIN_BELT = 150.0
XY_LEAD = 3             # steps before the first photo of a row


def xy_rows(kin, area, step, reverse, motors="AB"):
    """The rows of photos that turn one X/Y motor at a time.

    kin: Klipper's [printer] kinematics; area: the nozzle's x0, x1, y0, y1;
    step: mm between two photos; reverse: how many of the spots are also
    reached from the other side; motors: "A", "B" or both ("AB").
    corexy: diagonals (X-Y constant = only motor A = stepper_x turns, X+Y
    constant = only motor B = stepper_y); cartesian: along X and along Y.

    -> one dict per motor: motor, stepper, label (what "belt" is), k (mm of
    belt per mm of the head's way), points [(x, y)], belt [mm, rising],
    lead [3 positions before the first point, one step apart: after a single
    long move the head stopped 14 um off, 2026-12-31] and reverse [(index,
    3 positions from the other side)], last spot first (the way back).
    ValueError with the reason."""
    kin = str(kin)
    if kin.startswith("limited_"):          # Kalico: the same motors
        kin = kin[len("limited_"):]
    if kin not in ("corexy", "cartesian"):
        raise ValueError("%s kinematics: only corexy and cartesian printers"
                         % (kin,))
    x0, x1, y0, y1 = area
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    half = min(x1 - x0, y1 - y0) / 2.0
    r2 = math.sqrt(2.0)
    lines = {"corexy": {
        "A": ("stepper_x", "X+Y", r2, (cx - half, cy - half), 1.0, 1.0,
              2.0 * half * r2),
        "B": ("stepper_y", "X-Y", r2, (cx - half, cy + half), 1.0, -1.0,
              2.0 * half * r2)}, "cartesian": {
        "A": ("stepper_x", "X", 1.0, (x0, cy), 1.0, 0.0, x1 - x0),
        "B": ("stepper_y", "Y", 1.0, (cx, y0), 0.0, 1.0, y1 - y0)}}[kin]
    out = []
    for m in motors:
        stepper, label, k, (sx, sy), ux, uy, length = lines[m]
        un = math.hypot(ux, uy)
        ux, uy = ux / un, uy / un
        n = int(length / step + 1e-6) + 1 - XY_LEAD     # photos
        if (n - 1) * step * k < XY_MIN_BELT:
            raise ValueError(
                "motor %s: the row is too short (%.0f mm of belt, %.0f needed)"
                % (m, max(0, n - 1) * step * k, XY_MIN_BELT))

        def at(i):
            s = (i + XY_LEAD) * step
            return round(sx + ux * s, 4), round(sy + uy * s, 4)
        points = [at(i) for i in range(n)]
        sign = {"X+Y": (1, 1), "X-Y": (1, -1), "X": (1, 0), "Y": (0, 1)}[label]
        last = n - 1 - XY_LEAD              # room for the way in
        cnt = min(reverse, last + 1)
        spots = [] if cnt < 1 else sorted(set(
            int(round(last * (i + 0.5) / cnt)) for i in range(cnt)),
            reverse=True)
        out.append({
            "motor": m, "stepper": stepper, "label": label, "k": k,
            "points": points,
            "belt": [round(sign[0] * x + sign[1] * y, 4) for x, y in points],
            "lead": [at(i - XY_LEAD) for i in range(XY_LEAD)],
            "reverse": [(i, [at(i + j) for j in range(XY_LEAD, 0, -1)])
                        for i in spots]})
    return out
