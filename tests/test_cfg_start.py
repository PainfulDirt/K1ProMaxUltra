"""Render tests of START_PRINT's mesh flag and hot Z home in tuning.cfg (C14,
C15). Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_start.py'
"""
import pathlib
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, ROOT, index_of,
                                load_cfg, make_printer, render)

cfg = load_cfg(*CFG_FILES)
MESH = "gcode_macro _START_PRINT_BED_MESH"
HOT = "gcode_macro _HOT_HOME_Z"


def mesh_printer(side=250.0, lidar=0.0):
    # one object of side x side mm on a 300 x 300 bed, full mesh above 50 %
    poly = [[10.0, 10.0], [10.0 + side, 10.0], [10.0 + side, 10.0 + side],
            [10.0, 10.0 + side]]
    return make_printer(cfg, {
        "output_pin LiDAR_Mesh": {"value": lidar},
        "gcode_macro _START_END_PARAMS": {
            "full_bed_mesh_above_percentage_full": 50},
        "exclude_object": {"objects": [{"name": "part", "polygon": poly}]},
        "configfile": {"config": {"stepper_x": {"position_max": "300"},
                                  "stepper_y": {"position_max": "300"}}},
        "gcode_macro LIDAR_MESH": {"print_level": 1}})


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class AdaptiveFlagTests(unittest.TestCase):
    def test_adaptive_string_param_is_int(self):
        # C14: params are strings; "1" must count as adaptive
        L = render(cfg, MESH, mesh_printer(),
                   {"BED_MESH_ADAPTIVE": "1"}).lines
        self.assertTrue(any(l.startswith("RESPOND") and
                            "Using full bed mesh" in l for l in L), L)
        self.assertIn("BED_MESH_CALIBRATE ADAPTIVE=0 START_PRINT=1", L)

    def test_adaptive_default_is_adaptive(self):
        L = render(cfg, MESH, mesh_printer()).lines
        self.assertIn("BED_MESH_CALIBRATE ADAPTIVE=0 START_PRINT=1", L)
        L = render(cfg, MESH, mesh_printer(side=100.0)).lines
        self.assertIn("BED_MESH_CALIBRATE ADAPTIVE=1 START_PRINT=1", L)
        self.assertFalse(any("Using full bed mesh" in l for l in L), L)

    def test_adaptive_zero_string_stays_off(self):
        L = render(cfg, MESH, mesh_printer(),
                   {"BED_MESH_ADAPTIVE": "0"}).lines
        self.assertIn("BED_MESH_CALIBRATE ADAPTIVE=0 START_PRINT=1", L)
        self.assertFalse(any("Using full bed mesh" in l for l in L), L)

    def test_lidar_mesh_gets_int(self):
        L = render(cfg, MESH, mesh_printer(lidar=1.0),
                   {"BED_MESH_ADAPTIVE": "1"}).lines
        self.assertIn("LIDAR_BED_MESH LEVEL=1 ADAPTIVE=1 FALLBACK=1", L)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class HotHomeTests(unittest.TestCase):
    def hot(self, report=True):
        over = {"heater_bed": {"temperature": 100.0, "target": 100.0},
                "gcode_macro _HOMING_PARAMS": {"home_x": 150, "home_y": 132.7},
                # the old skip's state (START_PRINT homed on the hot bed, no
                # soak since); nothing may read it any more
                "gcode_macro _START_" + "STATE": {
                    "homed": True, "home_bed": 100.0, "soaked": False}}
        if report:
            over["start_report"] = {}
        return make_printer(cfg, over)

    def test_hot_home_always(self):
        # C15: bed at target, no soak since START_PRINT's G28: still re-homed
        L = render(cfg, HOT, self.hot()).lines
        self.assertIn("G28 Z", L)
        self.assertIn("START_REPORT STEP=home_z SKIPPED=0", L)
        self.assertGreater(index_of(L, "G28 Z"), index_of(L, "G0 X150"))
        self.assertFalse(any("SKIPPED=1" in l for l in L), L)

    def test_hot_home_without_report(self):
        L = render(cfg, HOT, self.hot(report=False)).lines
        self.assertIn("G28 Z", L)
        self.assertEqual(index_of(L, "START_REPORT"), -1)


class StartStateGoneTests(unittest.TestCase):
    def test_start_state_gone(self):
        text = (ROOT / "tuning.cfg").read_text(encoding="utf-8")
        self.assertNotIn("_START_STATE", text)
        c = load_cfg("tuning.cfg")
        self.assertTrue(c.has_section(
            "gcode_macro _SAF_START_PRINT_BEFORE_G28"))
        body = c.get("gcode_macro _SAF_START_PRINT_BEFORE_G28", "gcode")
        self.assertEqual(
            [l for l in body.splitlines()
             if l.strip() and not l.strip().startswith("#")], [])

    def test_no_cfg_writes_start_state(self):
        for name in ("tuning.cfg", "start_end.cfg", "printer.cfg"):
            path = pathlib.Path(ROOT, name)
            if path.is_file():
                self.assertNotIn("_START_STATE",
                                 path.read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
