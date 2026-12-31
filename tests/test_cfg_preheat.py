"""Render tests of the power-on bed preheat in tuning.cfg."""
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, load_cfg, make_printer,
                                render)

cfg = load_cfg(*CFG_FILES)
ON = "gcode_macro _POWER_ON_PREHEAT"
END = "delayed_gcode _PREHEAT_END"


def lines(section, switch=1.0, state="standby", target=0, idle="Ready",
          saved=None, heated=60, params=None):
    p = make_printer(cfg, {
        "save_variables": {"variables": {} if saved is None
                           else {"last_bed_temp": saved}},
        "output_pin Power_On_Preheat": {"value": switch},
        "print_stats": {"state": state},
        "idle_timeout": {"state": idle},
        "heater_bed": {"target": target, "temperature": 25}})
    p[ON]["heated"] = heated
    return render(cfg, section, p, params or {}).lines


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PreheatTests(unittest.TestCase):
    def test_heats_with_an_end(self):
        L = lines(ON)
        self.assertIn("M140 S60", L)
        self.assertIn("UPDATE_DELAYED_GCODE ID=_PREHEAT_END DURATION=3600", L)

    def test_last_print_bed_temp(self):
        for saved, want in ((80, 80), (70.0, 70), (55, 55), (105, 80),
                            (0, 60), ("x", 60), (20, 60)):
            with self.subTest(saved=saved):
                L = lines(ON, saved=saved)
                self.assertIn("M140 S%d" % want, L)
                self.assertIn("SET_GCODE_VARIABLE MACRO=_POWER_ON_PREHEAT"
                              " VARIABLE=heated VALUE=%d" % want, L)

    def test_print_start_saves_a_changed_bed_temp(self):
        def saves(bed, saved):
            return [l for l in lines("gcode_macro _SAF_START_PRINT_START",
                                     saved=saved, params={"BED_TEMP": bed})
                    if "last_bed_temp" in l]
        want = ["SAVE_VARIABLE VARIABLE=last_bed_temp VALUE=80"]
        self.assertEqual(saves("80", 60), want)
        self.assertEqual(saves("80", None), want)
        self.assertEqual(saves("80", 80), [])
        self.assertEqual(saves("0", 80), [])

    def test_does_nothing_when_off_busy_or_already_heating(self):
        for kw in ({"switch": 0.0}, {"state": "printing"}, {"target": 100},
                   {"idle": "Printing"}):
            with self.subTest(kw=kw):
                self.assertEqual(lines(ON, **kw), [])

    def test_end_switches_off_only_its_own_heat(self):
        self.assertIn("M140 S0", lines(END, target=60))
        self.assertIn("M140 S0", lines(END, target=80, heated=80))
        self.assertEqual(lines(END, target=100), [])
        self.assertEqual(lines(END, target=0), [])

    def test_end_waits_while_something_runs(self):
        for kw in ({"idle": "Printing"}, {"state": "printing"},
                   {"state": "paused"}):
            L = lines(END, target=60, **kw)
            self.assertNotIn("M140 S0", L)
            self.assertTrue([l for l in L if "DURATION=600" in l], L)

    def test_print_start_ends_the_preheat(self):
        L = lines("gcode_macro _SAF_START_PRINT_START")
        self.assertIn("UPDATE_DELAYED_GCODE ID=_PREHEAT_END DURATION=0", L)


if __name__ == "__main__":
    unittest.main()
