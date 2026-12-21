#!/usr/bin/env python3
"""OrcaSlicer 2.4 user presets for this K1 Max (Simple AF + Kalico, Microprobe +
load cells, glass bed, 2026-09-28 tuning).

    python3 make_profiles.py [OUT_DIR]

writes machine/, process/ and filament/ JSON and the import zip into OUT_DIR
(default: this folder). Importing the module has no side effects: the build_*
functions return the presets in memory, and main() writes them.

Inputs: the tables in this file and base/creality_k1max.json, a frozen
snapshot of Creality's K1 Max system printers (updated by hand only)."""
import argparse, copy, json, math, os, re, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
BASE_FILE = os.path.join(HERE, "base", "creality_k1max.json")
LEARNED_FILE = os.path.join(HERE, "learned", "filament_store_export.json")
ZIP_NAME = "K1Max-Tuned-OrcaSlicer-profiles.zip"
KINDS = ("machine", "process", "filament")
ZIP_DATE = (1980, 1, 1, 0, 0, 0)

# Moonraker upload target of every printer; for another printer change it here
PRINT_HOST = "10.0.1.28:7125"
VERSION = "2.3.2.75"          # preset format version of the user's existing presets
BRAND = "K1 Max Tuned"

# per-nozzle machine + process parameters
NOZZLES = {
    # parent system printer, layer heights, first layer, retraction, z-hop,
    # speeds: outer, inner, sparse, solid, top, gap, bridge, support, first layer
    0.2: dict(parent="Creality K1 Max (0.4 nozzle)",
              layers=[0.04, 0.06, 0.08, 0.10, 0.12, 0.14], first=0.12,
              retract=0.8, zhop=0.2, walls=3, generator="arachne",
              top=0.7, bottom=0.5, efc=0.10,
              speed=(100, 150, 150, 120, 80, 80, 20, 80, 30),
              accel=dict(outer=4000, inner=6000, top=2500, default=8000, travel=12000)),
    0.4: dict(parent="Creality K1 Max (0.4 nozzle)",
              layers=[0.06, 0.08, 0.12, 0.16, 0.20, 0.24, 0.28, 0.32], first=0.20,
              retract=0.8, zhop=0.4, walls=2, generator="classic",
              top=1.0, bottom=0.6, efc=0.15,
              speed=(200, 300, 270, 250, 200, 250, 30, 150, 60),
              accel=dict(outer=5000, inner=8000, top=3000, default=10000, travel=12000)),
    0.6: dict(parent="Creality K1 Max (0.6 nozzle)",
              layers=[0.12, 0.18, 0.24, 0.30, 0.36, 0.42], first=0.30,
              retract=1.0, zhop=0.4, walls=2, generator="classic",
              top=1.2, bottom=0.8, efc=0.20,
              speed=(150, 200, 200, 180, 150, 150, 30, 120, 50),
              accel=dict(outer=5000, inner=8000, top=3000, default=10000, travel=12000)),
    0.8: dict(parent="Creality K1 Max (0.8 nozzle)",
              layers=[0.16, 0.24, 0.32, 0.40, 0.48, 0.56], first=0.40,
              retract=1.2, zhop=0.5, walls=2, generator="classic",
              top=1.4, bottom=1.0, efc=0.20,
              speed=(120, 150, 150, 150, 120, 120, 25, 100, 40),
              accel=dict(outer=4000, inner=6000, top=3000, default=8000, travel=12000)),
    1.0: dict(parent="Creality K1 Max (0.8 nozzle)",
              layers=[0.20, 0.30, 0.40, 0.50, 0.60, 0.70], first=0.50,
              retract=1.4, zhop=0.6, walls=2, generator="classic",
              top=1.6, bottom=1.2, efc=0.20,
              speed=(100, 120, 120, 120, 100, 100, 20, 80, 35),
              accel=dict(outer=4000, inner=6000, top=3000, default=8000, travel=12000)),
}

def fmt(x):
    return ("%.3f" % x).rstrip("0").rstrip(".")

def printer_name(n):
    return f"{BRAND} ({n:.1f} nozzle)"

def label(h, n):
    r = h / n
    if r <= 0.2:  return "Extra Fine"
    if r <= 0.3:  return "Fine"
    if r <= 0.45: return "Optimal"
    if r <= 0.55: return "Standard"
    if r <= 0.65: return "Draft"
    if r < 0.75:  return "Extra Draft"
    return "Max"

