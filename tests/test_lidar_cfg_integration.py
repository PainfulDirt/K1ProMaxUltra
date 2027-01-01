"""W3 Wave 2 integration in tuning.cfg (Task 17): the LiDAR switches, the
pre-flight, the LiDAR soak, the mesh after a failed pre-flight, the plate
check, the purge check and _PURGE_PATCH, the layer check hook. Run from the
repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_cfg_integration.py'
"""
import configparser
import math
import re
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, ROOT, index_of,
                                load_cfg, make_printer, render)

cfg = load_cfg(*CFG_FILES)
TUNING = (ROOT / "tuning.cfg").read_text(encoding="utf-8")

BEFORE = "gcode_macro _SAF_START_PRINT_BEFORE_BED_MESH"
SOAK = "gcode_macro _GLASS_SOAK"
PROBE_SOAK = "gcode_macro _GLASS_SOAK_PROBE"
MESH = "gcode_macro _START_PRINT_BED_MESH"
AFTER = "gcode_macro _SAF_START_PRINT_AFTER_BED_MESH"
PURGE = "gcode_macro _SAF_LINE_PURGE"
PATCH = "gcode_macro _PURGE_PATCH"
LAYER = "gcode_macro _LIDAR_LAYER_CHECK"
STATS = "gcode_macro SET_PRINT_STATS_INFO"

NEW_PINS = {"LiDAR_Soak": ("lidar_soak_pin", "sw_lidar_soak"),
            "Plate_Check": ("plate_check_pin", "sw_plate_check"),
            "Purge_Check": ("purge_check_pin", "sw_purge_check"),
            "PA_Calibration": ("pa_calibration_pin", "sw_pa_calibration")}
PREFLIGHT_SWITCHES = ("LiDAR_Mesh", "LiDAR_Soak", "Plate_Check",
                      "Purge_Check", "PA_Calibration", "First_Layer_Check",
                      "First_Layer_Learn")

RAW = ('EXTRUDER_TEMP=220 BED_TEMP=60 FILAMENT_NAME="PLA @K1 Max Tuned"'
       ' PLATE="Textured PEI Plate" NOZZLE=0.4')


def tuning():
    t = configparser.RawConfigParser(strict=False,
                                     inline_comment_prefixes=(';', '#'))
    t.read_string(TUNING)
    return t


def printer(switches=None, lidar=True, extra=None):
    """The fake printer with every switch off unless named in
    `switches` ({pin: value}); lidar=False: no [lidar] object, a dict: its
    status."""
    over = {}
    for sec in cfg.sections():
        if sec.startswith("output_pin "):
            over[sec] = {"value": 0.0}
    for pin, v in (switches or {}).items():
        over["output_pin " + pin] = {"value": float(v)}
    over.update(extra or {})
    p = make_printer(cfg, over)
    if lidar is False:
        del p["lidar"]
    elif isinstance(lidar, dict):
        p["lidar"] = dict(lidar)
    return p


def lines(sec, p, params=None, rawparams=""):
    return render(cfg, sec, p, params, rawparams).lines


