"""Render tests of the FG2 config side in tuning.cfg: SET_NOZZLE, START_PRINT's
nozzle check before heating, the plate hint and FILAMENT_APPLY's NOZZLE=.
Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_nozzle.py'
"""
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, MacroError, load_cfg,
                                make_printer, render)

cfg = load_cfg(*CFG_FILES)

START = "gcode_macro _SAF_START_PRINT_START"
SET = "gcode_macro SET_NOZZLE"


def printer(variables=None, extra=None):
    over = {"save_variables": {"variables": dict(variables or {})}}
    over.update(extra or {})
    return make_printer(cfg, over)


def lines(section, p, params=None):
    return render(cfg, section, p, params).lines


def responds(L):
    return [l for l in L if l.startswith("RESPOND")]


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class NozzleCheckTests(unittest.TestCase):
    def test_nozzle_mismatch_raises_before_heating(self):
        p = printer({"nozzle_diameter": 0.4})
        with self.assertRaises(MacroError) as cm:
            render(cfg, START, p, {"NOZZLE": "0.6"})
        msg = str(cm.exception)
        self.assertIn("Nothing was heated", msg)
        self.assertIn("0.6 mm nozzle", msg)
        self.assertIn("the printer has 0.4 mm", msg)
        self.assertIn("SET_NOZZLE DIAMETER=0.6", msg)

    def test_nozzle_tolerance(self):
        p = printer({"nozzle_diameter": 0.4})
        for ok in ("0.405", "0.40", "0.4", "0.395"):
            with self.subTest(nozzle=ok):
                lines(START, p, {"NOZZLE": ok})
        for bad in ("0.42", "0.38", "0.6", "abc"):
            with self.subTest(nozzle=bad):
                with self.assertRaises(MacroError):
                    render(cfg, START, p, {"NOZZLE": bad})

    def test_nozzle_default_04(self):
        for v in ({}, {"nozzle_diameter": None}):
            with self.subTest(v=v):
                L = lines(START, printer(v), {"NOZZLE": "0.4"})
                self.assertFalse([l for l in responds(L)
                                  if "nozzle" in l.lower()], L)
                with self.assertRaises(MacroError):
                    render(cfg, START, printer(v), {"NOZZLE": "0.6"})

    def test_saved_06_accepts_06(self):
        L = lines(START, printer({"nozzle_diameter": 0.6}), {"NOZZLE": "0.6"})
        self.assertIn("FILAMENT_APPLY CLEAR=1", L)

    def test_missing_nozzle_warns_only(self):
        for params in ({}, {"NOZZLE": ""},
                       {"EXTRUDER_TEMP": "220", "BED_TEMP": "60",
                        "CHAMBER_TEMP": "0"}):
            with self.subTest(params=params):
                L = lines(START, printer({"nozzle_diameter": 0.6}), params)
                warn = [l for l in responds(L) if "no NOZZLE=" in l]
                self.assertEqual(len(warn), 1, L)
                self.assertNotIn(";", warn[0])
                self.assertIn("FILAMENT_APPLY CLEAR=1", L)

    def test_filament_check_still_raises(self):
        p = printer({"filament_loaded": 0, "nozzle_diameter": 0.4})
        with self.assertRaises(MacroError) as cm:
            render(cfg, START, p, {"NOZZLE": "0.4"})
        self.assertIn("Filament was unloaded", str(cm.exception))


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PlateHintTests(unittest.TestCase):
    def plate_lines(self, lidar_plate, plate):
        v = {"nozzle_diameter": 0.4}
        if lidar_plate is not None:
            v["lidar_plate"] = lidar_plate
        params = {"NOZZLE": "0.4"}
        if plate is not None:
            params["PLATE"] = plate
        L = lines(START, printer(v), params)
        return [l for l in responds(L) if "Plate:" in l]

    def test_plate_mismatch_warns(self):
        warn = self.plate_lines("black_pei", "Textured PEI Plate")
        self.assertEqual(len(warn), 1, warn)
        self.assertIn("Textured PEI Plate", warn[0])
        self.assertIn("black_pei", warn[0])
        self.assertIn("LIDAR_PLATE NAME=", warn[0])
        self.assertNotIn(";", warn[0])

    def test_plate_match_silent(self):
        self.assertEqual(self.plate_lines("textured_pei", "Textured PEI Plate"),
                         [])

    def test_plate_silent_without_either(self):
        for lp, plate in ((None, "Textured PEI Plate"), ("", "Cool Plate"),
                          ("black_pei", None), ("black_pei", "")):
            with self.subTest(lidar_plate=lp, plate=plate):
                self.assertEqual(self.plate_lines(lp, plate), [])

    def test_plate_never_raises(self):
        # PLATE is a hint only: a mismatch renders, the nozzle check passes
        L = lines(START, printer({"nozzle_diameter": 0.4,
                                  "lidar_plate": "black_pei"}),
                  {"NOZZLE": "0.4", "PLATE": "Cool Plate"})
        self.assertIn("FILAMENT_APPLY CLEAR=1", L)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class SetNozzleTests(unittest.TestCase):
    def test_set_nozzle_saves(self):
        for given, saved in (("0.6", "0.6"), ("0.60", "0.6"), ("0.25", "0.25"),
                             ("0.1", "0.1"), ("1.2", "1.2")):
            with self.subTest(given=given):
                L = lines(SET, printer(), {"DIAMETER": given})
                self.assertIn(
                    "SAVE_VARIABLE VARIABLE=nozzle_diameter VALUE=%s" % saved,
                    L)
                self.assertEqual(len(responds(L)), 1, L)

    def test_set_nozzle_rejects(self):
        for bad in ("2", "0.05", "abc", "nan", "inf"):
            with self.subTest(diameter=bad):
                L = lines(SET, printer(), {"DIAMETER": bad})
                self.assertFalse([l for l in L if "SAVE_VARIABLE" in l], L)
                self.assertTrue(any("TYPE=error" in l for l in L), L)
        for state in ("printing", "paused"):
            with self.subTest(state=state):
                p = printer(extra={"print_stats": {"state": state}})
                L = lines(SET, p, {"DIAMETER": "0.6"})
                self.assertFalse([l for l in L if "SAVE_VARIABLE" in l], L)
                self.assertTrue(any("TYPE=error" in l for l in L), L)

    def test_set_nozzle_shows_saved(self):
        L = lines(SET, printer({"nozzle_diameter": 0.6}))
        self.assertEqual(len(L), 1, L)
        self.assertTrue(L[0].startswith("RESPOND"), L)
        self.assertIn("0.6 mm", L[0])
        L = lines(SET, printer())
        self.assertIn("0.4 mm", L[0])
        self.assertFalse([l for l in L if "SAVE_VARIABLE" in l], L)

    def test_set_nozzle_follows_start(self):
        secs = cfg.sections()
        self.assertEqual(secs.index(SET), secs.index(START) + 1)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class FilamentApplyNozzleTests(unittest.TestCase):
    MACROS = ("gcode_macro _SAF_START_PRINT_AFTER_BED_MESH",
              "gcode_macro _LIDAR_FLOW_APPLY",
              "gcode_macro _FIRST_LAYER_OFFSET")

    def apply_line(self, section, variables):
        L = lines(section, printer(variables),
                  {"FILAMENT_NAME": "PLA Basic", "FILAMENT_TYPE": "PLA"})
        found = [l for l in L if l.startswith("FILAMENT_APPLY")]
        self.assertEqual(len(found), 1, L)
        return found[0]

    def test_filament_apply_gets_nozzle(self):
        for sec in self.MACROS:
            with self.subTest(macro=sec):
                self.assertTrue(self.apply_line(
                    sec, {"nozzle_diameter": 0.6}).endswith("NOZZLE=0.6"))
                self.assertTrue(self.apply_line(sec, {}).endswith(
                    "NOZZLE=0.4"))
                self.assertTrue(self.apply_line(
                    sec, {"nozzle_diameter": 0.25}).endswith("NOZZLE=0.2"))

    def test_filament_apply_gets_the_first_layer_temperature(self):
        # for the nozzle growth (custom/nozzle_growth.py)
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_BED_MESH", printer({}),
                  {"FILAMENT_NAME": "PETG", "EXTRUDER_TEMP": "250"})
        self.assertIn(" TEMP=250.0 ", [l for l in L if l.startswith(
            "FILAMENT_APPLY")][0])


if __name__ == "__main__":
    unittest.main()
