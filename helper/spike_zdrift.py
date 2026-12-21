#!/usr/bin/env python3
"""FL9 spike: Z thermal drift (touch, LiDAR and chamber temperature). W3.

Is there a Z drift with the chamber temperature large and regular enough
for Kalico's [z_thermal_adjust]? Measurement only; this script sends the
G-code below and writes nothing to the printer's configuration.

log mode (with the printer homed and the bed heating, on the Pi or a PC):
    python3 spike_zdrift.py log --moonraker http://192.168.50.2:7125 \\
        --cycles 40 --interval 120 --chamber "temperature_sensor chamber_temp" \\
        --out zdrift.jsonl
  Each cycle, every --interval seconds, sends through
  POST /printer/gcode/script:
    G90 / G0 Z<z> / G0 X<x> Y<y> (the home spot, --spot, keep it clear of the
    keep-out zones) / PROBE (--probe-cmd) / G0 Z<z> /
    LIDAR_SCAN NAME=zdrift_<n> X=<x> Y0=<y-1> Y1=<y+1> (the laser over the
    same spot),
  then reads probe.last_z_result (--probe-object), the whole lidar status,
  heater_bed, extruder and the chamber object, and appends one line:
    {"t", "n", "bed", "chamber", "probe_z", "lidar", "module_temp"}
  plus "bed_tgt" and "extruder" (bed is heater_bed's temperature, bed_tgt
  its target, the names W6's loadcell_log.py uses). "lidar" is the whole
  lidar status dict: on the first cycle the script prints its keys; check
  them there. LIDAR_SCAN sets last_result ({"cmd": "LIDAR_SCAN", "name",
  "z": the scan's line-centre height in mm or None, "module_temp", ...}) and
  the status has module_temp (the last reading, None when unknown).
  If Moonraker refuses this host (HTTP 401/403), the script stops with
  "needs-human": add the host to trusted_clients, or pass --api-key-env with
  the name of an environment variable holding the key (never printed).

fit mode:
    python3 spike_zdrift.py fit zdrift.jsonl [--lidar-key last_result.z]
  fits probe_z against the chamber temperature over the samples with the
  bed within 1 C of its target (the others are excluded), and the LiDAR
  value at --lidar-key (a dotted path in "lidar") the same way, for
  information.

GO if the touch's drift is |slope| >= 5 um/C with R^2 >= 0.8 over a chamber
span of at least 10 C: a follow-up adds [z_thermal_adjust] with that
coefficient. Otherwise NO-GO: the drift is too small or too irregular to
correct from the chamber temperature.

This file may be distributed under the terms of the GNU GPLv3 license.
"""
import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BED_STABLE_C = 1.0          # |bed - target| above this: sample excluded
SLOPE_MIN = 0.005           # mm/C (5 um/C)
R2_MIN = 0.8
SPAN_MIN = 10.0             # C of chamber temperature
MIN_SAMPLES = 3
TIMEOUT = 300.0             # s: a G-code script with a probe and a scan


# --- Moonraker (stdlib urllib; also used by spike_tare.py) --------------------
class MoonrakerError(Exception):
    pass


class NeedsHuman(MoonrakerError):
    """Moonraker refused this host: a person must allow it."""