class SwitchTests(unittest.TestCase):
    def test_new_pins_default_off(self):
        t = tuning()
        for pin, (vpin, var) in NEW_PINS.items():
            sec = "output_pin " + pin
            self.assertIn(sec, t.sections())
            self.assertEqual(t.get(sec, "pin"), "virtual_pin:" + vpin)
            self.assertEqual(t.get(sec, "value"), "0")

    def test_new_pins_before_lidar_mesh(self):
        secs = tuning().sections()
        i = secs.index("output_pin LiDAR_Mesh")
        self.assertEqual(secs[i - 3:i], ["output_pin LiDAR_Soak",
                                         "output_pin Plate_Check",
                                         "output_pin Purge_Check"])

    def test_switches_map(self):
        t = tuning()
        m = eval(t.get("gcode_macro _SWITCHES", "variable_map"), {}, {})
        for pin, (vpin, var) in NEW_PINS.items():
            self.assertEqual(m[pin], var)
        # the old ones stay, and every mapped pin exists
        self.assertEqual(m["LiDAR_Mesh"], "sw_lidar_mesh")
        self.assertEqual(m["First_Layer_Learn"], "sw_first_layer_learn")
        self.assertEqual(len(set(m.values())), len(m))
        for pin in m:
            self.assertIn("output_pin " + pin, t.sections())

    def test_lidar_section_unchanged(self):
        # I9: no new [lidar] option (error_on_unused_config_options), the
        # service where k1max-net.env says
        self.assertEqual(sorted(tuning().options("lidar")),
                         ["dwell_margin", "dwell_settle", "service",
                          "x_dir", "x_offset", "y_offset"])
        env = dict(l.split("=", 1) for l in
                   (ROOT / "custom/k1max-net.env").read_text().splitlines()
                   if re.match(r"^[A-Z][A-Z0-9_]*=", l))
        self.assertEqual(tuning().get("lidar", "service"), "%s:%s" % (
            env["HELPER_ADDR"], env["LIDAR_SERVICE_PORT"]))


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PreflightTests(unittest.TestCase):
    def test_each_switch_runs_preflight_first(self):
        for sw in PREFLIGHT_SWITCHES:
            L = lines(BEFORE, printer({sw: 1}), {"CHAMBER_TEMP": "0"}, RAW)
            self.assertEqual(L[0], "LIDAR_PREFLIGHT " + RAW, (sw, L))
            self.assertEqual(sum(l.startswith("LIDAR_PREFLIGHT")
                                 for l in L), 1)

    def test_learn_switch_runs_preflight(self):
        # ruling 1: the correction map is keyed by the plate from the
        # pre-flight's job context
        L = lines(BEFORE, printer({"First_Layer_Learn": 1}), {}, RAW)
        self.assertEqual(L[0], "LIDAR_PREFLIGHT " + RAW)

    def test_switches_off_no_preflight(self):
        L = lines(BEFORE, printer(), {}, RAW)
        self.assertEqual(index_of(L, "LIDAR_PREFLIGHT"), -1, L)
        self.assertGreaterEqual(index_of(L, "_GLASS_SOAK"), 0, L)

    def test_no_lidar_no_preflight(self):
        L = lines(BEFORE, printer({"LiDAR_Mesh": 1}, lidar=False), {}, RAW)
        self.assertEqual(index_of(L, "LIDAR_PREFLIGHT"), -1, L)

    def test_rest_of_the_hook_kept(self):
        L = lines(BEFORE, printer({"LiDAR_Soak": 1},
                                  extra={"start_report": {}}),
                  {"CHAMBER_TEMP": "45"}, RAW)
        order = [index_of(L, k) for k in (
            "LIDAR_PREFLIGHT", "START_REPORT STEP=heat",
            "_CHAMBER_HEAT_SOAK TEMP=45", "_GLASS_SOAK", "_HOT_HOME_Z",
            "_CALIB_TWIST_IF_DUE")]
        self.assertEqual(order, sorted(order), L)
        self.assertGreaterEqual(order[0], 0, L)


HOME = (153.0, 153.0)
PROBE = {"x_offset": 0.0, "y_offset": 20.3}


def soak_printer(switches=None, lidar=True, objects=None):
    sw = {"Adaptive_Glass_Soak": 1}
    sw.update(switches or {})
    p = printer(sw, lidar, extra={
        "gcode_macro _HOMING_PARAMS": {"home_x": HOME[0], "home_y": HOME[1]},
        "exclude_object": {"objects": objects or []}})
    p["configfile"]["settings"]["probe"] = dict(PROBE)
    return p


