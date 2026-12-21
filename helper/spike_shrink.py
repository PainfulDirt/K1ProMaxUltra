#!/usr/bin/env python3
"""FL8 spike: can the LiDAR measure a part's XY shrinkage? (W3, DECISION D2)

Measurement only; nothing is written to the printer. The target is 0.03 %
on 100 mm (about 30 um), against a known ~0.2 % Y bias of the scans, and
that accuracy has not been shown.

How it measures: a bar's length along X, from two LIDAR_SCAN strips centred
on its two ends (the profile's +-1 % scale error then acts on a few mm, not
on the length). Per row, the bar's ends are where the height crosses `thr`
of the way from the plate to the top (lidar._crossings, as SKEW_SCAN finds
its sides along Y). A line is fitted through each end (the bar may lie a
little askew), and the length is the distance between the two lines at the
middle row, square to them. edge_rms is the rms distance of the row ends
from their line.

Procedure:
  1. Print a 100 x 10 x 3 mm bar, its length along X. Let it cool, measure
     the length with calipers.
  2. Put it back on the plate along X (ROT=0), the ends about at X x0 and
     x0 + 100 of the laser. Scan both ends, one strip each, rows across the
     bar's width plus 3 mm on each side, e.g.:
        LIDAR_SCAN NAME=shrink_r0_1a X=<x0> Y0=<y0-3> Y1=<y1+3>
        LIDAR_SCAN NAME=shrink_r0_1b X=<x0+100> Y0=<y0-3> Y1=<y1+3>
     Repeat 5 times without moving the bar (runs 1..5).
  3. Turn the bar 90 degrees, its printed Y side now along X (ROT=90), and
     scan 5 runs again.
  4. Per run, on the Pi (the scans are in the printer's
     /usr/data/printer_data/lidar/<name>.json, the LIDAR_SCAN _save format):
        python3 spike_shrink.py --nominal 100 --rot 0 --caliper 100.02 \\
            shrink_r0_1a.json shrink_r0_1b.json
     appends one line to shrink.jsonl (--out):
        {"time", "rot", "nominal", "caliper", "length", "edge_rms"}
  5. python3 spike_shrink.py --report shrink.jsonl prints the verdict.

GO if both rotations meet all of, over their (at least 5) runs:
  - length_std <= 0.02 mm (repeatability),
  - edge_rms <= 0.020 mm (the rms over the runs),
  - |length - caliper| <= 0.05 mm (every run).
Otherwise NO-GO: shrinkage stays a manual calibration. On GO, a follow-up
plan builds SHRINK_SCAN NAME= ROT=0|90 SIZE=x,y [FILAMENT=], which writes
lidar_shrink[filament_store.key(name, ftype)] = {"x_pct": float,
"y_pct": float or None, "date": "YYYY-MM-DD"} (Orca shrinkage %, y_pct None
until ROT=90 has run), accepted only with an edge rms <= 20 um and both
rotations scanned.

This file may be distributed under the terms of the GNU GPLv3 license.
"""
import argparse
import json
import math
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
# lidar.py: next to this file on the Pi (install.sh), in ../custom in the repo
for _d in (_HERE, os.path.join(os.path.dirname(_HERE), "custom")):
    if os.path.isfile(os.path.join(_d, "lidar.py")) and _d not in sys.path:
        sys.path.insert(0, _d)

import lidar  # noqa: E402

LENGTH_STD_MAX = 0.02       # mm, over the runs of one rotation
EDGE_RMS_MAX = 0.020        # mm
CALIPER_TOL = 0.05          # mm, every run
MIN_RUNS = 5                # runs per rotation
ROTATIONS = (0, 90)
MIN_ROWS = 5                # rows with an end, per end and run
OUTLIER_MM = 0.05           # an end further than this (and 4 MAD) from its
                            # line is left out of the fit


def _load(scan_json):
    if isinstance(scan_json, dict):
        return scan_json
    with open(scan_json) as f:
        return json.load(f)


