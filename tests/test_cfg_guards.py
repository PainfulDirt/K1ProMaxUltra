"""Render tests of the not-while-printing guards (C7) and of the G-code error
hook (C8) in tuning.cfg. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_guards.py'
"""
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, load_cfg, make_printer,
                                render)

cfg = load_cfg(*CFG_FILES)

GUARDED = ["ADAPTIVE_GLASS_SOAK", "NOZZLE_DEEP_CLEAN", "TRUE_ZERO_TOUCH",
           "CHAMBER_HEAT_SOAK", "LIDAR_MESH_CALIBRATION", "MESH_BENCHMARK_RUN",
           "LIDAR_XY_CHECK_RUN", "NOZZLE_GROWTH_RUN",
           "CHOPPER_TUNE_RUN", "LIDAR_MICROSCOPE_RUN"]


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class GuardTests(unittest.TestCase):
    def test_guard_refuses_without_raising(self):
        # render() raises MacroError on action_raise_error: a raise inside a
        # file print would abort it
        for name in GUARDED:
            for state in ("printing", "paused"):
                with self.subTest(macro=name, state=state):
                    out = render(cfg, "gcode_macro " + name, make_printer(
                        cfg, {"print_stats": {"state": state}}))
                    self.assertEqual(out.lines, [
                        "RESPOND TYPE=error MSG='%s: not available while "
                        "printing'" % name])
                    self.assertEqual(out.responses, [])

    def test_guard_refuses_with_parameters(self):
        # LIDAR_MESH_CALIBRATION: the guard comes before the AXIS/GRID check
        p = make_printer(cfg, {"print_stats": {"state": "printing"}})
        out = render(cfg, "gcode_macro LIDAR_MESH_CALIBRATION", p,
                     {"AXIS": "Z", "GRID": "7,5"})
        self.assertEqual(out.lines, [
            "RESPOND TYPE=error MSG='LIDAR_MESH_CALIBRATION: not available "
            "while printing'"])

    def test_guard_passes_when_idle(self):
        for state in ("standby", "complete", "cancelled", "error"):
            p = make_printer(cfg, {"print_stats": {"state": state},
                                   "toolhead": {"homed_axes": ""}})
            for name in ("ADAPTIVE_GLASS_SOAK", "NOZZLE_DEEP_CLEAN",
                         "TRUE_ZERO_TOUCH", "MESH_BENCHMARK_RUN",
                         "LIDAR_MESH_CALIBRATION", "LIDAR_XY_CHECK_RUN",
                         "NOZZLE_GROWTH_RUN", "CHOPPER_TUNE_RUN"):
                with self.subTest(macro=name, state=state):
                    L = render(cfg, "gcode_macro " + name, p).lines
                    self.assertEqual(L[0], "G28")
                    self.assertFalse(any("not available" in l for l in L))
            with self.subTest(macro="CHAMBER_HEAT_SOAK", state=state):
                L = render(cfg, "gcode_macro CHAMBER_HEAT_SOAK", p).lines
                self.assertEqual(L[0], "M190 S100.0")
                self.assertIn("_CHAMBER_HEAT_SOAK TEMP=45.0 FORCE=1", L)

    def test_lidar_axis_check_still_works_when_idle(self):
        L = render(cfg, "gcode_macro LIDAR_MESH_CALIBRATION", make_printer(cfg),
                   {"AXIS": "Z"}).lines
        self.assertEqual(len(L), 1)
        self.assertTrue(L[0].startswith(
            "RESPOND TYPE=error MSG=\"LIDAR_MESH_CALIBRATION: AXIS=X or AXIS=Y"))

    def test_nozzle_growth_wipes_first_and_restores_the_heaters(self):
        p = make_printer(cfg, {"extruder": {"target": 0.0},
                               "heater_bed": {"target": 0.0}})
        L = [l.strip() for l in render(cfg, "gcode_macro NOZZLE_GROWTH_RUN", p,
                                       {"SOAK": "30"}).lines]
        self.assertEqual(L, [
            "M190 S60.0", "_NOZZLE_TO_TEMP TEMP=150",
            "_TOUCH_NOZZLE_WIPE TEMP=220.0",
            "NOZZLE_GROWTH_CALIBRATE SOAK=30", "M140 S0.0", "M104 S0.0"])

    def test_chopper_tune_passes_its_parameters(self):
        run = "gcode_macro CHOPPER_TUNE_RUN"
        p = make_printer(cfg)
        self.assertEqual([l.strip() for l in render(cfg, run, p).lines],
                         ["CHOPPER_TUNE MOTOR=BOTH"])
        self.assertEqual(render(cfg, run, p, {
            "MOTOR": "a", "SPEEDS": "46,70"}).lines[-1].strip(),
            "CHOPPER_TUNE MOTOR=A SPEEDS=46,70")

    def test_the_microscope_never_homes_by_itself(self):
        # Z homing in the middle would come down on the print to look at
        run = "gcode_macro LIDAR_MICROSCOPE_RUN"
        L = render(cfg, run, make_printer(
            cfg, {"toolhead": {"homed_axes": "xy"}})).lines
        self.assertEqual(len(L), 1, L)
        self.assertIn("home first", L[0])
        p = make_printer(cfg)
        self.assertEqual([l.strip() for l in render(cfg, run, p).lines],
                         ["LIDAR_MICROSCOPE X=150.0 Y=150.0 SIZE=30"
                          " SURFACE=0.0"])
        self.assertEqual(render(cfg, run, p, {
            "X": "60", "SIZE": "60,20", "SURFACE": "12.4"}).lines[-1].strip(),
            "LIDAR_MICROSCOPE X=60.0 Y=150.0 SIZE=60,20 SURFACE=12.4")

    def test_xy_check_meshes_first_and_passes_its_parameters(self):
        run = "gcode_macro LIDAR_XY_CHECK_RUN"
        p = make_printer(cfg)
        self.assertEqual(
            [l.strip() for l in render(cfg, run, p).lines],
            ["LIDAR_MESH LEVEL=1", "LIDAR_XY_CHECK MOTOR=BOTH"])
        self.assertEqual(
            render(cfg, run, p, {"MOTOR": "a", "REVERSE": "0"}).lines[-1],
            "LIDAR_XY_CHECK MOTOR=A REVERSE=0")
        L = render(cfg, run, p, {"MOTOR": "X"}).lines
        self.assertEqual(L, ["RESPOND TYPE=error MSG='LIDAR_XY_CHECK_RUN:"
                             " MOTOR=A, B or BOTH'"])


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class FailureTests(unittest.TestCase):
    def test_failure_heaters_off_first(self):
        self.assertEqual(
            render(cfg, "gcode_macro _SAF_ON_GCODE_FAILURE",
                   make_printer(cfg)).lines,
            ["TURN_OFF_HEATERS", "_SAF_ON_CANCEL", "_ON_GCODE_FAILURE"])


if __name__ == "__main__":
    unittest.main()