def spots_of(line):
    m = re.search(r'SPOTS="([^"]*)"', line)
    return [tuple(float(v) for v in s.split(",")) for s in
            m.group(1).split(";")]


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class SoakTests(unittest.TestCase):
    def test_lidar_soak_replaces_probe_soak(self):
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1}))
        i = index_of(L, "LIDAR_SOAK")
        self.assertGreaterEqual(i, 0, L)
        self.assertTrue(L[i].endswith(" FORCE=0 FALLBACK=0"), L[i])
        # review fix: the probe fallback is a macro of its own, run after
        # LIDAR_SOAK (rendered then, it sees lidar.soak_failed)
        self.assertEqual(L[i + 1], "_GLASS_SOAK_PROBE FORCE=0"
                                   " IF_LIDAR_FAILED=1")
        self.assertEqual(index_of(L, "_GLASS_SOAK_STEP"), -1, L)
        self.assertEqual(index_of(L, "_GLASS_SOAK_REPORT"), -1, L)
        self.assertEqual(index_of(L, "SET_GCODE_VARIABLE MACRO=_GLASS_SOAK_"
                                     "STEP"), -1, L)
        # W1 removed _START_STATE (ruling 5)
        self.assertFalse(any("_START_STATE" in l for l in L), L)

    def test_baseline_is_one_reading_at_the_same_spots(self):
        soak = lines(SOAK, soak_printer({"LiDAR_Soak": 1}))
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1}), {"BASELINE": "1"})
        i = index_of(L, "LIDAR_SOAK")
        self.assertTrue(L[i].endswith(" BASELINE=1"), L[i])
        self.assertNotIn("FALLBACK", L[i])
        self.assertEqual(spots_of(L[i]),
                         spots_of(soak[index_of(soak, "LIDAR_SOAK")]))
        # never the probe soak, whatever the switch
        for sw in ({"LiDAR_Soak": 1}, {}):
            L = lines(SOAK, soak_printer(sw), {"BASELINE": "1"})
            self.assertEqual(index_of(L, "_GLASS_SOAK_PROBE"), -1, L)

    def test_spots_are_bed_positions(self):
        # ruling 2: the probe soak's points are nozzle positions (the probe
        # sits at nozzle + offset); LIDAR_SOAK takes the bed spots the
        # probe reads: the Z home spot first, then the corners
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1}))
        spots = spots_of(L[index_of(L, "LIDAR_SOAK")])
        mesh = cfg.get("bed_mesh", "mesh_min"), cfg.get("bed_mesh",
                                                        "mesh_max")
        (x0, y0), (x1, y1) = [[float(v) for v in m.split(",")] for m in mesh]
        x0, x1, y0, y1 = x0 + 15, x1 - 15, y0 + 10, y1 - 10
        want = [(HOME[0] + PROBE["x_offset"], HOME[1] + PROBE["y_offset"]),
                (x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        self.assertEqual(len(spots), len(want))
        for got, exp in zip(spots, want):
            self.assertAlmostEqual(got[0], exp[0], places=6)
            self.assertAlmostEqual(got[1], exp[1], places=6)

    def test_spots_match_probe_points(self):
        # the same spots as the probe soak watches: point + probe offset
        objs = [{"name": "a", "polygon": [[60.0, 70.0], [200.0, 70.0],
                                          [200.0, 160.0], [60.0, 160.0]]}]
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1}, objects=objs))
        spots = spots_of(L[index_of(L, "LIDAR_SOAK")])
        P = lines(SOAK, soak_printer(objects=objs))
        pts = eval(re.search(r'VARIABLE=points VALUE="(.*)"',
                             P[index_of(P, "SET_GCODE_VARIABLE MACRO="
                                        "_GLASS_SOAK_PROBE VARIABLE=points")])
                   .group(1))
        self.assertEqual(len(spots), len(pts))
        for s, q in zip(spots, pts):
            self.assertAlmostEqual(s[0], q[0] + PROBE["x_offset"], places=6)
            self.assertAlmostEqual(s[1], q[1] + PROBE["y_offset"], places=6)

    def test_force_passed(self):
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1,
                                      "Adaptive_Glass_Soak": 0}),
                  {"FORCE": "1"})
        self.assertTrue(L[index_of(L, "LIDAR_SOAK")].endswith(
            " FORCE=1 FALLBACK=0"))

    def test_method_probe_runs_probe_soak(self):
        # a manual LIDAR_SOAK's fallback: _GLASS_SOAK FORCE=1 METHOD=probe
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1}),
                  {"FORCE": "1", "METHOD": "probe"})
        self.assertEqual(index_of(L, "LIDAR_SOAK"), -1, L)
        self.assertEqual(L[-1], "_GLASS_SOAK_PROBE FORCE=1")

    def test_switch_off_probe_soak(self):
        L = lines(SOAK, soak_printer())
        self.assertEqual(index_of(L, "LIDAR_SOAK"), -1, L)
        self.assertEqual(L[-1], "_GLASS_SOAK_PROBE FORCE=0")

    def test_no_lidar_probe_soak(self):
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1}, lidar=False))
        self.assertEqual(index_of(L, "LIDAR_SOAK"), -1, L)
        self.assertEqual(L[-1], "_GLASS_SOAK_PROBE FORCE=0")

    def test_never_calls_itself(self):
        # review fix: Klipper refuses a macro that calls itself (directly
        # or through a command it runs), so neither _GLASS_SOAK nor
        # _GLASS_SOAK_PROBE may emit a _GLASS_SOAK line, and LIDAR_SOAK is
        # told not to run its own fallback (FALLBACK=0)
        for sw in ({}, {"LiDAR_Soak": 1}):
            for sec, params in ((SOAK, {}), (SOAK, {"FORCE": "1"}),
                                (PROBE_SOAK, {}),
                                (PROBE_SOAK, {"IF_LIDAR_FAILED": "1"})):
                p = soak_printer(sw, lidar={"soak_failed": True})
                L = lines(sec, p, params)
                self.assertFalse([l for l in L if l.split()[0] ==
                                  "_GLASS_SOAK"], (sec, L))
                for l in L:
                    if l.startswith("LIDAR_SOAK"):
                        self.assertIn(" FALLBACK=0", l)

    def test_probe_soak_runs_when_lidar_failed(self):
        p = soak_printer({"LiDAR_Soak": 1}, lidar={"soak_failed": True})
        p[PROBE_SOAK] = {"points": [[153.0, 153.0], [10.0, 20.0]],
                         "area": [10.0, 200.0, 20.0, 250.0]}
        L = lines(PROBE_SOAK, p, {"IF_LIDAR_FAILED": "1", "FORCE": "0"})
        self.assertGreaterEqual(index_of(L, "_GLASS_SOAK_STEP N=1"), 0, L)
        self.assertEqual(L[-1], "_GLASS_SOAK_REPORT")
        pts = eval(re.search(r'VARIABLE=points VALUE="(.*)"',
                             L[index_of(L, "SET_GCODE_VARIABLE MACRO="
                                        "_GLASS_SOAK_STEP VARIABLE=points")])
                   .group(1))
        self.assertEqual(pts, [[153.0, 153.0], [10.0, 20.0]])
        self.assertTrue(any("X10-200 Y20-250" in l for l in L), L)

    def test_probe_soak_skipped_when_lidar_soaked(self):
        for st in ({"soak_failed": False}, {"soak_failed": None}, {}):
            p = soak_printer({"LiDAR_Soak": 1}, lidar=st)
            L = lines(PROBE_SOAK, p, {"IF_LIDAR_FAILED": "1"})
            self.assertEqual(L, [], (st, L))
        # no IF_LIDAR_FAILED: always the probe soak
        L = lines(PROBE_SOAK, soak_printer(lidar={"soak_failed": False}))
        self.assertEqual(L[-1], "_GLASS_SOAK_REPORT")

    def test_soak_off_stays_off(self):
        L = lines(SOAK, soak_printer({"LiDAR_Soak": 1,
                                      "Adaptive_Glass_Soak": 0}))
        self.assertEqual(index_of(L, "LIDAR_SOAK"), -1, L)
        self.assertTrue(any("switched off" in l for l in L), L)


