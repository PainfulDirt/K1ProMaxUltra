#!/usr/bin/env python3
"""FL10 spike: a leftover part on the bed, seen by the bed load cell? (W3)

Measurement only: it reads Moonraker (GET), never sends G-code.

Procedure:
  1. Heat the bed to print temperature and leave it there for at least
     10 min (the drift of the first minutes is not the one a print start
     sees).
  2. Empty bed:
        python3 spike_tare.py log --moonraker http://192.168.50.2:7125 \\
            --label empty --samples 600 --interval 1 --out empty.jsonl
  3. Put a 5 g part on the hot bed (gloves), then:
        python3 spike_tare.py log --moonraker ... --label part5g \\
            --samples 600 --interval 1 --out part.jsonl
  4. python3 spike_tare.py compare empty.jsonl part.jsonl

log mode reads /printer/objects/query?load_cell_probe&heater_bed every
--interval s and appends one record per sample:
    {"t", "label", "bed", "value"} plus "bed_tgt" and "lc"
"value" is the load cell's force_g (--field), "lc" every numeric field of
the load_cell_probe status, "bed"/"bed_tgt" heater_bed's temperature and
target: the names of W6's pi/spikes/loadcell_log.py (FG11), so compare also
reads its logs (value from lc.force_g). On the first sample it prints the
full load_cell_probe dict. NO-GO at once if that dict has no live value
outside probing (no numeric --field, or it never changes over the run).

compare: sigma is the standard deviation of the empty run after a linear
detrend (against t); delta is the part run's mean offset from the empty
run's trend carried on to the part run's times; ratio = |delta| / sigma.
Samples with the bed more than 1 C off its target are left out.

GO if a 5 g part gives delta >= 3 sigma of the hot-bed drift, measured after
the bed has been at print temperature for at least 10 min: a follow-up can
check the tare before a print for a leftover part. Otherwise NO-GO.

This file may be distributed under the terms of the GNU GPLv3 license.
"""
import argparse
import json
import math
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from spike_zdrift import (MoonrakerError, NeedsHuman, query,  # noqa: E402
                          _num, bed_stable, fit_line)

RATIO_MIN = 3.0
MIN_SAMPLES = 10


def value_of(rec, field="force_g"):
    """A record's load cell value: "value", else W6's lc.<field>."""
    v = _num(rec.get("value"))
    if v is None and isinstance(rec.get("lc"), dict):
        v = _num(rec["lc"].get(field))
    return v


def _usable(records):
    out = []
    for r in records:
        t, v = _num(r.get("t")), value_of(r)
        if t is None or v is None:
            continue
        if r.get("bed_tgt") is not None and not bed_stable(r):
            continue
        out.append((t, v))
    return out


def compare(empty, part):
    """Records of the empty and the part run -> {"sigma", "delta", "ratio",
    "n_empty", "n_part", "drift_g_per_h"}."""
    e, p = _usable(empty), _usable(part)
    if len(e) < MIN_SAMPLES or len(p) < MIN_SAMPLES:
        raise ValueError("too few samples (empty %d, part %d, need %d)"
                         % (len(e), len(p), MIN_SAMPLES))
    k, c, _ = fit_line([q[0] for q in e], [q[1] for q in e])
    res = [v - (c + k * t) for t, v in e]
    sigma = math.sqrt(sum(r * r for r in res) / (len(res) - 2))
    delta = sum(v - (c + k * t) for t, v in p) / float(len(p))
    return {"sigma": sigma, "delta": delta,
            "ratio": abs(delta) / sigma if sigma > 0 else float("inf"),
            "n_empty": len(e), "n_part": len(p),
            "drift_g_per_h": k * 3600.0}


def live(records, field="force_g"):
    """Does the load cell report a value that changes outside probing?"""
    vals = [value_of(r, field) for r in records]
    vals = [v for v in vals if v is not None]
    return len(vals) >= 2 and max(vals) > min(vals)


def numeric_fields(status):
    return {k: v for k, v in sorted(status.items())
            if not isinstance(v, bool) and isinstance(v, (int, float))}


def sample(a, opener=None, now=time.time):
    st = query(a.moonraker, [a.object, "heater_bed"], a.api_key, opener)
    lc = st.get(a.object) or {}
    bed = st.get("heater_bed") or {}
    return lc, {"t": round(now(), 3), "label": a.label,
                "bed": _num(bed.get("temperature")),
                "bed_tgt": _num(bed.get("target")),
                "value": _num(lc.get(a.field)), "lc": numeric_fields(lc)}


def log(a, opener=None, sleep=time.sleep, now=time.time, err=sys.stderr):
    recs = []
    with open(a.out, "a") as f:
        for i in range(a.samples):
            t0 = time.monotonic()
            try:
                lc, rec = sample(a, opener, now)
            except NeedsHuman:
                raise
            except MoonrakerError as e:
                print("spike_tare: sample failed: %s" % (e,), file=err)
            else:
                if not recs:
                    print("%s: %s" % (a.object, json.dumps(lc,
                                                           sort_keys=True)))
                recs.append(rec)
                f.write(json.dumps(rec, sort_keys=True) + "\n")
                f.flush()
            if i + 1 < a.samples:
                sleep(max(0.0, a.interval - (time.monotonic() - t0)))
    return recs


def _load(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


def _parse(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="mode", required=True)
    lg = sub.add_parser("log")
    lg.add_argument("--moonraker", required=True, help="Moonraker URL")
    lg.add_argument("--label", required=True, help="empty, part5g, ...")
    lg.add_argument("--samples", type=int, default=600)
    lg.add_argument("--interval", type=float, default=1.0, help="s")
    lg.add_argument("--out", default="tare.jsonl", help="log (appended)")
    lg.add_argument("--object", default="load_cell_probe")
    lg.add_argument("--field", default="force_g",
                    help="the live value in the load cell status")
    lg.add_argument("--api-key-env", default="",
                    help="name of the environment variable with the API key")
    cp = sub.add_parser("compare")
    cp.add_argument("empty")
    cp.add_argument("part")
    a = p.parse_args(argv)
    if a.mode == "log" and (a.samples < 1 or a.interval < 0):
        p.error("--samples must be >= 1 and --interval >= 0")
    return a


def main(argv=None, opener=None, sleep=time.sleep, environ=None):
    a = _parse(sys.argv[1:] if argv is None else argv)
    if a.mode == "compare":
        try:
            empty, part = _load(a.empty), _load(a.part)
            if not live(empty):
                print("FL10: NO-GO (no live load cell value in the empty"
                      " run)")
                return 0
            c = compare(empty, part)
        except (OSError, ValueError) as e:
            print("spike_tare: %s" % (e,), file=sys.stderr)
            return 1
        print(json.dumps(c, sort_keys=True))
        print("FL10: %s" % ("GO" if c["ratio"] >= RATIO_MIN else
                            "NO-GO (|delta| < 3 sigma)"))
        return 0
    environ = os.environ if environ is None else environ
    a.api_key = environ.get(a.api_key_env, "") if a.api_key_env else ""
    try:
        recs = log(a, opener, sleep)
    except NeedsHuman as e:
        print("spike_tare: %s" % (e,), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    if len(recs) >= 2 and not live(recs, a.field):
        print("FL10: NO-GO (%s has no live %s outside probing)"
              % (a.object, a.field))
    return 0


if __name__ == "__main__":
    sys.exit(main())