def edges(scan_json, thr=0.5):
    """The bar's ends in one LIDAR_SCAN strip (a _save file's path or its
    parsed dict) as [(y, x_left, x_right)], laser X in mm; an end the strip
    doesn't see (or sees twice) is None, rows without either are left out.
    thr: where between the plate (0) and the top (1) an end is, as a share
    of the step."""
    s = _load(scan_json)
    if abs(float(s.get("bin", lidar.BIN)) - lidar.BIN) > 1e-9 or \
            abs(float(s.get("bin_min", lidar.BIN_MIN)) - lidar.BIN_MIN) > 1e-9:
        raise ValueError("scan bins differ from lidar.py's")
    sx, x_dir, ys = float(s["x"]), float(s["x_dir"]), list(s["ys"])
    rows = [[v * 0.001 if v >= 0 else lidar.NAN for v in r]
            for r in s["rows"]]
    if len(rows) != len(ys) or any(len(r) != lidar.NBINS for r in rows):
        raise ValueError("scan rows don't match ys / %d bins" % lidar.NBINS)
    # as lidar.skew_measure: the line's tilt out, plate and top levels
    k = lidar.profile_tilt([(sx, ys, rows)])
    rows = [[d + k * lidar.bin_center(b) if d == d else d
             for b, d in enumerate(r)] for r in rows]
    lv = lidar._levels([-d for r in rows for d in r if d == d])
    if lv is None or lv[1] - lv[0] < 0.12:
        raise ValueError("no raised part in the scan (plate and top less"
                         " than 0.12 mm apart)")
    plate, top = lv
    th = plate + thr * (top - plate)
    out = []
    for y, r in zip(ys, rows):
        pts = sorted((sx + x_dir * lidar.bin_center(b), -d)
                     for b, d in enumerate(r)
                     if d == d and abs(lidar.bin_center(b)) < 13.5)
        hs = [p[1] for p in pts]
        pts = [(pts[i][0], lidar.median(hs[max(0, i - 3):i + 4]))
               for i in range(len(pts))]
        cr = lidar._crossings(pts, th, 2.5, top - plate, (0.3, 2.5),
                              ramp=2.0)
        up = [t for t, sgn in cr if sgn > 0]
        down = [t for t, sgn in cr if sgn < 0]
        left = up[0] if len(up) == 1 else None
        right = down[0] if len(down) == 1 else None
        if left is not None or right is not None:
            out.append((y, left, right))
    return out


def _end_line(pts):
    """Robust line x = a + b y through one end's (y, x): repeated median,
    ends off it by > max(OUTLIER_MM, 4 MAD) dropped, then least squares.
    Returns (a, b, residuals of the kept ends, number dropped)."""
    if len(pts) < MIN_ROWS:
        raise ValueError("an end is seen in only %d rows (need %d)"
                         % (len(pts), MIN_ROWS))
    ys, xs = [p[0] for p in pts], [p[1] for p in pts]
    rm = lidar._rm_line(ys, xs)
    if rm is None:
        raise ValueError("an end spans less than 1 mm of rows")
    a, b = rm
    res = [x - (a + b * y) for y, x in pts]
    mad = lidar.median([abs(r) for r in res]) * 1.4826
    keep = [p for p, r in zip(pts, res)
            if abs(r) <= max(OUTLIER_MM, 4 * mad)]
    if len(keep) < MIN_ROWS:
        raise ValueError("an end has too few rows on a line")
    b, a = lidar.linfit([p[0] for p in keep], [p[1] for p in keep])
    return a, b, [x - (a + b * y) for y, x in keep], len(pts) - len(keep)


def run_length(run):
    """One run's edges (of all its strips) -> (length mm, edge_rms mm,
    ends dropped as outliers)."""
    lefts = [(y, xl) for y, xl, xr in run if xl is not None]
    rights = [(y, xr) for y, xl, xr in run if xr is not None]
    al, bl, rl, nl = _end_line(lefts)
    ar, br, rr, nr = _end_line(rights)
    ym = sum(p[0] for p in lefts + rights) / float(len(lefts + rights))
    b = (bl + br) / 2.0
    length = ((ar + br * ym) - (al + bl * ym)) / math.sqrt(1.0 + b * b)
    res = rl + rr
    rms = math.sqrt(sum(r * r for r in res) / max(1, len(res) - 4))
    return length, rms, nl + nr