# speed tiers: multipliers on each nozzle's speeds / accelerations.
# Balanced keeps the original profile names, so existing selections still work.
TIERS = {
    # name:      outer, other speeds, travel, accel: outer, inner, top, default, travel
    "Precision": dict(outer=0.5, speed=0.6, travel=400, acc=(0.5, 0.5, 0.5, 0.5, 0.67)),
    "Balanced":  dict(outer=1.0, speed=1.0, travel=500, acc=(1.0, 1.0, 1.0, 1.0, 1.0)),
    # full speed where it doesn't show (infill, inner walls, travel); the outer
    # wall stays gentle, at the input shaper acceleration limit
    "Fast":      dict(outer=1.2, speed=2.0, travel=800, acc=(1.0, 1.75, 1.0, 2.0, 1.67)),
}
MAX_SPEED = 800
# Precision caps every feature at this melt rate (mm3/s): fully melted plastic
# and good layer bonding, which matters most on big nozzles
QUALITY_FLOW = 10
MAX_ACCEL = 20000

# filament presets (defined before tier_makes_sense, which reads them)
MATERIALS = {
    # Kalico MPC feed-forward uses density/heat capacity; M141 sets the
    # temperature at which the chamber fan starts (pellcorp temperature_fan)
    "PLA":  dict(parent="Creality Generic PLA @K1-all", nozzle=220, bed=60, density=1.25, heat=1.8,
                 vol=20, pa=0.04, chamber=35, aux=70, fan=(100, 100)),
    "PETG": dict(parent="Creality Generic PETG @K1-all", nozzle=250, bed=70, density=1.27, heat=1.8,
                 vol=12, pa=0.046, chamber=40, aux=0, fan=(30, 80)),
    # PLA variants
    "PLA Rapid": dict(parent="Creality Generic PLA High Speed @K1-all", nozzle=225, bed=60, density=1.24, heat=1.8,
                 vol=23, pa=0.04, chamber=35, aux=70, fan=(100, 100)),
    "PLA Silk": dict(parent="Creality Generic PLA Silk @K1-all", nozzle=220, bed=60, density=1.24, heat=1.8,
                 vol=8, pa=0.04, chamber=35, aux=70, fan=(100, 100)),
    "PLA+":     dict(parent="Creality Generic PLA @K1-all", nozzle=225, bed=60, density=1.24, heat=1.8,
                 vol=18, pa=0.04, chamber=35, aux=70, fan=(100, 100)),
    "PLA Matte": dict(parent="Creality Generic PLA Matte @K1-all", nozzle=220, bed=60, density=1.24, heat=1.8,
                 vol=18, pa=0.04, chamber=35, aux=70, fan=(100, 100)),
    # PETG variants (Creality has none; Rapid = the Elegoo Rapid PETG that printed the Benchy).
    # Max flow: the stock hotend can't melt PETG at 18mm3/s (large solid layers
    # got gaps on layer 2, 2026-09-29), so these are safe values; measure yours
    # with Orca's max volumetric speed test
    # PA 0.046: Orca PA test on PETG Rapid, 0.4 nozzle, 2026-09-28 (0.040-0.052 all looked good)
    "PETG Rapid": dict(parent="Creality Generic PETG @K1-all", nozzle=250, bed=70, density=1.27, heat=1.8,
                 vol=14, pa=0.046, chamber=40, aux=0, fan=(30, 80)),
    "PETG Silk": dict(parent="Creality Generic PETG @K1-all", nozzle=245, bed=70, density=1.27, heat=1.8,
                 vol=8, pa=0.046, chamber=40, aux=0, fan=(30, 60)),
    "PETG+":    dict(parent="Creality Generic PETG @K1-all", nozzle=245, bed=70, density=1.27, heat=1.8,
                 vol=12, pa=0.046, chamber=40, aux=0, fan=(30, 80)),
    "PETG Matte": dict(parent="Creality Generic PETG @K1-all", nozzle=245, bed=70, density=1.27, heat=1.8,
                 vol=11, pa=0.046, chamber=40, aux=0, fan=(30, 70)),
    # for the Speed Benchy processes: fast PLA pushed to the stock K1 hotend's
    # rated maximum (32mm3/s, needs 255C), every fan flat out, 1s layer time
    "PLA Speed Benchy": dict(parent="Creality Generic PLA High Speed @K1-all", nozzle=255, bed=60, density=1.24, heat=1.8,
                 vol=32, pa=0.03, chamber=35, aux=100, fan=(100, 100),
                 printers=[printer_name(0.4), printer_name(0.8), printer_name(1.0)],
                 extra={"nozzle_temperature_initial_layer": ["250"], "slow_down_layer_time": ["1"],
                        "slow_down_min_speed": ["20"], "close_fan_the_first_x_layers": ["1"]}),
    "ABS":  dict(parent="Creality Generic ABS @K1-all", nozzle=260, bed=100, density=1.04, heat=1.6,
                 vol=16, pa=0.04, chamber=60, aux=0, fan=(0, 30), chamber_soak=45),
    "ASA":  dict(parent="Creality Generic ASA @K1-all", nozzle=260, bed=100, density=1.07, heat=1.6,
                 vol=16, pa=0.04, chamber=60, aux=0, fan=(0, 30), chamber_soak=45),
}