def mesh_printer(lidar_pin=1, lidar=True):
    return printer({"LiDAR_Mesh": lidar_pin}, lidar, extra={
        "gcode_macro _START_END_PARAMS": {
            "full_bed_mesh_above_percentage_full": 0},
        "gcode_macro LIDAR_MESH": {"print_level": 1}})


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class MeshTests(unittest.TestCase):
    def test_preflight_failed_probe_mesh(self):
        L = lines(MESH, mesh_printer(lidar={
            "preflight_ok": False, "preflight_reason": "module 92C",
            "first_layer_armed": False}))
        self.assertEqual(index_of(L, "LIDAR_BED_MESH"), -1, L)
        self.assertGreaterEqual(index_of(L, "BED_MESH_CALIBRATE"), 0, L)
        self.assertIn('RESPOND TYPE=command MSG="LiDAR pre-flight failed'
                      ' (module 92C): probe mesh"', L)
        self.assertGreaterEqual(
            index_of(L, "_SAF_START_PRINT_AFTER_BED_MESH"), 0, L)

    def test_preflight_ok_or_not_run_lidar_mesh(self):
        for pf in (True, None):
            L = lines(MESH, mesh_printer(lidar={
                "preflight_ok": pf, "preflight_reason": "",
                "first_layer_armed": False}))
            self.assertIn("LIDAR_BED_MESH LEVEL=1 ADAPTIVE=1 FALLBACK=1", L)
            self.assertEqual(index_of(L, "BED_MESH_CALIBRATE"), -1, L)
            self.assertFalse(any("pre-flight" in l for l in L), L)

    def test_no_lidar_object_probe_mesh(self):
        L = lines(MESH, mesh_printer(lidar=False))
        self.assertEqual(index_of(L, "LIDAR_BED_MESH"), -1, L)
        self.assertGreaterEqual(index_of(L, "BED_MESH_CALIBRATE"), 0, L)
        self.assertIn('RESPOND TYPE=command MSG="LiDAR pre-flight failed'
                      ' (no lidar): probe mesh"', L)

    def test_switch_off_no_message(self):
        L = lines(MESH, mesh_printer(lidar_pin=0, lidar={
            "preflight_ok": False, "preflight_reason": "x"}))
        self.assertGreaterEqual(index_of(L, "BED_MESH_CALIBRATE"), 0, L)
        self.assertFalse(any("pre-flight" in l for l in L), L)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PlateCheckTests(unittest.TestCase):
    def test_plate_check_after_print_scan(self):
        L = lines(AFTER, printer({"Plate_Check": 1}),
                  {"PLATE": "Textured PEI Plate"}, RAW)
        i = index_of(L, "LIDAR_PLATE_CHECK")
        # ABORT=1: debris stops START_PRINT with an error (no PAUSE that
        # the rest of START_PRINT would run past)
        self.assertEqual(L[i], 'LIDAR_PLATE_CHECK PLATE="Textured PEI Plate"'
                               ' ABORT=1')
        self.assertGreater(i, index_of(L, "_LIDAR_PRINT_SCAN"))
        self.assertGreater(i, index_of(L, "FILAMENT_APPLY"))
        self.assertEqual(i, len(L) - 1)

    def test_plate_check_no_plate(self):
        L = lines(AFTER, printer({"Plate_Check": 1}))
        self.assertIn('LIDAR_PLATE_CHECK PLATE="" ABORT=1', L)

    def test_plate_check_off_or_no_lidar(self):
        for p in (printer(), printer({"Plate_Check": 1}, lidar=False)):
            L = lines(AFTER, p, {"PLATE": "x"})
            self.assertEqual(index_of(L, "LIDAR_PLATE_CHECK"), -1, L)
            self.assertTrue(L[-1].startswith("_LIDAR_PRINT_SCAN"), L)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PurgeTests(unittest.TestCase):
    AREA = {"PRINT_MIN": "10,10", "PRINT_MAX": "50,50"}

    def test_purge_check_report_only(self):
        L = lines(PURGE, printer({"Purge_Check": 1}), self.AREA)
        # report only (D5): no APPLY from START_PRINT
        self.assertEqual(L, ["LIDAR_PURGE_CHECK PRINT_MIN=10,10"
                             " PRINT_MAX=50,50"])

    def test_purge_check_off_or_no_lidar_line_purge(self):
        for p in (printer(), printer({"Purge_Check": 1}, lidar=False)):
            self.assertEqual(lines(PURGE, p, self.AREA), [
                "_AREA_PURGE MODE=purge PRINT_MIN=10,10 PRINT_MAX=50,50"])

    def test_no_area_kamp_purge(self):
        self.assertEqual(lines(PURGE, printer({"Purge_Check": 1})),
                         ["_LINE_PURGE"])

    def test_purge_check_after_filament_apply(self):
        # ruling 3: a correction (APPLY=1) is relative to the absolute Z
        # offset FILAMENT_APPLY sets, so the purge check runs after it:
        # FILAMENT_APPLY is in the mesh step (_SAF_START_PRINT_AFTER_BED_MESH),
        # START_PRINT purges later (_SAF_LINE_PURGE), and nothing after the
        # purge applies the filament again
        t = tuning()
        users = [s for s in t.sections() if t.has_option(s, "gcode")
                 and "LIDAR_PURGE_CHECK" in t.get(s, "gcode")]
        self.assertEqual(users, ["gcode_macro _SAF_LINE_PURGE"])
        self.assertNotIn("APPLY=1", t.get(PURGE, "gcode"))
        self.assertIn("FILAMENT_APPLY NAME=", t.get(AFTER, "gcode"))
        for sec in (PURGE, "gcode_macro _AREA_PURGE", PATCH,
                    "gcode_macro _SAF_START_PRINT_END"):
            self.assertNotIn("FILAMENT_APPLY", t.get(sec, "gcode"), sec)

    def test_patch_after_area_purge(self):
        secs = tuning().sections()
        self.assertEqual(secs[secs.index("gcode_macro _AREA_PURGE") + 1],
                         "gcode_macro _PURGE_PATCH")


