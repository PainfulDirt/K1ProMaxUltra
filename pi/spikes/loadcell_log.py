#!/usr/bin/env python3
"""Load-cell logger for the FG11 (print mass) and FG22 (collision) spikes.

Read-only: it only sends GET requests to Moonraker, never G-code.

    python3 pi/spikes/loadcell_log.py --discover \\
        --printer http://192.168.50.2:7125
    python3 pi/spikes/loadcell_log.py --printer http://192.168.50.2:7125 \\
        --out idle-60c.jsonl --period 1.0 --duration 3600

--discover prints three lines: the JSON list of load_cell* objects, one full
query of the load cell object, and which of force_g, min_force_g,
max_force_g and tare_counts exist.

The log has one JSON object per line (the format is shared with W3's FL10):
    {"t": epoch, "ps": state, "layer": int, "fil_mm": float, "bed": temp,
     "bed_tgt": target, "fan": speed, "lc": {every numeric field}}
The API key, if needed, comes from the environment variable named by
--api-key-env; it is never printed.
"""
import argparse
import json
import os
import sys
import time

_PI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PI not in sys.path:
    sys.path.insert(0, _PI)

from k1pi import moonraker, net  # noqa: E402

SPAN_FIELDS = ("force_g", "min_force_g", "max_force_g", "tare_counts")


def _num(value):
    """value as a float when it is a number (bool is not), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def numeric_fields(status: dict) -> dict:
    """The numeric fields of an object's status; bools are left out."""
    return {k: v for k, v in sorted(status.items())
            if not isinstance(v, bool) and isinstance(v, (int, float))}


def discover(mr: moonraker.Moonraker, obj: str) -> None:
    result = mr.get("/printer/objects/list")
    objects = result.get("objects", []) if isinstance(result, dict) else []
    print(json.dumps([o for o in objects
                      if isinstance(o, str) and o.startswith("load_cell")]))
    status = mr.query({obj: None})
    print(json.dumps(status, sort_keys=True))
    lc = status.get(obj) or {}
    print(json.dumps({f: f in lc for f in SPAN_FIELDS}))


def sample(mr: moonraker.Moonraker, obj: str, fan: str) -> dict:
    status = mr.query({"print_stats": ["state", "filament_used", "info"],
                       "heater_bed": ["temperature", "target"],
                       fan: None, obj: None})
    ps = status.get("print_stats") or {}
    info = ps.get("info") or {}
    layer = _num(info.get("current_layer"))
    bed = status.get("heater_bed") or {}
    fan_status = status.get(fan) or {}
    # [fan] reports speed, [output_pin ...] reports value
    fan_speed = fan_status.get("speed", fan_status.get("value"))
    return {"t": round(time.time(), 3),
            "ps": ps.get("state"),
            "layer": int(layer) if layer is not None else 0,
            "fil_mm": _num(ps.get("filament_used")),
            "bed": _num(bed.get("temperature")),
            "bed_tgt": _num(bed.get("target")),
            "fan": _num(fan_speed),
            "lc": numeric_fields(status.get(obj) or {})}


def log(mr, obj, fan, out, period, duration, sleep) -> None:
    start = time.monotonic()
    with open(out, "a") as f:
        while True:
            t0 = time.monotonic()
            try:
                f.write(json.dumps(sample(mr, obj, fan)) + "\n")
                f.flush()
            except moonraker.MoonrakerError as e:
                print(f"loadcell_log: sample failed: {e}", file=sys.stderr)
            if duration is not None and time.monotonic() - start >= duration:
                return
            sleep(max(0.0, period - (time.monotonic() - t0)))


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--printer", required=True, help="Moonraker URL")
    p.add_argument("--api-key-env", default="",
                   help="name of the environment variable with the API key")
    p.add_argument("--out", help="JSON lines file (appended to)")
    p.add_argument("--period", type=float, default=1.0, help="seconds")
    p.add_argument("--duration", type=float, default=None,
                   help="seconds (default: until Ctrl-C)")
    p.add_argument("--discover", action="store_true")
    p.add_argument("--object", default="load_cell_probe",
                   help="load cell object (default load_cell_probe)")
    p.add_argument("--fan", default="fan",
                   help="part fan object (default fan)")
    args = p.parse_args(argv)
    if not args.discover and not args.out:
        p.error("--out is required unless --discover")
    if args.period <= 0:
        p.error("--period must be > 0")
    if args.duration is not None and args.duration < 0:
        p.error("--duration must be >= 0")
    return args


def main(argv=None, opener=None, environ=None, sleep=time.sleep) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    api_key = environ.get(args.api_key_env, "") if args.api_key_env else ""
    mr = moonraker.Moonraker(args.printer, api_key=api_key,
                             opener=opener or net.default_opener)
    try:
        if args.discover:
            discover(mr, args.object)
        else:
            log(mr, args.object, args.fan, args.out, args.period,
                args.duration, sleep)
    except moonraker.MoonrakerError as e:
        print(f"loadcell_log: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