def default_opener(req, timeout):
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def call(base, path, body=None, api_key="", opener=None, timeout=TIMEOUT):
    """GET (body None) or POST JSON to Moonraker -> its "result"."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base.rstrip("/") + path, data=data,
                                 method="GET" if body is None else "POST")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("X-Api-Key", api_key)
    try:
        raw = (opener or default_opener)(req, timeout)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise NeedsHuman("needs-human: Moonraker refused this host (HTTP"
                             " %d): add it to trusted_clients or pass"
                             " --api-key-env" % e.code)
        raise MoonrakerError("HTTP %d on %s" % (e.code, path))
    except (urllib.error.URLError, OSError) as e:
        raise MoonrakerError("%s on %s" % (type(e).__name__, path))
    try:
        return json.loads(raw.decode())["result"]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise MoonrakerError("bad reply on %s" % path)


def query(base, objects, api_key="", opener=None):
    """GET /printer/objects/query for whole objects -> {name: status}."""
    q = "&".join(urllib.parse.quote(o) for o in objects)
    res = call(base, "/printer/objects/query?" + q, api_key=api_key,
               opener=opener, timeout=10.0)
    st = res.get("status") if isinstance(res, dict) else None
    return st if isinstance(st, dict) else {}


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


# --- fit ----------------------------------------------------------------------
def fit_line(xs, ys):
    """Least squares y = slope x + intercept -> (slope, intercept, r2)."""
    n = len(xs)
    if n < 2 or n != len(ys):
        raise ValueError("need at least 2 points")
    mx, my = sum(xs) / float(n), sum(ys) / float(n)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        raise ValueError("all x values are equal")
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    icpt = my - slope * mx
    syy = sum((y - my) ** 2 for y in ys)
    sse = sum((y - icpt - slope * x) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - sse / syy if syy > 0 else 1.0
    return slope, icpt, r2


def bed_stable(rec, tol=BED_STABLE_C):
    bed, tgt = _num(rec.get("bed")), _num(rec.get("bed_tgt"))
    return bed is not None and tgt is not None and abs(bed - tgt) <= tol


def _path(d, dotted):
    for k in dotted.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return _num(d)


def fit_records(records, value="probe_z", against="chamber"):
    """Fit `value` (a key, or "lidar.<dotted path>") against `against` over
    the records with the bed within BED_STABLE_C of its target ->
    {"n", "excluded", "slope", "intercept", "r2", "span"}."""
    pts, excluded = [], 0
    for r in records:
        x = _num(r.get(against))
        y = _path(r, value)
        if not bed_stable(r) or x is None or y is None:
            excluded += 1
            continue
        pts.append((x, y))
    out = {"n": len(pts), "excluded": excluded, "slope": None,
           "intercept": None, "r2": None,
           "span": (max(p[0] for p in pts) - min(p[0] for p in pts))
           if pts else 0.0}
    if len(pts) >= MIN_SAMPLES:
        try:
            out["slope"], out["intercept"], out["r2"] = fit_line(
                [p[0] for p in pts], [p[1] for p in pts])
        except ValueError:
            pass
    return out


def go(fit):
    """(GO?, why not) for the touch's fit."""
    why = []
    if fit["slope"] is None:
        why.append("%d usable samples, no fit" % fit["n"])
    else:
        if abs(fit["slope"]) < SLOPE_MIN:
            why.append("|slope| %.1f um/C < 5" % (abs(fit["slope"]) * 1000))
        if fit["r2"] < R2_MIN:
            why.append("R^2 %.3f < 0.8" % fit["r2"])
    if fit["span"] < SPAN_MIN:
        why.append("chamber span %.1f C < 10" % fit["span"])
    return not why, "; ".join(why)


# --- log ----------------------------------------------------------------------
def cycle_script(n, x, y, z, probe_cmd, half=1.0):
    return "\n".join([
        "G90", "G0 Z%.2f F600" % z, "G0 X%.2f Y%.2f F6000" % (x, y),
        probe_cmd, "G0 Z%.2f F600" % z,
        "LIDAR_SCAN NAME=zdrift_%d X=%.2f Y0=%.2f Y1=%.2f" % (
            n, x, y - half, y + half)])


def _module_temp(lidar):
    for d in (lidar, lidar.get("last_result")):
        if isinstance(d, dict):
            for k in ("module_temp", "temp"):
                if _num(d.get(k)) is not None:
                    return _num(d[k])
    return None


def sample(a, n, opener=None, now=time.time):
    """One cycle: G-code, then the status -> the log record."""
    call(a.moonraker, "/printer/gcode/script",
         {"script": cycle_script(n, a.spot[0], a.spot[1], a.z, a.probe_cmd)},
         api_key=a.api_key, opener=opener)
    st = query(a.moonraker, [a.probe_object, "lidar", "heater_bed",
                             "extruder", a.chamber], a.api_key, opener)
    probe = st.get(a.probe_object) or {}
    lidar = st.get("lidar") or {}
    bed = st.get("heater_bed") or {}
    ext = st.get("extruder") or {}
    return {"t": round(now(), 3), "n": n,
            "bed": _num(bed.get("temperature")),
            "bed_tgt": _num(bed.get("target")),
            "chamber": _num((st.get(a.chamber) or {}).get("temperature")),
            "probe_z": _num(probe.get("last_z_result")),
            "lidar": lidar, "module_temp": _module_temp(lidar),
            "extruder": _num(ext.get("temperature"))}


