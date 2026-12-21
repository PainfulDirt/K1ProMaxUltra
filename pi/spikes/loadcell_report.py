#!/usr/bin/env python3
"""Go/no-go report of the FG11 (print mass) and FG22 (collision) spikes,
from logs of pi/spikes/loadcell_log.py. Measurement only.

    python3 pi/spikes/loadcell_report.py idle-60c.jsonl p1.jsonl p2.jsonl \\
        p3.jsonl --scale-g 61.2 --scale-g 104.8 --scale-g 55.0 \\
        --cal-known-g 500 --cal-read-g 493.5

A file with printing rows is a print; any other file is an idle run. The
n-th --scale-g (kitchen-scale weight of the part) belongs to the n-th print.
The known-weight calibration factor is cal = known / read.

FG11 GO: an idle hot-bed run (60 C, 60 min) with |drift| <= 3 g/h, and at
least 3 prints of >= 50 g within 2 % of the scale weight. Otherwise NO-GO:
flow stays with the LiDAR.
FG22 GO: a per-period span (min/max_force_g), p99.9 <= 50 g and no
deviation above 150 g in >= 5 normal prints (the touch trigger_force is 160).
NEED-RAW: only averaged force_g exists, which cannot see 50 ms contacts.
"""
import argparse
import json
import math
import sys

IDLE_MIN_S = 3600 * 0.95    # "60 min", a little slack for start/stop
IDLE_BED_C = 59.0           # "60 C" target, minus rounding
DRIFT_MAX = 3.0             # g/h
FG11_PRINTS = 3
FG11_MIN_G = 50.0
FG11_TOL = 0.02
FG22_PRINTS = 5
P999_MAX = 50.0
DEV_MAX = 150.0
WINDOW = 31


# --- helpers -----------------------------------------------------------------
def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _force(row):
    lc = row.get("lc")
    return _num(lc.get("force_g")) if isinstance(lc, dict) else None