G = re.compile(r"([XYZEF])(-?[\d.]+)")


def moves(L):
    out = []
    for l in L:
        if l.split()[0] in ("G0", "G1"):
            out.append((l.split()[0], dict((k, float(v))
                                           for k, v in G.findall(l))))
    return out


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PurgePatchTests(unittest.TestCase):
    def render_patch(self, **params):
        p = printer()
        p["configfile"]["settings"]["extruder"] = {"filament_diameter": 1.75}
        prm = {"X": "100", "Y": "80", "W": "20", "D": "12", "HEIGHT": "0.2"}
        prm.update(params)
        return lines(PATCH, p, prm)

    def test_state_saved_and_restored(self):
        L = self.render_patch()
        self.assertEqual(L[:3], ["SAVE_GCODE_STATE NAME=_purge_patch", "G90",
                                 "M83"])
        self.assertEqual(L[-1], "RESTORE_GCODE_STATE NAME=_purge_patch")

    def test_prime_line_then_rows(self):
        mv = moves(self.render_patch())
        e = 0.2 * 0.45 / (3.14159 * (1.75 / 2) ** 2)
        self.assertEqual(mv[0], ("G0", {"X": 100.0, "Y": 77.0, "F": 12000.0}))
        self.assertEqual(mv[1], ("G0", {"Z": 0.2, "F": 1200.0}))
        # the 2x prime line 3 mm in front of the patch
        self.assertEqual(mv[2][1]["X"], 120.0)
        self.assertAlmostEqual(mv[2][1]["E"], 20 * e * 2, places=4)
        rows = [m for m in mv[3:-1] if "E" in m[1]]
        self.assertEqual(len(rows), int(12 / 0.45) + 1)
        for r in rows:
            self.assertAlmostEqual(r[1]["E"], 20 * e, places=4)
        # inside the patch, alternate directions
        ys = [m[1]["Y"] for m in mv[3:-1] if "Y" in m[1]]
        self.assertAlmostEqual(min(ys), 80.0)
        self.assertLessEqual(max(ys), 92.0)
        self.assertEqual([r[1]["X"] for r in rows[:3]], [100.0, 120.0, 100.0])
        self.assertEqual(mv[-1], ("G0", {"Z": 2.2, "F": 1200.0}))

    def test_patch_extrusion_total(self):
        mv = moves(self.render_patch())
        total = sum(m[1].get("E", 0.0) for m in mv)
        # about the patch's volume (+ the prime line), in filament mm
        vol = 20 * (int(12 / 0.45) + 1 + 2) * 0.45 * 0.2
        self.assertAlmostEqual(total, vol / (3.14159 * 0.875 ** 2), places=2)
        self.assertTrue(math.isfinite(total) and 0 < total < 50)