def log(a, opener=None, sleep=time.sleep, now=time.time, err=sys.stderr):
    with open(a.out, "a") as f:
        for n in range(a.cycles):
            t0 = time.monotonic()
            try:
                rec = sample(a, n, opener, now)
            except NeedsHuman:
                raise
            except MoonrakerError as e:
                print("spike_zdrift: cycle %d failed: %s" % (n, e), file=err)
            else:
                f.write(json.dumps(rec, sort_keys=True) + "\n")
                f.flush()
                if n == 0:
                    lr = rec["lidar"].get("last_result")
                    print("lidar status keys: %s; last_result keys: %s"
                          % (sorted(rec["lidar"]), sorted(lr)
                             if isinstance(lr, dict) else lr))
                print("%d: bed %s chamber %s probe_z %s" % (
                    n, rec["bed"], rec["chamber"], rec["probe_z"]))
            if n + 1 < a.cycles:
                sleep(max(0.0, a.interval - (time.monotonic() - t0)))


def _xy(s):
    try:
        x, y = (float(v) for v in s.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("X,Y expected")
    return x, y


def _parse(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="mode", required=True)
    lg = sub.add_parser("log")
    lg.add_argument("--moonraker", required=True, help="Moonraker URL")
    lg.add_argument("--cycles", type=int, required=True)
    lg.add_argument("--interval", type=float, default=120.0, help="s")
    lg.add_argument("--chamber", default="temperature_sensor chamber_temp",
                    help="chamber temperature object")
    lg.add_argument("--out", default="zdrift.jsonl", help="log (appended)")
    lg.add_argument("--spot", type=_xy, default=(150.0, 150.0),
                    help="home spot X,Y (default 150,150)")
    lg.add_argument("--z", type=float, default=5.0, help="travel Z")
    lg.add_argument("--probe-cmd", default="PROBE")
    lg.add_argument("--probe-object", default="probe")
    lg.add_argument("--api-key-env", default="",
                    help="name of the environment variable with the API key")
    ft = sub.add_parser("fit")
    ft.add_argument("log")
    ft.add_argument("--lidar-key", default="",
                    help="dotted path of the LiDAR value in the lidar status")
    a = p.parse_args(argv)
    if a.mode == "log" and (a.cycles < 1 or a.interval < 0):
        p.error("--cycles must be >= 1 and --interval >= 0")
    return a


def _show(name, f):
    s = dict(f)
    if s["slope"] is not None:
        s["slope_um_per_C"] = round(s["slope"] * 1000, 2)
    print("%s: %s" % (name, json.dumps(s, sort_keys=True)))


def main(argv=None, opener=None, sleep=time.sleep, environ=None):
    a = _parse(sys.argv[1:] if argv is None else argv)
    if a.mode == "fit":
        try:
            with open(a.log) as fh:
                recs = [json.loads(x) for x in fh if x.strip()]
        except (OSError, ValueError) as e:
            print("spike_zdrift: %s" % (e,), file=sys.stderr)
            return 1
        f = fit_records(recs)
        _show("probe_z vs chamber", f)
        if a.lidar_key:
            _show("lidar vs chamber", fit_records(recs, "lidar." + a.lidar_key))
        _show("probe_z vs module_temp", fit_records(recs, against="module_temp"))
        ok, why = go(f)
        print("FL9: %s%s" % ("GO" if ok else "NO-GO", "" if ok else
                             " (" + why + ")"))
        return 0
    environ = os.environ if environ is None else environ
    a.api_key = environ.get(a.api_key_env, "") if a.api_key_env else ""
    try:
        log(a, opener, sleep)
    except NeedsHuman as e:
        print("spike_zdrift: %s" % (e,), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
