"""START_PRINT wipes the nozzle while the glass soaks and heats it low over the
purge start (2026-12-23: 592 s from START_PRINT to the first line). Run from
the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_start_wipe.py'
"""
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, index_of, load_cfg,
                                make_printer, merged, render)

cfg = load_cfg(*CFG_FILES)
BEFORE = "gcode_macro _SAF_START_PRINT_BEFORE_BED_MESH"
AFTER = "gcode_macro _SAF_START_PRINT_AFTER_BED_MESH"
WIPE = "gcode_macro _START_NOZZLE_WIPE"
TOUCH = "gcode_macro _LOAD_CELL_TOUCH_Z"
PURGE = "gcode_macro _AREA_PURGE"


def lines(section, printer, params=None):
    return render(cfg, section, printer, params).lines


def printer(touch=1.0, clean=1.0, extra=None):
    p = make_printer(cfg, {
        "output_pin True_Zero_Touch": {"value": touch},
        "output_pin Nozzle_Deep_Clean": {"value": clean},
        "nozzle_wipe": {"active": False, "clean": False},
        "heater_bed": {"target": 60.0, "temperature": 60.0},
        "extruder": {"temperature": 150.0}})
    return merged(p, extra or {})


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class EarlyWipeTests(unittest.TestCase):
    def test_wipe_between_chamber_and_glass_soak(self):
        L = lines(BEFORE, printer(), {"CHAMBER_TEMP": "45",
                                      "EXTRUDER_TEMP": "220"})
        order = [index_of(L, s) for s in (
            "_CHAMBER_HEAT_SOAK", "_START_NOZZLE_WIPE TEMP=220.0",
            "_GLASS_SOAK", "_HOT_HOME_Z")]
        self.assertNotIn(-1, order, L)
        self.assertEqual(order, sorted(order), L)

    def test_wipe_runs_when_the_touch_needs_it(self):
        L = lines(WIPE, printer(extra={"start_report": {}}),
                  {"TEMP": "220.0"})
        self.assertEqual(L, ["_NOZZLE_TO_TEMP TEMP=150",
                             "_TOUCH_NOZZLE_WIPE TEMP=220.0",
                             "START_REPORT STEP=wipe"])

    LIDAR = {"lidar": {"preflight_ok": True},
             "output_pin LiDAR_Soak": {"value": 1.0},
             "output_pin Adaptive_Glass_Soak": {"value": 1.0}}

    def test_lidar_reading_before_the_wipe(self):
        # the wipe counts as soak time when the glass is still there after it
        L = lines(WIPE, printer(extra=self.LIDAR), {"TEMP": "220.0"})
        self.assertEqual(L[:3], ["_GLASS_SOAK BASELINE=1",
                                 "_NOZZLE_TO_TEMP TEMP=150",
                                 "_TOUCH_NOZZLE_WIPE TEMP=220.0"])
        for off in ("LiDAR_Soak", "Adaptive_Glass_Soak"):
            p = printer(extra=merged(self.LIDAR, {
                "output_pin " + off: {"value": 0.0}}))
            self.assertEqual(index_of(lines(WIPE, p, {"TEMP": "220"}),
                                      "_GLASS_SOAK"), -1)

    def test_no_wipe_when_switched_off(self):
        for p in (printer(touch=0.0), printer(clean=0.0),
                  printer(extra={TOUCH: {"enabled": False}})):
            self.assertEqual(lines(WIPE, p, {"TEMP": "220"}), [])


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PreheatTests(unittest.TestCase):
    """The nozzle warms up over the last strip of the bare scan, below the
    temperature where it runs."""

    def scan(self, **params):
        p = printer(extra={
            "print_stats": {"state": "printing", "filename": "a.gcode"},
            "output_pin First_Layer_Check": {"value": 1.0},
            "output_pin PA_Calibration": {"value": 0.0}})
        L = lines("gcode_macro _LIDAR_PRINT_SCAN", p,
                  dict({"PROFILE": "2026-12-22"}, **params))
        return L[index_of(L, "FIRST_LAYER_SCAN PHASE=before")]

    def test_preheat(self):
        for temp, want in (("220", "180"), ("200", "170.0"), ("260", "180"),
                           (None, "0")):
            line = self.scan(**({} if temp is None
                                else {"EXTRUDER_TEMP": temp}))
            self.assertIn(" PREHEAT=%s" % want, line)
            self.assertNotIn("PREHEAT=-", line)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class TouchAfterEarlyWipeTests(unittest.TestCase):
    CLEAN = {"nozzle_wipe": {"clean": True}}

    def test_start_print_says_it_wiped(self):
        L = lines(AFTER, printer(), {"EXTRUDER_TEMP": "220"})
        self.assertIn("_LOAD_CELL_TOUCH_Z WIPE_TEMP=220.0 WIPED=1", L)

    def test_clean_nozzle_is_not_wiped_again(self):
        L = lines(TOUCH, printer(extra=self.CLEAN),
                  {"WIPE_TEMP": "220", "WIPED": "1"})
        self.assertEqual(index_of(L, "_TOUCH_NOZZLE_WIPE"), -1, L)
        self.assertGreaterEqual(index_of(L, "LOAD_CELL_PROBE HOME=Z"), 0, L)
        # a dirty touch still cleans it once more
        self.assertGreaterEqual(index_of(L, "_LOAD_CELL_TOUCH_RETRY"), 0, L)

    def test_failed_early_wipe_is_repeated(self):
        L = lines(TOUCH, printer(), {"WIPE_TEMP": "220", "WIPED": "1"})
        self.assertGreaterEqual(index_of(L, "_TOUCH_NOZZLE_WIPE"), 0, L)

    def test_manual_touch_always_wipes(self):
        L = lines(TOUCH, printer(extra=self.CLEAN), {"FORCE": "1"})
        self.assertGreaterEqual(index_of(L, "_TOUCH_NOZZLE_WIPE"), 0, L)

    def test_no_dirty_nozzle_data_by_default(self):
        L = lines(TOUCH, printer(), {"WIPE_TEMP": "220"})
        self.assertEqual(index_of(L, "NOZZLE_PREWIPE_DATA"), -1, L)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class ParkTests(unittest.TestCase):
    AREA = {"PRINT_MIN": "100,100", "PRINT_MAX": "200,200", "MODE": "park"}

    def printer(self, purge_check=0.0):
        return make_printer(cfg, {
            "output_pin Purge_Check": {"value": purge_check}, "lidar": {},
            "exclude_object": {"objects": []},
            "toolhead": {"axis_minimum": {"x": -2.0, "y": -2.0},
                         "axis_maximum": {"x": 306.0, "y": 306.0},
                         "max_velocity": 400.0},
            "gcode_macro _KAMP_Settings": {
                "purge_height": 0.5, "tip_distance": 7.0,
                "purge_margin": 15, "purge_amount": 48, "flow_rate": 12,
                "smart_park_height": 10, "line_purge_z_hop": 10,
                "line_purge_retract": 0.5,
                "line_purge_retract_speed": 35.0}})

    def test_heats_low_over_the_purge_start(self):
        # M109 comes next: what oozes lands where the purge line starts
        L = lines(PURGE, self.printer(), self.AREA)
        i = index_of(L, "G0 X126.0 Y85.0")
        self.assertGreaterEqual(i, 0, L)
        self.assertEqual(L[i + 2], "G0 Z0.3", L)

    def test_stays_high_for_the_purge_patch(self):
        # Purge_Check prints and measures its own patch there
        L = lines(PURGE, self.printer(purge_check=1.0), self.AREA)
        self.assertIn("G0 Z10.0", L)
        self.assertNotIn("G0 Z0.3", L)


if __name__ == "__main__":
    unittest.main()
