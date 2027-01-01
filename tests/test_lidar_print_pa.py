"""LIDAR_PRINT_PA (PA_Calibration switch): the PA lines printed on a free spot
beside the part in START_PRINT, measured, and used for that print.
Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_print_pa.py'
"""
import logging
import re
import unittest

from tests.jinja_render import HAVE_JINJA, load_cfg, make_printer, render
from tests.lidar_fixture import FakeHeater, Recorder, command_error, \
    make_lidar, run_command

import lidar_checks as lc
import lidar_pa_flow

FILE = "part.gcode"
KEY = "PLA_Matte_@K1|0.4"
START = dict(EXTRUDER_TEMP="220", BED_TEMP="60", FILAMENT_NAME="PLA Matte @K1",
             FILAMENT_TYPE="PLA")
PLATE = (5.0, 5.0, 295.0, 280.0)
REACH = (27.0, 259.0, 1.0, 165.0)


def setUpModule():
    logging.disable(logging.CRITICAL)


def tearDownModule():
    logging.disable(logging.NOTSET)


def overlap(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def area_at(x, y):
    a = lc.PA_AREA
    return (x + a[0], y + a[1], x + a[2], y + a[3])


class SpotTests(unittest.TestCase):
    def test_area_is_the_plans(self):
        plan = lidar_pa_flow.plan_pa_flow({
            "tests": ["pa"], "x": 100.0, "y": 50.0, "extruder_temp": 220,
            "bed_temp": 60, "fil_area": 2.405})
        self.assertEqual(tuple(plan["test"]["area"]), area_at(100.0, 50.0))

    def test_spots_free_and_on_the_plate(self):
        for box in ((100, 100, 200, 200), (10, 52.6, 220.1, 239.6),
                    (5, 5, 60, 60), (140, 140, 160, 160)):
            busy = lc.print_keepout(box, [], 18.0, 58.0)
            spots = lc.pa_spots(busy, REACH, PLATE, (153.0, 173.3))
            self.assertTrue(spots, box)
            for x, y in spots:
                a = area_at(x, y)
                self.assertFalse(overlap(a, busy), (box, x, y))
                self.assertTrue(PLATE[0] <= a[0] and a[2] <= PLATE[2]
                                and PLATE[1] <= a[1] and a[3] <= PLATE[3])
                self.assertTrue(REACH[0] <= x <= REACH[1]
                                and REACH[2] <= y <= REACH[3])

    def test_nearest_first(self):
        # beside the part, not in a corner: the mesh grows least
        busy = lc.print_keepout((100, 100, 200, 200), [], 18.0, 58.0)
        x, y = lc.pa_spots(busy, REACH, PLATE, (153.0, 173.3))[0]
        a = area_at(x, y)
        gap = max(busy[0] - a[2], a[0] - busy[2], busy[1] - a[3],
                  a[1] - busy[3])
        self.assertLess(gap, 1.0)

    def test_no_room(self):
        busy = lc.print_keepout((30, 30, 270, 260), [], 18.0, 58.0)
        self.assertEqual(lc.pa_spots(busy, REACH, PLATE), [])
        self.assertEqual(lc.pa_spots((0, 0, 1, 1), (50, 40, 0, 9), PLATE), [])

    def test_keepout_holds_the_purge_line(self):
        # a 10 mm part: the 58 mm purge line is wider than the part
        b = lc.print_keepout((150, 150, 160, 160), [], 18.0, 58.0)
        self.assertEqual(b, (126.0, 126.0, 184.0, 184.0))
        # objects outside the first layer's box count too
        b = lc.print_keepout((100, 100, 200, 200),
                             [[(90, 100), (210, 100), (210, 250)]], 18.0, 58.0)
        self.assertEqual(b, (72.0, 82.0, 228.0, 268.0))


class MoveTests(unittest.TestCase):
    def plan(self):
        return lidar_pa_flow.plan_pa_flow({
            "tests": ["pa"], "x": 100.0, "y": 50.0, "extruder_temp": 220,
            "bed_temp": 60, "fil_area": 2.405})["gcode"]

    def test_only_moves_and_forced_pa(self):
        m = lc.pa_inline_moves(self.plan())
        self.assertTrue(all(l.startswith(("G0 ", "G1 ", "SET_PRESSURE_"))
                            for l in m))
        pa = [l for l in m if l.startswith("SET_PRESSURE_")]
        self.assertEqual(len(pa), 10)          # the kept one and 9 lines
        self.assertTrue(all(l.endswith(" FORCE=1") for l in pa))

    def test_refuses_the_rest(self):
        with self.assertRaises(ValueError):
            lc.pa_inline_moves([])
        with self.assertRaises(ValueError):
            lc.pa_inline_moves(["EXCLUDE_OBJECT_START NAME=a", "M112",
                                "EXCLUDE_OBJECT_END NAME=a"])
        with self.assertRaises(ValueError):    # cut off
            lc.pa_inline_moves(self.plan()[:-20])


class CommandTests(unittest.TestCase):
    AREA = dict(PRINT_MIN="100,100", PRINT_MAX="200,200")

    def make(self, analyze=None, local=False, objects=()):
        lidar, printer = make_lidar(
            {"service": "127.0.0.1:7131"} if local else None,
            saved={"filament_pa": {"PETG|0.4": 0.05}})
        ps = printer.lookup_object("print_stats")
        ps.state, ps.filename = "printing", FILE
        self.heater = FakeHeater(150.0, 150.0)
        printer.lookup_object("toolhead").extruder.heater = self.heater
        self.asked = []
        result = analyze if analyze is not None else {
            "pa": {"ok": True, "pa": 0.0412},
            "pas": {"lidar": {"report": ["LiDAR PA fit: PA 0.0412"]}}}

        def svc(msg, timeout=None):
            self.asked.append(msg["cmd"])
            if msg["cmd"] == "pf_plan":
                return dict(lidar_pa_flow.plan_pa_flow(msg["params"]),
                            ok=True)
            if msg["cmd"] == "pf_analyze":
                if isinstance(result, Exception):
                    raise result
                return result
            if msg["cmd"] == "photo":
                return {"ok": True, "median": 12.0}
            if msg["cmd"] == "auto_exposure":
                return {"ok": True, "exposure": 90, "x_range": [-14, 14]}
            return {"ok": True}
        lidar._svc = Recorder(fn=svc)
        self.scripts, self.failing, self.scans = [], None, []
        lidar._scan_dwell = lambda name, x, y0, y1, step, z, job=None: \
            self.scans.append((name, x, y0, y1, z, job, len(self.scripts)))

        def script(s):
            for line in s.split("\n"):
                if self.failing and line.startswith(self.failing):
                    raise command_error("failed: " + line)
                self.scripts.append(line)
                m = re.match(r"M10[49] S(\d+)", line)
                if m:
                    self.heater.target = float(m.group(1))
        gcode = printer.lookup_object("gcode")
        gcode.run_script_from_command = script
        self.said = []
        say = gcode.respond_info
        gcode.respond_info = lambda m, log=True: (self.said.append(m),
                                                  say(m, log))[0]
        return lidar, printer

    def run_all(self, printer, **area):
        run_command(printer, "LIDAR_PRINT_PA", STEP="PLAN",
                    **dict(START, **(area or self.AREA)))
        run_command(printer, "LIDAR_PRINT_PA", STEP="BARE")
        self.heater.target = 220.0         # START_PRINT's M109
        del self.scripts[:]
        run_command(printer, "LIDAR_PRINT_PA", STEP="PRINT")

    def text(self):
        return "\n".join(self.said)

    def test_measures_and_uses_it(self):
        lidar, printer = self.make()
        self.run_all(printer)
        s = self.scripts
        save = [l for l in s if l.startswith("SAVE_VARIABLE")]
        self.assertEqual(len(save), 1, self.text())
        self.assertIn("'%s':0.0412" % KEY, save[0])
        self.assertIn("'PETG|0.4':0.05", save[0])     # the others stay
        apply = [l for l in s if l.startswith("FILAMENT_APPLY")]
        self.assertEqual(apply, ['FILAMENT_APPLY NAME="PLA Matte @K1"'
                                 ' TYPE="PLA" TEMP=220 NOZZLE=0.4'])
        self.assertIn("0.0412", self.text())
        self.assertIsNone(lidar.ppa)

    def test_the_lidar_measures_not_the_camera(self):
        lidar, printer = self.make()
        run_command(printer, "LIDAR_PRINT_PA", STEP="PLAN",
                    **dict(START, **self.AREA))
        test = lidar.ppa["test"]
        self.assertEqual(test["pa"]["method"], "lidar")
        self.assertEqual(test["photos"], [])
        run_command(printer, "LIDAR_PRINT_PA", STEP="BARE")
        self.heater.target = 220.0
        del self.scripts[:]
        run_command(printer, "LIDAR_PRINT_PA", STEP="PRINT")
        self.assertNotIn("photo", self.asked)
        # the same strip bare and printed, for the job that is analysed
        bare, done = self.scans
        self.assertEqual((bare[0], done[0]), ("pf_pa_base", "pf_pa_scan"))
        self.assertEqual(bare[1:6], done[1:6])
        self.assertEqual(bare[5], test["job"])
        # scanned after the lines and the cool-down
        self.assertGreater(done[6], self.scripts.index(
            "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=155"))

    def test_ends_as_it_began(self):
        lidar, printer = self.make()
        self.run_all(printer)
        s = self.scripts
        self.assertEqual(s[0], "SAVE_GCODE_STATE NAME=_lidar_print_pa")
        self.assertIn("RESTORE_GCODE_STATE NAME=_lidar_print_pa", s)
        self.assertIn("SET_VELOCITY_LIMIT ACCEL=10000", s)
        self.assertEqual([l for l in s if l.startswith("M106")][-1],
                         "M106 S0")
        # heated again, last of all; parked where the purge starts
        self.assertEqual(s[-1], "M109 S220")
        self.assertIn("_SAF_SMART_PARK PRINT_MIN=100.000,100.000"
                      " PRINT_MAX=200.000,200.000", s)
        # the state is back before the filament's values are set again
        self.assertLess(s.index("RESTORE_GCODE_STATE NAME=_lidar_print_pa"),
                        [i for i, l in enumerate(s)
                         if l.startswith("FILAMENT_APPLY")][0])

    def test_nothing_printed_on_the_part(self):
        lidar, printer = self.make()
        self.run_all(printer)
        busy = (82.0, 82.0, 218.0, 218.0)
        pos, low = [0.0, 0.0], False
        for l in self.scripts:
            if not l.startswith(("G0 ", "G1 ")):
                continue
            w = dict((t[0], float(t[1:])) for t in l.split()[1:])
            low = w.get("Z", 0.0 if low else 9.0) < 1.0
            pos = [w.get("X", pos[0]), w.get("Y", pos[1])]
            if low:
                self.assertFalse(busy[0] < pos[0] < busy[2]
                                 and busy[1] < pos[1] < busy[3], l)

    def test_every_pa_line_is_forced(self):
        # the macro would put the saved PA in the place of a plain one
        lidar, printer = self.make()
        self.run_all(printer)
        pa = [l for l in self.scripts if l.startswith("SET_PRESSURE_")]
        self.assertGreater(len(pa), 9)
        self.assertTrue(all("FORCE=1" in l for l in pa))

    def check_goes_on(self, printer, why):
        """No step raised; the print keeps its PA and gets a hot nozzle."""
        self.assertIn(why, self.text())
        self.assertFalse([l for l in self.scripts if l.startswith(
            ("SAVE_VARIABLE", "FILAMENT_APPLY"))])

    def test_unclear_result_keeps_the_pa(self):
        lidar, printer = self.make({"pa": {"ok": False,
                                           "reason": "too noisy"}})
        self.run_all(printer)
        self.check_goes_on(printer, "too noisy")
        self.assertEqual(self.scripts[-1], "M109 S220")

    def test_analysis_fails(self):
        lidar, printer = self.make(command_error("Pi gone"))
        self.run_all(printer)
        self.check_goes_on(printer, "Pi gone")
        self.assertEqual(self.scripts[-1], "M109 S220")

    def test_error_in_the_lines(self):
        for bad in ("G1 X", "TEMPERATURE_WAIT", "SAVE_GCODE_STATE"):
            lidar, printer = self.make()
            run_command(printer, "LIDAR_PRINT_PA", STEP="PLAN",
                        **dict(START, **self.AREA))
            run_command(printer, "LIDAR_PRINT_PA", STEP="BARE")
            self.heater.target = 220.0
            self.failing = bad
            run_command(printer, "LIDAR_PRINT_PA", STEP="PRINT")
            self.check_goes_on(printer, "failed: " + bad)
            self.assertEqual(self.heater.target, 220.0, bad)

    def test_skips_say_why(self):
        for kw, area, why in (
                ({}, dict(PRINT_MIN="10,10", PRINT_MAX="290,275"),
                 "no free 38x124"),
                ({}, {"PRINT_MIN": ""}, "does not say where"),
                ({"local": True}, self.AREA, "needs the Pi")):
            lidar, printer = self.make(**kw)
            self.run_all(printer, **area)
            self.assertEqual(self.scripts, [], why)
            self.assertIn(why, self.text())
            self.assertEqual(len(self.said), 1, self.said)
            self.assertIsNone(lidar.ppa)

    def test_keep_out_everywhere(self):
        lidar, printer = self.make()
        printer.lookup_object("keep_out").fail = "zone"
        self.run_all(printer)
        self.assertEqual(self.scripts, [])
        self.assertIn("no free 38x124", self.text())
        self.assertNotIn("pf_plan", self.asked)

    def test_plan_of_another_file_is_dropped(self):
        lidar, printer = self.make()
        run_command(printer, "LIDAR_PRINT_PA", STEP="PLAN",
                    **dict(START, **self.AREA))
        printer.lookup_object("print_stats").filename = "other.gcode"
        self.assertIsNone(lidar._ppa_area())
        del self.scripts[:]
        run_command(printer, "LIDAR_PRINT_PA", STEP="BARE")
        run_command(printer, "LIDAR_PRINT_PA", STEP="PRINT")
        self.assertEqual(self.scripts, [])

    def test_mesh_covers_the_spot(self):
        lidar, printer = self.make()

        class EO:
            def get_status(self, eventtime):
                return {"objects": [{"name": "a", "polygon": [
                    [100, 100], [200, 100], [200, 200], [100, 200]]}]}
        printer.add_object("exclude_object", EO())
        o = {"adaptive": 1, "z": 3.0}
        gc = lambda: None
        gc.respond_info = lambda m: None
        gc.error = command_error
        plain = lidar._area(gc, dict(o), False)
        run_command(printer, "LIDAR_PRINT_PA", STEP="PLAN",
                    **dict(START, **self.AREA))
        a = lidar._ppa_area()
        x0, x1, y0, y1 = lidar._area(gc, dict(o), False)
        self.assertNotEqual((x0, x1, y0, y1), plain)
        self.assertTrue(x0 <= a[0] and x1 >= a[2] and y0 <= a[1]
                        and y1 >= a[3], (x0, x1, y0, y1, a))

    def test_bad_step(self):
        lidar, printer = self.make()
        with self.assertRaises(command_error):
            run_command(printer, "LIDAR_PRINT_PA", STEP="X")


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class MacroTests(unittest.TestCase):
    def lines(self, macro, on, params=None, raw="", filename=FILE):
        cfg = load_cfg("tuning.cfg")
        over = dict((s, {"value": 0.0}) for s in cfg.sections()
                    if s.startswith("output_pin "))
        over["output_pin PA_Calibration"] = {"value": float(on)}
        over["print_stats"] = {"state": "printing", "filename": filename,
                               "info": {}}
        return render(cfg, "gcode_macro " + macro,
                      make_printer(cfg, over), params, raw).lines

    def test_three_steps(self):
        L = self.lines("_SAF_START_PRINT_BEFORE_BED_MESH", 1, {}, "A=1")
        self.assertIn("_PRINT_PA STEP=PLAN A=1", L)
        self.assertLess(L.index("LIDAR_PREFLIGHT A=1"),
                        L.index("_PRINT_PA STEP=PLAN A=1"))
        self.assertEqual(self.lines("_LIDAR_PRINT_SCAN", 1)[0],
                         "_PRINT_PA STEP=BARE")
        self.assertEqual(self.lines("_SAF_LINE_PURGE", 1)[0],
                         "_PRINT_PA STEP=PRINT")

    def test_off_changes_nothing(self):
        for m in ("_SAF_START_PRINT_BEFORE_BED_MESH", "_LIDAR_PRINT_SCAN",
                  "_SAF_LINE_PURGE"):
            self.assertFalse([l for l in self.lines(m, 0) if "PRINT_PA" in l])

    def test_not_in_the_calibration_print(self):
        self.assertEqual(self.lines("_PRINT_PA", 1, {}, "STEP=PLAN"),
                         ["LIDAR_PRINT_PA STEP=PLAN"])
        self.assertEqual(self.lines("_PRINT_PA", 1, {}, "STEP=PLAN",
                                    "lidar_pa_flow_test.gcode"), [])


if __name__ == "__main__":
    unittest.main()