def layer_printer(state="printing", layers=(10, 50), lidar=True):
    return printer(lidar=lidar, extra={
        "print_stats": {"state": state, "filename": "x.gcode",
                        "print_duration": 1.0},
        "gcode_macro _LIDAR_LAYER_CHECK": {"layers": list(layers)}})


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class LayerCheckTests(unittest.TestCase):
    def test_wrapper_definition(self):
        t = tuning()
        self.assertEqual(t.get(STATS, "rename_existing"),
                         "_SET_PRINT_STATS_INFO_BASE")
        self.assertEqual(t.get(LAYER, "variable_layers"), "[]")
        secs = t.sections()
        i = secs.index("gcode_macro _FIRST_LAYER_AFTER")
        self.assertEqual(secs[i + 1:i + 3], [LAYER, STATS])

    def test_listed_layer_checked(self):
        L = lines(STATS, layer_printer(), {"CURRENT_LAYER": "10"},
                  "CURRENT_LAYER=10")
        self.assertEqual(L, ["_SET_PRINT_STATS_INFO_BASE CURRENT_LAYER=10",
                             "_LIDAR_LAYER_CHECK LAYER=10"])

    def test_other_layer_passes_through(self):
        L = lines(STATS, layer_printer(), {"CURRENT_LAYER": "11"},
                  "CURRENT_LAYER=11")
        self.assertEqual(L, ["_SET_PRINT_STATS_INFO_BASE CURRENT_LAYER=11"])

    def test_total_layer_passes_through(self):
        L = lines(STATS, layer_printer(), {"TOTAL_LAYER": "10"},
                  "TOTAL_LAYER=10")
        self.assertEqual(L, ["_SET_PRINT_STATS_INFO_BASE TOTAL_LAYER=10"])

    def test_off_by_default(self):
        L = lines(STATS, layer_printer(layers=()), {"CURRENT_LAYER": "10"},
                  "CURRENT_LAYER=10")
        self.assertEqual(L, ["_SET_PRINT_STATS_INFO_BASE CURRENT_LAYER=10"])

    def test_only_while_printing(self):
        # ruling 4: LIDAR_LAYER_CHECK refuses when paused; not called then
        for state in ("paused", "standby", "complete"):
            L = lines(STATS, layer_printer(state=state),
                      {"CURRENT_LAYER": "10"}, "CURRENT_LAYER=10")
            self.assertEqual(
                L, ["_SET_PRINT_STATS_INFO_BASE CURRENT_LAYER=10"], state)

    def test_no_lidar(self):
        L = lines(STATS, layer_printer(lidar=False), {"CURRENT_LAYER": "10"},
                  "CURRENT_LAYER=10")
        self.assertEqual(L, ["_SET_PRINT_STATS_INFO_BASE CURRENT_LAYER=10"])

    def test_layer_macro(self):
        self.assertEqual(lines(LAYER, layer_printer(), {"LAYER": "50"}),
                         ["LIDAR_LAYER_CHECK LAYER=50"])


if __name__ == "__main__":
    unittest.main()