# ---------------------------------------------------------------- learned values
# The printer's export of what it learned per filament and nozzle
# (FILAMENT_STORE_EXPORT, contract "filament_store export" of the master plan):
#   {"version": 1, "exported": "<ISO date>",
#    "filaments": {"<store key>|<nozzle %.1f>": {"pa": float|null,
#                  "flow": float|null, "z_offset": ..., "shrink_pct": ...}}}
# Old keys without "|<nozzle>" are the 0.4 nozzle. Only pa and flow are used.
PA_RANGE = (0.0, 0.2)
FLOW_RANGE = (0.8, 1.2)     # FLOW_MIN, FLOW_MAX in custom/filament_store.py
_EXPORTED_RE = re.compile(r"^[0-9A-Za-z:.+\- ]{1,40}$")

class Learned(dict):
    """learned[store_name][nozzle] = {"pa": float|None, "flow": float|None},
    plus the export's date as .exported ("" when unknown)."""
    exported = ""

def store_key(name):
    """The printer's key of a filament name (filament_store.filament_key):
    spaces as "_", quotes removed."""
    return str(name).replace(" ", "_").replace('"', "").replace("'", "")

def split_key(key):
    """(store name, nozzle) of an export key: split at the last "|" when the
    text after it is a finite number, else an old key of the 0.4 nozzle.
    Names themselves contain "@" (PLA_@K1_Max_Tuned), so "@" never splits."""
    name, sep, nozzle = key.rpartition("|")
    if sep and name:
        try:
            n = float(nozzle)
        except ValueError:
            n = None
        if n is not None and math.isfinite(n):
            return name, n
    return key, 0.4

def _value(key, entry, field, lo, hi, warnings):
    """entry[field] when it is a finite number within [lo, hi], else None
    (with a warning unless it is missing or null)."""
    v = entry.get(field)
    if v is None:
        return None
    f = math.nan
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            f = float(v)
        except OverflowError:   # an int beyond float
            pass
    if not (math.isfinite(f) and lo <= f <= hi):
        warnings.append(f"{key}: {field} {str(v)[:40]!r} is not a number in {lo}..{hi}, dropped")
        return None
    return f

def parse_export(data):
    """(Learned, warnings) from the parsed export. Bad values, unknown
    nozzles and odd entries are dropped with a warning; a file that is not
    an export at all raises ValueError."""
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    version = data.get("version")
    if isinstance(version, bool) or version != 1:
        raise ValueError(f"version {version!r}, expected 1")
    filaments = data.get("filaments")
    if not isinstance(filaments, dict):
        raise ValueError('"filaments" is not an object')
    warnings = []
    learned = Learned()
    exported = data.get("exported")
    if isinstance(exported, str) and _EXPORTED_RE.fullmatch(exported):
        learned.exported = exported
    elif exported is not None:
        warnings.append(f"exported {str(exported)[:40]!r} is not a date, ignored")
    found = {}          # (name, nozzle) -> (is new-style key, key, values)
    for key in sorted(filaments):
        entry = filaments[key]
        if not isinstance(entry, dict):
            warnings.append(f"{key}: not an object, skipped")
            continue
        name, nozzle = split_key(key)
        known = [n for n in NOZZLES if abs(n - nozzle) < 0.01]
        if not known:
            warnings.append(f"{key}: no {nozzle:g} nozzle preset, skipped")
            continue
        values = {"pa": _value(key, entry, "pa", *PA_RANGE, warnings),
                  "flow": _value(key, entry, "flow", *FLOW_RANGE, warnings)}
        if values["pa"] is None and values["flow"] is None:
            continue
        new = name != key
        slot = (name, known[0])
        if slot in found:
            old_new, old_key, _ = found[slot]
            if old_new and not new:
                warnings.append(f"{key}: {old_key} is newer, {key} ignored")
                continue
            warnings.append(f"{old_key}: {key} is newer, {old_key} ignored" if new and not old_new
                            else f"{old_key}: {key} is the same filament and nozzle, {old_key} ignored")
        found[slot] = (new, key, values)
    for (name, nozzle), (_, _, values) in sorted(found.items()):
        learned.setdefault(name, {})[nozzle] = values
    return learned, warnings

