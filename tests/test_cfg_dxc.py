"""Render tests of the DXC extruder's filament sensor in tuning.cfg."""
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, MacroError, load_cfg,
                                make_printer, render)

cfg = load_cfg(*CFG_FILES)
START = "gcode_macro _SAF_START_PRINT_START"
LOAD = "gcode_macro LOAD_FILAMENT"
RUNOUT = "gcode_macro _DXC_RUNOUT"


def lines(section, detected=True, enabled=True, state="standby", params=None):
    p = make_printer(cfg, {
        "save_variables": {"variables": {}},
        "print_stats": {"state": state},
        "toolhead": {"extruder": "extruder"},
        "extruder": {"target": 0},
        "filament_switch_sensor dxc": {"filament_detected": detected,
                                       "enabled": enabled}})
    return render(cfg, section, p, params).lines


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class DxcSensorTests(unittest.TestCase):
    def test_start_refuses_without_filament(self):
        with self.assertRaises(MacroError) as cm:
            lines(START, detected=False)
        self.assertIn("DXC", str(cm.exception))

    def test_start_passes_with_filament_or_sensor_off(self):
        lines(START)
        lines(START, detected=False, enabled=False)

    def test_load_does_not_heat_without_filament(self):
        out = lines(LOAD, detected=False)
        self.assertFalse([l for l in out if l.startswith("M109")], out)
        self.assertTrue([l for l in out if "DXC" in l], out)

    def test_load_with_filament_force_or_sensor_off(self):
        for kw in ({}, {"detected": False, "params": {"FORCE": "1"}},
                   {"detected": False, "enabled": False}):
            with self.subTest(kw=kw):
                self.assertTrue([l for l in lines(LOAD, **kw)
                                 if l.startswith("M109")])

    def test_load_stays_refused_while_printing(self):
        for detected in (True, False):
            out = lines(LOAD, detected=detected, state="printing")
            self.assertTrue([l for l in out if "Not available" in l], out)

    def test_runout_pauses_only_a_running_print(self):
        self.assertIn("_ON_FILAMENT_RUNOUT",
                      lines(RUNOUT, detected=False, state="printing"))
        for state in ("standby", "paused", "complete"):
            self.assertEqual(lines(RUNOUT, detected=False, state=state), [])


if __name__ == "__main__":
    unittest.main()