def _stats(lengths, rmss, nominal_mm):
    n = len(lengths)
    mean = sum(lengths) / float(n)
    std = math.sqrt(sum((v - mean) ** 2 for v in lengths) / (n - 1)) \
        if n > 1 else 0.0
    return {"length_mean": mean, "length_std": std,
            "edge_rms": math.sqrt(sum(r * r for r in rmss) / float(n)),
            "error_pct": (mean - nominal_mm) / nominal_mm * 100.0}


def summary(runs, nominal_mm):
    """runs: [edges of one run (all its strips)] -> {"length_mean",
    "length_std" (over the runs), "edge_rms" (rms over the runs),
    "error_pct" (length_mean against nominal_mm, %)}."""
    if not runs:
        raise ValueError("no runs")
    got = [run_length(r) for r in runs]
    return _stats([g[0] for g in got], [g[1] for g in got],
                  float(nominal_mm))


def verdict(lines):
    """The log's lines -> (go, {rot: per-rotation result})."""
    per = {}
    for ln in lines:
        per.setdefault(int(ln["rot"]), []).append(ln)
    out, go = {}, True
    for rot in ROTATIONS:
        ls = per.get(rot, [])
        if not ls:
            out[rot] = {"runs": 0, "go": False, "why": "not scanned"}
            go = False
            continue
        st = _stats([float(x["length"]) for x in ls],
                    [float(x["edge_rms"]) for x in ls],
                    float(ls[0]["nominal"]))
        cal = [abs(float(x["length"]) - float(x["caliper"])) for x in ls
               if x.get("caliper") is not None]
        why = []
        if len(ls) < MIN_RUNS:
            why.append("%d runs, need %d" % (len(ls), MIN_RUNS))
        if st["length_std"] > LENGTH_STD_MAX:
            why.append("length_std %.4f > %.2f" % (st["length_std"],
                                                    LENGTH_STD_MAX))
        if st["edge_rms"] > EDGE_RMS_MAX:
            why.append("edge_rms %.4f > %.3f" % (st["edge_rms"],
                                                  EDGE_RMS_MAX))
        if len(cal) < len(ls):
            why.append("runs without a caliper length")
        elif max(cal) > CALIPER_TOL:
            why.append("|length - caliper| %.4f > %.2f" % (max(cal),
                                                            CALIPER_TOL))
        st.update(runs=len(ls), caliper_max_dev=max(cal) if cal else None,
                  go=not why, why="; ".join(why))
        out[rot] = st
        go = go and not why
    return go, out


def _parse(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("scans", nargs="*", help="LIDAR_SCAN files of one run")
    p.add_argument("--nominal", type=float, default=100.0, help="mm")
    p.add_argument("--rot", type=int, choices=ROTATIONS, default=0)
    p.add_argument("--caliper", type=float, help="caliper length, mm")
    p.add_argument("--thr", type=float, default=0.5,
                   help="end height, share of the step (default 0.5)")
    p.add_argument("--out", default="shrink.jsonl", help="log (appended)")
    p.add_argument("--report", metavar="LOG", help="verdict from a log")
    a = p.parse_args(argv)
    if not a.report and not a.scans:
        p.error("give the scan files of one run, or --report LOG")
    return a


def main(argv=None):
    a = _parse(sys.argv[1:] if argv is None else argv)
    try:
        if a.report:
            with open(a.report) as f:
                lines = [json.loads(x) for x in f if x.strip()]
            go, per = verdict(lines)
            for rot in ROTATIONS:
                print("ROT=%d %s" % (rot, json.dumps(per[rot],
                                                     sort_keys=True)))
            print("FL8: %s" % ("GO" if go else "NO-GO"))
            return 0
        run = []
        for path in a.scans:
            run.extend(edges(path, a.thr))
        length, rms, dropped = run_length(run)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print("spike_shrink: %s" % (e,), file=sys.stderr)
        return 1
    line = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "rot": a.rot,
            "nominal": a.nominal, "caliper": a.caliper,
            "length": round(length, 4), "edge_rms": round(rms, 4)}
    with open(a.out, "a") as f:
        f.write(json.dumps(line) + "\n")
    print(json.dumps(line))
    if dropped:
        print("(%d row ends off their line left out)" % dropped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
