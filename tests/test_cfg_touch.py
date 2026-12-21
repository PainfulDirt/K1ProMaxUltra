"""Render tests of the nozzle-touch macros in tuning.cfg (C2, C6): a cooling-
aware wait before every nozzle touch, and the bed back on for the retry wipe.
Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_touch.py'
"""
import pathlib
import re
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, ROOT, index_of,
                                load_cfg, make_printer, merged, render)

cfg = load_cfg(*CFG_FILES)

NTT = "gcode_macro _NOZZLE_TO_TEMP"
TOUCH = "gcode_macro _LOAD_CELL_TOUCH_Z"
RETRY = "gcode_macro _LOAD_CELL_TOUCH_RETRY"


def lines(section, printer, params=None):
    return render(cfg, section, printer, params).lines


def nozzle(temp):
    return make_printer(cfg, {"extruder": {"temperature": temp}})


def in_order(test, L, order):
    idx = [index_of(L, s) for s in order]
    test.assertNotIn(-1, idx, L)
    test.assertEqual(idx, sorted(set(idx)), L)


class GrepTests(unittest.TestCase):
    """Run without jinja2 too."""

    def test_no_bare_m109_touch_temp_left(self):
        txt = (pathlib.Path(ROOT) / "tuning.cfg").read_text(encoding="utf-8")
        self.assertNotIn("M109 S{touch_temp}", txt)
        self.assertNotIn(
            'M109 S{printer["gcode_macro _LOAD_CELL_TOUCH_Z"].touch_temp}', txt)
        # no M109 of the touch temperature in any other spelling either
        self.assertIsNone(re.search(r"M109 S\{[^}]*touch_temp", txt))

    def test_nozzle_to_temp_before_touch_macro(self):
        txt = (pathlib.Path(ROOT) / "tuning.cfg").read_text(encoding="utf-8")
        headers = re.findall(r"(?m)^\[([^\]]+)\]", txt)
        i = headers.index("gcode_macro _LOAD_CELL_TOUCH_Z")
        # the section directly before the touch macro
        self.assertEqual(headers[i - 1], "gcode_macro _NOZZLE_TO_TEMP")


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class NozzleToTempTests(unittest.TestCase):
    def test_nozzle_to_temp_cooling(self):
        self.assertEqual(lines(NTT, nozzle(220.0), {"TEMP": "150"}), [
            "M104 S150", "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=155",
            "M109 S150"])

    def test_nozzle_to_temp_heating(self):
        self.assertEqual(lines(NTT, nozzle(25.0), {"TEMP": "150"}),
                         ["M109 S150"])

    def test_nozzle_to_temp_within_5_no_cooling_wait(self):
        self.assertEqual(lines(NTT, nozzle(155.0), {"TEMP": "150.0"}),
                         ["M109 S150"])

    def test_nozzle_to_temp_zero_no_wait(self):
        for t in ("0", "0.0", "-5"):
            with self.subTest(temp=t):
                self.assertEqual(lines(NTT, nozzle(220.0), {"TEMP": t}),
                                 ["M104 S0"])

    def test_nozzle_to_temp_floor_40(self):
        # a low target: the cooling wait never goes below 40 C
        self.assertEqual(lines(NTT, nozzle(200.0), {"TEMP": "30"}), [
            "M104 S30", "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=40",
            "M109 S30"])

    def test_nozzle_to_temp_missing_param_is_off(self):
        self.assertEqual(lines(NTT, nozzle(220.0)), ["M104 S0"])


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class TouchTests(unittest.TestCase):
    def touch_printer(self, deep_clean=0.0, extra=None):
        p = make_printer(cfg, {
            "output_pin True_Zero_Touch": {"value": 1.0},
            "output_pin Nozzle_Deep_Clean": {"value": deep_clean},
            "heater_bed": {"target": 60.0, "temperature": 60.0},
            "extruder": {"temperature": 220.0}})
        return merged(p, extra or {})

    def test_touch_uses_cooling_wait(self):
        L = lines(TOUCH, self.touch_printer())
        self.assertLessEqual(0, index_of(L, "_NOZZLE_TO_TEMP TEMP=150"))
        self.assertLess(index_of(L, "_NOZZLE_TO_TEMP TEMP=150"),
                        index_of(L, "LOAD_CELL_PROBE HOME=Z"))
        self.assertFalse(any(l.startswith("M109") for l in L), L)
        self.assertIn("_LOAD_CELL_TOUCH_RETRY WIPE_TEMP=0.0 BED_TEMP=60.0", L)

    def test_touch_with_deep_clean_waits_before_wipe(self):
        L = lines(TOUCH, self.touch_printer(deep_clean=1.0),
                  {"WIPE_TEMP": "220"})
        in_order(self, L, ["_NOZZLE_TO_TEMP TEMP=150", "_TOUCH_NOZZLE_WIPE",
                           "LOAD_CELL_PROBE HOME=Z", "_LOAD_CELL_TOUCH_RETRY"])
        self.assertIn(
            "_LOAD_CELL_TOUCH_RETRY WIPE_TEMP=220.0 BED_TEMP=60.0", L)

    def test_retry_resoak_default(self):
        self.assertEqual(make_printer(cfg)[TOUCH]["retry_resoak"], 30)

    def test_retry_restores_bed_before_wipe(self):
        p = make_printer(cfg, {
            "gcode_macro _LOAD_CELL_TOUCH_CHECK": {"retry": 1}})
        L = lines(RETRY, p, {"WIPE_TEMP": "0.0", "BED_TEMP": "60"})
        in_order(self, L, ["M140 S60", "M190 S60", "G4 P30000",
                           "_TOUCH_NOZZLE_WIPE", "M140 S0",
                           "LOAD_CELL_PROBE HOME=Z"])

    def test_retry_bed_off_case(self):
        p = make_printer(cfg, {
            "gcode_macro _LOAD_CELL_TOUCH_CHECK": {"retry": 1}})
        for params in ({"WIPE_TEMP": "0.0", "BED_TEMP": "0"},
                       {"WIPE_TEMP": "0.0"}):
            with self.subTest(params=params):
                L = lines(RETRY, p, params)
                self.assertEqual(index_of(L, "M190"), -1, L)
                self.assertEqual(index_of(L, "G4"), -1, L)
                self.assertEqual(index_of(L, "M140 S0") >= 0, True)
                in_order(self, L, ["_TOUCH_NOZZLE_WIPE", "M140 S0",
                                   "LOAD_CELL_PROBE HOME=Z"])

    def test_retry_not_set_does_nothing(self):
        L = lines(RETRY, make_printer(cfg), {"BED_TEMP": "60"})
        self.assertEqual(L, [])


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class OtherCallersTests(unittest.TestCase):
    def test_twist_if_due_uses_cooling_wait(self):
        p = make_printer(cfg, {
            "save_variables": {"variables": {
                "print_hours": 400.0, "cal_twist_hours": 0.0}},
            "extruder": {"temperature": 220.0}})
        L = lines("gcode_macro _CALIB_TWIST_IF_DUE", p)
        in_order(self, L, ["_NOZZLE_TO_TEMP TEMP=150", "_TOUCH_NOZZLE_WIPE",
                           "AXIS_TWIST_TOUCH_CALIBRATE"])
        self.assertFalse(any(l.startswith("M109") for l in L), L)

    def test_lidar_mesh_calibration_uses_cooling_wait(self):
        p = make_printer(cfg, {"extruder": {"temperature": 220.0}})
        L = lines("gcode_macro LIDAR_MESH_CALIBRATION", p)
        in_order(self, L, ["_NOZZLE_TO_TEMP TEMP=150", "_TOUCH_NOZZLE_WIPE",
                           "LIDAR_TWIST_CALIBRATE AXIS=X"])
        self.assertFalse(any(l.startswith("M109") for l in L), L)


if __name__ == "__main__":
    unittest.main()