def load_learned(path=LEARNED_FILE):
    """The printer's export as parsed JSON (not validated: parse_export does
    that), or None when there is no export file."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ValueError(f"{path}: {e}") from None
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as e:     # JSONDecodeError and UnicodeDecodeError
        raise ValueError(f"{path}: not valid JSON: {e}") from None

def learned_input(path=LEARNED_FILE):
    """(Learned or None, warnings) from the export file at path. ValueError
    naming the path when the file is not a valid export."""
    raw = load_learned(path)
    if raw is None:
        return None, []
    try:
        return parse_export(raw)
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from None

def fmt_pa(x):
    return ("%.4f" % x).rstrip("0").rstrip(".")

def pa_gcode(default_pa, by_nozzle):
    """The filament's one SET_PRESSURE_ADVANCE line: default_pa, with an Orca
    {if} branch for each nozzle in by_nozzle ({nozzle: pa}) whose PA differs
    from it, in nozzle order."""
    d = fmt_pa(default_pa)
    branches = [(n, fmt_pa(pa)) for n, pa in sorted(by_nozzle.items()) if fmt_pa(pa) != d]
    if not branches:
        return "SET_PRESSURE_ADVANCE ADVANCE=" + d
    g = "".join("{%s nozzle_diameter[0]==%.1f}%s" % ("if" if i == 0 else "elsif", n, pa)
                for i, (n, pa) in enumerate(branches))
    return "SET_PRESSURE_ADVANCE ADVANCE=" + g + "{else}" + d + "{endif}"

def notes_text(by_nozzle, exported):
    """The filament's notes on what the printer learned ({nozzle: {"pa",
    "flow"}}); the flow is shown only, the printer applies it itself."""
    lines = ["Learned on the printer (filament_store export%s):" % (" " + exported if exported else "")]
    for n, v in sorted(by_nozzle.items()):
        parts = []
        if v.get("pa") is not None:
            parts.append("PA " + fmt_pa(v["pa"]))
        if v.get("flow") is not None:
            parts.append("flow %s (printer applies M221 S%.1f)" % (fmt_pa(v["flow"]), 100.0 / v["flow"]))
        if parts:
            lines.append("%.1f nozzle: %s" % (n, ", ".join(parts)))
    return "\n".join(lines)

def tier_makes_sense(n, h, tier, nozzle):
    """As few profiles as possible: a tier only where it changes the print.
    Fast: only where it makes the main extrusion (inner walls + infill) at least
    15% faster after Orca's flow cap (speed <= max volumetric speed / line
    width / layer height), judged with the fastest filament. On a 120x120x30
    block that is -31..-43% print time; elsewhere it was under 11%.
    Precision: detail to standard layers (up to half the nozzle size) on the
    0.4-1.0 nozzles; it caps the melt rate at QUALITY_FLOW, so on big nozzles
    it is much slower than Balanced (which runs at the hotend's limit). The 0.2
    nozzle never gets near that flow, its Balanced is already slow."""
    if tier == "Balanced":
        return True
    if tier == "Precision":
        return n in (0.4, 0.6, 0.8, 1.0) and h / n <= 0.5
    flow = max(m["vol"] for k, m in MATERIALS.items() if k != "PLA Speed Benchy")
    inner, sparse = nozzle["speed"][1:3]
    def main(t):
        f = TIERS[t]["speed"]
        cap = flow / (n * 1.125 * h)
        return (min(inner * f, MAX_SPEED, cap) + min(sparse * f, MAX_SPEED, cap)) / 2
    return main("Fast") >= 1.15 * main("Balanced")

def process_name(h, n, tier="Balanced"):
    t = "" if tier == "Balanced" else f" {tier}"
    return f"{h:.2f}mm {label(h, n)}{t} @{BRAND} {n:.1f}"

# PROFILE= of START_PRINT: the date of these presets. Bump it whenever the
# generated presets change (the printer records it in the start report).
PRESET_DATE = "2026-12-21"

# START_PRINT parameters (the contract with the printer's macros), in order.
# The string values are double-quoted (names and plate types contain spaces),
# so filament and plate names must not contain '"'. NOZZLE and PLATE let the
# printer refuse a wrong nozzle or plate; FILAMENT_NAME is the key of the
# filament's saved PA/flow; FIRST_LAYER_HEIGHT and PRINT_MIN/MAX drive the
# first-layer check and put the purge line outside the print.
START_PARAMS = {
    "EXTRUDER_TEMP": "[nozzle_temperature_initial_layer]",
    "BED_TEMP": "[bed_temperature_initial_layer_single]",
    "CHAMBER_TEMP": "[overall_chamber_temperature]",
    "PROFILE": f'"{PRESET_DATE}"',
    "FILAMENT_NAME": '"{filament_settings_id[initial_tool]}"',
    "FILAMENT_TYPE": '"{filament_type[initial_tool]}"',
    "FIRST_LAYER_HEIGHT": "[initial_layer_print_height]",
    "PRINT_MIN": "{first_layer_print_min[0]},{first_layer_print_min[1]}",
    "PRINT_MAX": "{first_layer_print_max[0]},{first_layer_print_max[1]}",
    "NOZZLE": "[nozzle_diameter]",
    "PLATE": '"{curr_bed_type}"',
}

START_GCODE = (
    "; START_PRINT: chamber heat soak (ABS/ASA), adaptive glass soak, hot Z\n"
    "; re-home, adaptive mesh, nozzle deep clean, true zero touch, line purge\n"
    "SET_PRINT_STATS_INFO TOTAL_LAYER=[total_layer_count]\n"
    "START_PRINT " + " ".join(f"{k}={v}" for k, v in START_PARAMS.items()) + "\n"
    "M83\n"
    "G92 E0"
)
# layer_num is 0-based: layer_num == 1 is the second layer, after the first
# one is down (the printer's first-layer check runs there)
LAYER_GCODE = (";AFTER_LAYER_CHANGE\n;[layer_z]\nG92 E0\n"
               "SET_PRINT_STATS_INFO CURRENT_LAYER={layer_num + 1}\n"
               "{if layer_num == 1}_FIRST_LAYER_AFTER{endif}")

_START_PARAM_RE = re.compile(r'(\w+)=("[^"]*"|\S+)')

def parse_start_print(gcode):
    """{param: value} of the single START_PRINT line in gcode, in order, with
    quoted values kept in their quotes. ValueError unless there is exactly
    one START_PRINT line."""
    lines = [l for l in gcode.split("\n") if l.split(" ", 1)[0] == "START_PRINT"]
    if len(lines) != 1:
        raise ValueError(f"{len(lines)} START_PRINT lines")
    return dict(_START_PARAM_RE.findall(lines[0][len("START_PRINT"):]))

BED_AREA = ["0x0", "300x0", "300x287", "286x287", "286x300", "19x300", "19x292", "0x292"]
BED_EXCLUDE = ["130x293", "170x293", "170x300", "130x300"]

# The machine keys our printers set themselves; everything else comes from the
# Creality parent in the base snapshot, which must not contain these keys.
MACHINE_OVERRIDE_KEYS = (
    "type", "name", "inherits", "from", "instantiation", "version",
    "printer_settings_id", "printer_variant", "print_host", "printer_agent", "printer_extruder_id",
    "printer_extruder_variant", "nozzle_diameter", "min_layer_height",
    "max_layer_height", "retraction_length", "retraction_speed",
    "deretraction_speed", "z_hop", "printable_area", "bed_exclude_area",
    "machine_start_gcode", "machine_end_gcode", "layer_change_gcode",
    "change_filament_gcode", "machine_pause_gcode", "thumbnails",
    "thumbnails_format", "default_print_profile", "default_filament_profile",
)

def load_base(path=BASE_FILE):
    """Parent printer name -> full settings of that Creality system printer
    (its whole inherits chain, frozen in base/creality_k1max.json), so our
    printers can be standalone: then Creality's own process presets don't
    show up in their dropdowns (the 0.2 printer offered 0.4-nozzle presets).
    The snapshot is frozen on purpose: a refresh from a local Orca install
    would silently change every printer. Update it by hand only."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)["parents"]

# ---------------------------------------------------------------- machines
user_host = {
    "print_host": PRINT_HOST,
    "printer_agent": "moonraker",
    "printer_extruder_id": ["1"],
    "printer_extruder_variant": ["Direct Drive Standard"],
}

def build_machines(base):
    out = {}
    for n, p in NOZZLES.items():
        name = printer_name(n)
        out[f"machine/{name}.json"] = {
            **base[p["parent"]],
            "type": "machine",
            "name": name,
            "inherits": "",
            "from": "User",
            "instantiation": "true",
            "version": VERSION,
            "printer_settings_id": name,
            # Orca matches nozzle-specific presets on this; the parents carry
            # the parent's nozzle (0.4 on the 0.2 printer, 0.8 on the 1.0)
            "printer_variant": "%.1f" % n,
            **user_host,
            "nozzle_diameter": [fmt(n)],
            "min_layer_height": [fmt(p["layers"][0])],
            "max_layer_height": [fmt(p["layers"][-1])],
            "retraction_length": [fmt(p["retract"])],
            "retraction_speed": ["40"],
            "deretraction_speed": ["40"],
            "z_hop": [fmt(p["zhop"])],
            # keep-out: the Microprobe (20.3mm behind the nozzle) hits the Z rod
            # housings at the back. Corners cut from the bed (Orca checks the
            # outline), the middle notch as the excluded area. Same zones as
            # [keep_out] in tuning.cfg.
            "printable_area": BED_AREA,
            "bed_exclude_area": BED_EXCLUDE,
            "machine_start_gcode": START_GCODE,
            "machine_end_gcode": "END_PRINT",
            "layer_change_gcode": LAYER_GCODE,
            "change_filament_gcode": "M600",
            "machine_pause_gcode": "PAUSE",
            "thumbnails": ["96x96", "300x300"],
            "thumbnails_format": "PNG",
            "default_print_profile": process_name(min(p["layers"], key=lambda h: abs(h / n - 0.5)), n),
            "default_filament_profile": [f"PETG @{BRAND}"],
        }
    return out

# ---------------------------------------------------------------- processes
def build_processes():
    out = {}
    for n, p, h, tier in [(n, p, h, t) for n, p in NOZZLES.items() for h in p["layers"] for t in TIERS
                          if tier_makes_sense(n, h, t, p)]:
        T = TIERS[tier]
        def sp(v, f=T["speed"], width=n * 1.125):
            v = min(MAX_SPEED, v * f)
            if tier == "Precision":
                v = min(v, QUALITY_FLOW / (width * h))
            return str(max(10, round(v)))
        ac = lambda v, f: str(min(MAX_ACCEL, int(round(v * f / 100.0) * 100)))
        outer, inner, sparse, solid, top_s, gap, bridge, support, first = p["speed"]
        a = p["accel"]
        fine = h / n <= 0.3
        name = process_name(h, n, tier)
        out[f"process/{name}.json"] = {
            "type": "process",
            "name": name,
            "inherits": "0.20mm Standard @Creality K1Max (0.4 nozzle)",
            "from": "User",
            "instantiation": "true",
            "version": VERSION,
            "print_settings_id": name,
            "compatible_printers": [printer_name(n)],
            "compatible_printers_condition": "",
            "layer_height": fmt(h),
            "initial_layer_print_height": fmt(p["first"]),
            # line widths relative to the nozzle
            "line_width": fmt(n * 1.05),
            "outer_wall_line_width": fmt(n * 1.05),
            "inner_wall_line_width": fmt(n * 1.125),
            "sparse_infill_line_width": fmt(n * 1.125),
            "internal_solid_infill_line_width": fmt(n * 1.05),
            "top_surface_line_width": fmt(n * 1.0),
            "support_line_width": fmt(n * 1.0),
            "initial_layer_line_width": fmt(n * 1.25),
            # shells
            "wall_loops": str(p["walls"]),
            "wall_generator": p["generator"],
            # 0.2: gap fill between walls fails in Orca 2.4.2 (negative line
            # spacing on e.g. Benchy at 0.06/0.08); Arachne covers those gaps
            "gap_fill_target": "topbottom" if n == 0.2 else "everywhere",
            "top_shell_layers": "3",
            "top_shell_thickness": fmt(p["top"]),
            "bottom_shell_layers": "3",
            "bottom_shell_thickness": fmt(p["bottom"]),
            "elefant_foot_compensation": fmt(p["efc"]),
            # speeds; the filament's max volumetric speed caps the big nozzles
            "outer_wall_speed": sp(outer * (0.75 if fine else 1), T["outer"], n * 1.05),
            "inner_wall_speed": sp(inner),
            "sparse_infill_speed": sp(sparse),
            "internal_solid_infill_speed": sp(solid, width=n * 1.05),
            "top_surface_speed": sp(top_s, width=n * 1.0),
            "gap_infill_speed": sp(gap, width=n * 1.0),
            "bridge_speed": str(bridge),
            "support_speed": sp(support),
            "support_interface_speed": sp(support * 0.6),
            "initial_layer_speed": str(first),
            "initial_layer_infill_speed": str(first),
            "travel_speed": str(T["travel"]),
            # input shaper: X 3hump_ei 77.6Hz, Y ei 52Hz -> Klipper suggests
            # <= ~4400-5800 mm/s^2 for crisp corners, so keep walls around there
            "default_acceleration": ac(a["default"], T["acc"][3]),
            "outer_wall_acceleration": ac(a["outer"], T["acc"][0]),
            "inner_wall_acceleration": ac(a["inner"], T["acc"][1]),
            "top_surface_acceleration": ac(a["top"], T["acc"][2]),
            "travel_acceleration": ac(a["travel"], T["acc"][4]),
            "initial_layer_acceleration": "1000",
            "bridge_acceleration": "50%",
            # jerk 0 = Orca emits no SQUARE_CORNER_VELOCITY, so the printer's 5
            # (what the input shaper was tuned with) stays; Creality's 20 overrode it
            "default_jerk": "0", "outer_wall_jerk": "0", "inner_wall_jerk": "0",
            "infill_jerk": "0", "top_surface_jerk": "0", "initial_layer_jerk": "0",
            "travel_jerk": "0",
            # ACCEL_TO_DECEL is obsolete in Kalico (minimum_cruise_ratio instead)
            "accel_to_decel_enable": "0",
            # supports
            "support_top_z_distance": fmt(max(h, 0.1)),
            "support_bottom_z_distance": fmt(max(h, 0.1)),
            "support_object_xy_distance": fmt(n * 0.875),
            # Klipper [gcode_arcs] resolution is 1.0mm, which would facet small
            # arcs; let Orca emit fine line segments instead
            "enable_arc_fitting": "0",
            # object outlines drive the adaptive bed mesh and object exclusion
            "gcode_label_objects": "1",
            "exclude_object": "1",
            "filename_format": "{input_filename_base}_" + f"{n:.1f}" + "n_{layer_height}mm_{filament_type[initial_tool]}_{print_time}.gcode",
        }
    out.update(build_speed_benchy(out))
    return out

# ---------------------------------------------------------------- speed benchy
# Speed 3DBenchy with the "PLA Speed Benchy" filament. On the 0.4 the path
# length (not the flow) is the limit, so it prints extra-wide 0.55mm lines.
SPEED_BENCHY = {0.4: 0.32, 0.8: 0.48, 1.0: 0.60}

def build_speed_benchy(processes):
    """The Speed Benchy processes, each a copy of the Balanced process of its
    layer height (from processes, the in-memory build)."""
    out = {}
    for n, h in SPEED_BENCHY.items():
        base = copy.deepcopy(processes[f"process/{process_name(h, n)}.json"])
        # name starts with letters so Orca sorts these below all the layer heights
        name = f"Speed Benchy {h:.2f}mm @{BRAND} {n:.1f}"
        v = "600"
        base.update({
            "name": name, "print_settings_id": name,
            "outer_wall_speed": v, "inner_wall_speed": v, "sparse_infill_speed": v,
            "internal_solid_infill_speed": v, "top_surface_speed": v, "gap_infill_speed": v,
            "travel_speed": "800",
            "default_acceleration": "20000", "outer_wall_acceleration": "20000",
            "inner_wall_acceleration": "20000", "top_surface_acceleration": "20000",
            "travel_acceleration": "20000",
            "wall_loops": "2", "sparse_infill_density": "10%", "sparse_infill_pattern": "lightning",
            "top_shell_layers": "3", "top_shell_thickness": "0",
            "bottom_shell_layers": "2", "bottom_shell_thickness": "0",
            # the first layer stays gentle so it sticks
            "initial_layer_speed": "80", "initial_layer_infill_speed": "120",
            "initial_layer_acceleration": "5000",
            "brim_type": "no_brim", "skirt_loops": "0", "only_one_wall_top": "1",
        })
        if n == 0.4:
            # wider lines = fewer passes; the curvy hull never reaches 600mm/s anyway
            for k in ("line_width", "outer_wall_line_width", "inner_wall_line_width",
                      "sparse_infill_line_width", "internal_solid_infill_line_width",
                      "top_surface_line_width"):
                base[k] = "0.55"
            for k in ("outer_wall_speed", "inner_wall_speed", "sparse_infill_speed",
                      "internal_solid_infill_speed", "top_surface_speed", "gap_infill_speed"):
                base[k] = "800"
        out[f"process/{name}.json"] = base
    return out

# ---------------------------------------------------------------- filaments
def build_filaments(learned=None, warnings=None):
    """The filament presets, with what the printer learned (Learned or a
    plain {store name: {nozzle: {"pa", "flow"}}}) merged in: PA per nozzle in
    the start G-code, flow only as notes. Learned names that match no preset
    are reported in warnings and never become presets."""
    learned = learned or {}
    exported = getattr(learned, "exported", "")
    out = {}
    all_printers = [printer_name(n) for n in NOZZLES]
    names = {store_key(f"{mat} @{BRAND}") for mat in MATERIALS}
    if warnings is not None:
        warnings.extend(f"{k}: no generated preset, not merged" for k in sorted(learned) if k not in names)
    for mat, m in MATERIALS.items():
        name = f"{mat} @{BRAND}"
        bed = str(m["bed"])
        mine = {n: v for n, v in learned.get(store_key(name), {}).items()
                if v.get("pa") is not None or v.get("flow") is not None}
        pa = {n: v["pa"] for n, v in mine.items() if v.get("pa") is not None}
        default_pa = pa.pop(0.4, m["pa"])
        out[f"filament/{name}.json"] = {
            "type": "filament",
            "name": name,
            "inherits": m["parent"],
            "from": "User",
            "instantiation": "true",
            "version": VERSION,
            "filament_settings_id": [name],
            "compatible_printers": m.get("printers", all_printers),
            "compatible_printers_condition": "",
            "nozzle_temperature": [str(m["nozzle"])],
            "nozzle_temperature_initial_layer": [str(m["nozzle"])],
            "hot_plate_temp": [bed], "hot_plate_temp_initial_layer": [bed],
            "textured_plate_temp": [bed], "textured_plate_temp_initial_layer": [bed],
            "eng_plate_temp": [bed], "eng_plate_temp_initial_layer": [bed],
            "cool_plate_temp": [bed], "cool_plate_temp_initial_layer": [bed],
            "supertack_plate_temp": [bed], "supertack_plate_temp_initial_layer": [bed],
            "filament_density": [fmt(m["density"])],
            "filament_max_volumetric_speed": [str(m["vol"])],
            # 1: the printer applies the flow measured by LIDAR_FLOW_CALIBRATION
            # itself (M221 at START_PRINT); a ratio here would correct twice
            "filament_flow_ratio": ["1"],
            # one PA source: Orca emits none of its own, the filament start
            # G-code sets it per nozzle (pressure_advance is for display only)
            "enable_pressure_advance": ["0"],
            "pressure_advance": [fmt_pa(default_pa)],
            "fan_min_speed": [str(m["fan"][0])],
            "fan_max_speed": [str(m["fan"][1])],
            "additional_cooling_fan_speed": [str(m["aux"])],
            # Chamber Heat Soak on the printer waits for this (0 = no wait)
            "chamber_temperature": [str(m.get("chamber_soak", 0))],
            **m.get("extra", {}),
            "filament_start_gcode": ["; filament start gcode\n"
                                     f"MPC_SET HEATER=extruder FILAMENT_DENSITY={fmt(m['density'])} FILAMENT_HEAT_CAPACITY={fmt(m['heat'])}\n"
                                     f"M141 S{m['chamber']}\n"
                                     + pa_gcode(default_pa, pa)],
        }
        if mine:
            out[f"filament/{name}.json"]["filament_notes"] = [notes_text(mine, exported)]
    return out

# ---------------------------------------------------------------- output
def build_profiles(base, learned=None, warnings=None):
    """Every preset: {"machine/<name>.json": dict, "process/...", "filament/..."}.
    base is load_base(); learned is parse_export()'s result or None. Warnings
    are appended to warnings when it is a list."""
    out = {}
    out.update(build_machines(base))
    out.update(build_processes())
    out.update(build_filaments(learned, warnings))
    return out

def render_json(data):
    """The bytes of one preset file: 4-space indent, ASCII, no final newline."""
    return json.dumps(data, indent=4).encode("ascii")

def build_files(base, learned=None, warnings=None):
    return {rel: render_json(d) for rel, d in build_profiles(base, learned, warnings).items()}

def write_tree(out_dir, files):
    """Write files ({"<kind>/<name>.json": bytes}) under out_dir. JSON files in
    the kind folders that are not in files are deleted (stale presets); other
    files are never touched."""
    for kind in KINDS:
        d = os.path.join(out_dir, kind)
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            if f.endswith(".json") and f"{kind}/{f}" not in files:
                os.remove(os.path.join(d, f))
    for rel, data in sorted(files.items()):
        path = os.path.join(out_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

def write_zip(zip_path, files):
    """The import zip: flat (<preset name>.json), sorted, fixed dates and
    modes, so the same presets always give the same bytes. Written to a .tmp
    file first, so a failure never leaves a half-written zip."""
    flat = {}
    for rel, data in files.items():
        name = rel.rsplit("/", 1)[-1]
        if name in flat:
            raise ValueError(f"two presets named {name}")
        flat[name] = data
    tmp = zip_path + ".tmp"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for name in sorted(flat):
                info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = 0o644 << 16
                z.writestr(info, flat[name])
        os.replace(tmp, zip_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)

def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate the K1 Max Tuned OrcaSlicer presets and zip.")
    ap.add_argument("out_dir", nargs="?", default=HERE, metavar="OUT_DIR",
                    help="where machine/, process/, filament/ and the zip go (default: %(default)s)")
    ap.add_argument("--learned", default=LEARNED_FILE, metavar="PATH",
                    help="the printer's FILAMENT_STORE_EXPORT file, used if it exists (default: %(default)s)")
    args = ap.parse_args(argv)
    # everything is built in memory before anything is written
    try:
        learned, warnings = learned_input(args.learned)
    except ValueError as e:
        print("error:", e, "- nothing written", file=sys.stderr)
        return 1
    files = build_files(load_base(), learned, warnings)
    for w in warnings:
        print("warning:", w, file=sys.stderr)
    names = {store_key(f"{mat} @{BRAND}") for mat in MATERIALS}
    merged = [v for k, by_nozzle in (learned or {}).items() if k in names
              for v in by_nozzle.values()]
    print("learned: %d values merged into %d presets" % (
        sum((v["pa"] is not None) + (v["flow"] is not None) for v in merged),
        sum(1 for k in (learned or {}) if k in names)))
    write_tree(args.out_dir, files)
    write_zip(os.path.join(args.out_dir, ZIP_NAME), files)
    print("written to", args.out_dir)
    return 0

if __name__ == "__main__":
    sys.exit(main())