def _median(values):
    v = sorted(values)
    if not v:
        raise ValueError("median of nothing")
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def _percentile(values, q):
    """Linear-interpolated percentile, q in 0..1."""
    v = sorted(values)
    if not v:
        return None
    pos = q * (len(v) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _printing(rows):
    return [r for r in rows if r.get("ps") == "printing"]


# --- analysis ----------------------------------------------------------------
def load(path):
    """The rows of a JSON lines log; bad lines are skipped."""
    rows = []
    with open(path) as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and _num(row.get("t")) is not None:
                rows.append(row)
    rows.sort(key=lambda r: r["t"])
    return rows


def drift_g_per_h(rows):
    """Least-squares slope of force_g over time, in g/h, of the rows that
    are not printing. ValueError without two distinct times."""
    pts = [(float(r["t"]), _force(r)) for r in rows
           if r.get("ps") != "printing" and _force(r) is not None]
    if len(pts) < 2:
        raise ValueError("not enough idle rows")
    mt = sum(t for t, _ in pts) / len(pts)
    mf = sum(f for _, f in pts) / len(pts)
    sxx = sum((t - mt) ** 2 for t, _ in pts)
    if sxx == 0:
        raise ValueError("idle rows span no time")
    sxy = sum((t - mt) * (f - mf) for t, f in pts)
    return sxy / sxx * 3600.0


def mass_estimate(rows, cal=1.0, density=1.24, diameter=1.75):
    """(m_loadcell_g, m_expected_g) of one print.

    Tare: median force_g of the 20 s before layer first becomes >= 1.
    End: median force_g of the last 30 s of printing.
    m_expected = delta filament (layer 1 to the end) x pi (d/2)^2 x density.
    """
    first = next((r for r in rows if (_num(r.get("layer")) or 0) >= 1), None)
    if first is None:
        raise ValueError("no row with layer >= 1")
    t1 = float(first["t"])
    tare_f = [_force(r) for r in rows
              if t1 - 20.0 <= r["t"] < t1 and _force(r) is not None]
    if not tare_f:
        raise ValueError("no force_g in the 20 s before layer 1")
    printing = [r for r in _printing(rows) if _force(r) is not None]
    if not printing:
        raise ValueError("no printing rows")
    t_end = float(printing[-1]["t"])
    end_f = [_force(r) for r in printing if r["t"] >= t_end - 30.0]
    m_lc = (_median(end_f) - _median(tare_f)) * cal

    fil0 = _num(first.get("fil_mm"))
    fil1 = _num(printing[-1].get("fil_mm"))
    if fil0 is None or fil1 is None:
        raise ValueError("no fil_mm")
    area = math.pi * (diameter / 2.0) ** 2
    m_exp = (fil1 - fil0) * area * density / 1000.0
    return m_lc, m_exp


def fan_steps(rows):
    """[(fan change, force step)]: the median force_g of the 10 s after
    each fan change minus that of the 10 s before (airflow bias)."""
    steps = []
    prev = None
    for r in rows:
        fan = _num(r.get("fan"))
        if fan is None:
            continue
        if prev is not None and fan != prev:
            tc = float(r["t"])
            before = [_force(x) for x in rows
                      if tc - 10.0 <= x["t"] < tc and _force(x) is not None]
            after = [_force(x) for x in rows
                     if tc <= x["t"] < tc + 10.0 and _force(x) is not None]
            if before and after:
                steps.append((fan - prev, _median(after) - _median(before)))
        prev = fan
    return steps


def collision_noise(rows):
    """Noise of force_g while printing: p99, p999 and max of
    |force_g - centred rolling median over 31 samples|. span_available is
    True when min_force_g and max_force_g exist. peak_p999/peak_max (for
    information only) use min/max_force_g instead of force_g."""
    pr = [r for r in _printing(rows) if _force(r) is not None]
    forces = [_force(r) for r in pr]
    half = WINDOW // 2
    dev, peak = [], []
    span = bool(pr)
    for i, r in enumerate(pr):
        med = _median(forces[max(0, i - half):i + half + 1])
        dev.append(abs(forces[i] - med))
        lo = _num(r["lc"].get("min_force_g"))
        hi = _num(r["lc"].get("max_force_g"))
        if lo is None or hi is None:
            span = False
        else:
            peak.append(max(abs(hi - med), abs(lo - med)))
    return {"p99": _percentile(dev, 0.99),
            "p999": _percentile(dev, 0.999),
            "max": max(dev) if dev else None,
            "n": len(dev),
            "span_available": span,
            "peak_p999": _percentile(peak, 0.999) if span else None,
            "peak_max": max(peak) if span and peak else None}


def verdicts(drift=None, prints=(), noise=None, noise_prints=0):
    """{"FG11": (verdict, reason), "FG22": (verdict, reason)}.

    drift: g/h of the idle hot-bed run (None: none). prints: (m_loadcell,
    m_scale) pairs. noise: collision_noise() over the normal prints, of
    which there are noise_prints.
    """
    big = [(m_lc, m_sc) for m_lc, m_sc in prints if m_sc >= FG11_MIN_G]
    bad = [(m_lc, m_sc) for m_lc, m_sc in big
           if abs(m_lc - m_sc) > FG11_TOL * m_sc]
    if drift is None:
        fg11 = ("NO-GO", "no idle hot-bed run (60 C, 60 min)")
    elif abs(drift) > DRIFT_MAX:
        fg11 = ("NO-GO", f"drift {drift:+.2f} g/h, limit {DRIFT_MAX:g} g/h")
    elif len(big) < FG11_PRINTS:
        fg11 = ("NO-GO", f"{len(big)} prints of >= {FG11_MIN_G:g} g with a "
                         f"scale weight, need {FG11_PRINTS}")
    elif bad:
        m_lc, m_sc = bad[0]
        fg11 = ("NO-GO", f"load cell {m_lc:.1f} g vs scale {m_sc:.1f} g: "
                         f"{(m_lc - m_sc) / m_sc * 100:+.1f} %, limit "
                         f"{FG11_TOL * 100:g} %")
    else:
        fg11 = ("GO", f"drift {drift:+.2f} g/h, {len(big)} prints within "
                      f"{FG11_TOL * 100:g} %")

    if not noise or noise.get("max") is None:
        fg22 = ("NO-GO", "no normal print logged")
    elif not noise.get("span_available"):
        fg22 = ("NEED-RAW", "only averaged force_g, which cannot see 50 ms "
                            "contacts: raw 80 SPS logging is a separate plan")
    elif noise_prints < FG22_PRINTS:
        fg22 = ("NO-GO", f"{noise_prints} normal prints, need {FG22_PRINTS}")
    elif noise["p999"] > P999_MAX:
        fg22 = ("NO-GO", f"p99.9 {noise['p999']:.1f} g, limit {P999_MAX:g} g")
    elif noise["max"] > DEV_MAX:
        fg22 = ("NO-GO", f"max deviation {noise['max']:.1f} g, limit "
                         f"{DEV_MAX:g} g")
    else:
        fg22 = ("GO", f"p99.9 {noise['p999']:.1f} g, max {noise['max']:.1f} g "
                      f"in {noise_prints} prints")
    return {"FG11": fg11, "FG22": fg22}


def _merge_noise(items):
    """The worst case over several prints' collision_noise()."""
    items = [n for n in items if n.get("max") is not None]
    if not items:
        return None
    out = {k: max(n[k] for n in items) for k in ("p99", "p999", "max")}
    out["span_available"] = all(n["span_available"] for n in items)
    return out


# --- command line ------------------------------------------------------------
def _g(value):
    return "n/a" if value is None else f"{value:.1f} g"


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("files", nargs="+", help="JSON lines logs")
    p.add_argument("--density", type=float, default=1.24, help="g/cm3")
    p.add_argument("--diameter", type=float, default=1.75, help="mm")
    p.add_argument("--scale-g", type=float, action="append", default=[],
                   help="scale weight of the n-th print (repeat)")
    p.add_argument("--cal-known-g", type=float)
    p.add_argument("--cal-read-g", type=float)
    args = p.parse_args(argv)
    if (args.cal_known_g is None) != (args.cal_read_g is None):
        p.error("--cal-known-g and --cal-read-g go together")
    if args.cal_read_g is not None and args.cal_read_g <= 0:
        p.error("--cal-read-g must be > 0")
    if args.density <= 0 or args.diameter <= 0:
        p.error("--density and --diameter must be > 0")
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    cal = args.cal_known_g / args.cal_read_g if args.cal_read_g else 1.0
    print(f"calibration factor {cal:.4f}")
    scales = list(args.scale_g)
    drifts, prints, noises = [], [], []
    n_print = 0
    for path in args.files:
        try:
            rows = load(path)
        except OSError as e:
            print(f"loadcell_report: {path}: {type(e).__name__}",
                  file=sys.stderr)
            return 1
        if _printing(rows):
            scale = scales[n_print] if n_print < len(scales) else None
            n_print += 1
            noise = collision_noise(rows)
            noises.append(noise)
            print(f"{path}: print, noise p99 {_g(noise['p99'])}, p99.9 "
                  f"{_g(noise['p999'])}, max {_g(noise['max'])}, span "
                  f"{'yes' if noise['span_available'] else 'no'}"
                  + (f", peak p99.9 {_g(noise['peak_p999'])}, peak max "
                     f"{_g(noise['peak_max'])}" if noise["span_available"]
                     else ""))
            try:
                m_lc, m_exp = mass_estimate(rows, cal, args.density,
                                            args.diameter)
            except ValueError as e:
                print(f"{path}: no mass estimate: {e}")
            else:
                line = (f"{path}: load cell {m_lc:.1f} g, expected from "
                        f"filament {m_exp:.1f} g")
                if scale is not None:
                    line += (f", scale {scale:.1f} g "
                             f"({(m_lc - scale) / scale * 100:+.1f} %)")
                    prints.append((m_lc, scale))
                print(line)
        else:
            try:
                drift = drift_g_per_h(rows)
            except ValueError as e:
                print(f"{path}: idle, no drift: {e}")
                continue
            span_s = rows[-1]["t"] - rows[0]["t"]
            tgts = [_num(r.get("bed_tgt")) for r in rows]
            tgts = [t for t in tgts if t is not None]
            bed_tgt = _median(tgts) if tgts else 0.0
            ok = span_s >= IDLE_MIN_S and bed_tgt >= IDLE_BED_C
            print(f"{path}: idle {span_s / 60:.0f} min, bed target "
                  f"{bed_tgt:.0f} C, drift {drift:+.2f} g/h"
                  + ("" if ok else " (not used: needs 60 C for 60 min)"))
            if ok:
                drifts.append(drift)
        for change, step in fan_steps(rows):
            print(f"{path}: fan {change:+.2f} -> force {step:+.1f} g")
    if len(scales) > n_print:
        print(f"note: {len(scales) - n_print} --scale-g value(s) "
              "without a print")
    drift = max(drifts, key=abs) if drifts else None
    v = verdicts(drift=drift, prints=prints, noise=_merge_noise(noises),
                 noise_prints=sum(1 for n in noises if n["max"] is not None))
    for name in ("FG11", "FG22"):
        print(f"{name}: {v[name][0]} ({v[name][1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
