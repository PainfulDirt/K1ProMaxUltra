"""nozzle_wipe: temperature waits, Z offset, scrub safety (P1, P4, P8, P15).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_nozzle_wipe.py
"""
import re
import unittest
from unittest import mock

from tests.klippy_stub import FakeConfig, FakePrinter, command_error
from tests.test_plugins_fakes import (FakeExtruder, FakeGCmd, FakeGCodeMove,
                                      FakeHeater, FakeKeepOut, FakeLoadCell,
                                      FakeLoadCellObj, ScriptedGCode,
                                      ToolheadWithStatus, load)

START = [150.0, 150.0, 2.0, 0.0]


class Rig:
    def __init__(self, temp=25.0, target=0.0, z_offset=0.0):
        self.mod = load("nozzle_wipe")
        self.gcode = ScriptedGCode()
        self.printer = FakePrinter(gcode=self.gcode)
        self.heater = FakeHeater(temp, target)
        self.printer.add_object("extruder", FakeExtruder(self.heater))
        self.toolhead = ToolheadWithStatus(START)
        self.printer.add_object("toolhead", self.toolhead)
        self.printer.add_object("gcode_move", FakeGCodeMove(z_offset))
        self.lc = FakeLoadCell()
        self.printer.add_object("load_cell_probe", FakeLoadCellObj(self.lc))
        self.nw = self.mod.load_config(
            FakeConfig({}, self.printer, name="nozzle_wipe"))

        # G-code moves move the toolhead (no offset in these tests' moves
        # that matter for the toolhead position)
        def follow(line):
            self.toolhead.position[:3] = list(self.gcode.xyz)
        self.gcode.on("G0", follow)
        self.gcode.on("G1", follow)

    def cmd(self, name, **params):
        fn = self.gcode.commands[name]
        return fn(FakeGCmd(params, self.gcode))

    def temp_lines(self):
        return [l for l in self.gcode.lines
                if l.startswith(("M104", "M109", "TEMPERATURE_WAIT"))]


class TestTemp(unittest.TestCase):
    def test_temp_zero_no_wait(self):
        r = Rig(temp=200.0)
        r.nw._temp(0)
        self.assertEqual(r.gcode.lines, ["M104 S0"])

    def test_temp_cooling_floor_40(self):
        r = Rig(temp=60.0)
        r.nw._temp(20)
        self.assertEqual(r.gcode.lines, [
            "M104 S20", "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=40"])

    def test_temp_cooling_normal(self):
        r = Rig(temp=200.0)
        r.nw._temp(150)
        self.assertEqual(r.gcode.lines, [
            "M104 S150", "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=155"])

    def test_temp_heating(self):
        r = Rig(temp=25.0)
        r.nw._temp(150)
        self.assertEqual(r.gcode.lines, ["M109 S150"])

    def test_after_temp_zero_finishes(self):
        r = Rig(temp=200.0)
        r.cmd("NOZZLE_WIPE", AFTER_TEMP="0")
        self.assertFalse([l for l in r.gcode.lines
                          if l.endswith("MAXIMUM=5")])
        self.assertEqual(r.temp_lines()[-1], "M104 S0")


class TestPress(unittest.TestCase):
    def test_press_subtracts_gcode_offset(self):
        r = Rig(z_offset=0.15)
        r.lc.last_z_result = 0.0
        with mock.patch.object(r.mod.random, "uniform", lambda a, b: a):
            r.cmd("NOZZLE_WIPE")
        self.assertIn("G1 Z0.000 F300", r.gcode.lines)
        drag = [l for l in r.gcode.lines
                if re.match(r"^G1 X\S+ Z\S+ F120$", l)]
        self.assertTrue(drag)
        self.assertTrue(drag[0].endswith("Z-0.300 F120"), drag[0])
        self.assertEqual(r.nw.strip[1], 0.0)
        self.assertEqual(r.nw.strip[3], r.printer.reactor.monotonic())
        # the wipe is over
        self.assertFalse(r.nw.active)


class TestScrub(unittest.TestCase):
    def fresh(self, r, age=0.0, z=0.0):
        r.nw.strip = (40.0, z, 0.0, r.printer.reactor.monotonic() - age)

    def assert_skipped(self, r):
        self.assertTrue(any("no fresh strip height" in m
                            for m in r.gcode.responses), r.gcode.responses)
        self.assertFalse([l for l in r.gcode.lines if l.startswith("G1")])
        self.assertEqual(r.toolhead.moves, [])

    def test_scrub_skips_without_strip(self):
        r = Rig(temp=150.0, target=150.0)
        r.cmd("NOZZLE_SCRUB")
        self.assert_skipped(r)
        self.assertIn("Nozzle scrub skipped: no fresh strip height (run"
                      " NOZZLE_WIPE)", r.gcode.responses)

    def test_scrub_skips_stale_strip(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r, age=1801.0)
        r.cmd("NOZZLE_SCRUB")
        self.assert_skipped(r)

    def test_scrub_skips_strip_off_surface(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r, z=0.6)
        r.cmd("NOZZLE_SCRUB")
        self.assert_skipped(r)

    def test_scrub_ok_goes_back(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r)
        ko = FakeKeepOut()
        r.printer.add_object("keep_out", ko)
        r.cmd("NOZZLE_SCRUB")
        self.assertEqual(r.toolhead.position[:3], START[:3])
        self.assertEqual(ko.calls[-1][1], (START[0], START[1]))
        self.assertFalse(r.nw.active)

    def test_scrub_error_recovers(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r)

        def boom(line):
            raise command_error("extruder jammed")
        r.gcode.on("G1 E", boom)
        r.cmd("NOZZLE_SCRUB")          # no exception escapes
        self.assertTrue(any(m.startswith("Nozzle scrub failed: extruder"
                                         " jammed") for m in r.gcode.responses))
        fail_at = max(i for i, l in enumerate(r.gcode.lines)
                      if l.startswith("G1 E"))
        self.assertIn("M106 S0", r.gcode.lines[fail_at + 1:])
        self.assertEqual(r.toolhead.position[:3], START[:3])
        last = r.toolhead.moves[-1][0]
        self.assertEqual(last[2], START[2])
        self.assertIs(r.nw.active, False)
        self.assertEqual(r.heater.target_temp, 150.0)
        self.assertEqual(r.temp_lines()[-1], "M109 S150")

    def test_scrub_internal_error_is_command_error(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r)

        def boom(line):
            raise KeyError("x")
        r.gcode.on("G1 E", boom)
        with self.assertLogs(level="ERROR"):
            with self.assertRaises(command_error):
                r.cmd("NOZZLE_SCRUB")
        self.assertEqual(r.toolhead.position[:3], START[:3])
        self.assertIs(r.nw.active, False)

    def test_scrub_return_blocked(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r)
        r.printer.add_object("keep_out",
                             FakeKeepOut(lambda a, b: "zone1"))

        def boom(line):
            raise command_error("extruder jammed")
        r.gcode.on("G1 E", boom)
        with self.assertRaises(command_error):
            r.cmd("NOZZLE_SCRUB")
        self.assertTrue(r.toolhead.moves)
        for coord, _ in r.toolhead.moves:
            self.assertIsNone(coord[0])
            self.assertIsNone(coord[1])
        self.assertIs(r.nw.active, False)


if __name__ == "__main__":
    unittest.main()
