"""Smoke tests of the plugin test fakes (tests/test_plugins_fakes.py). Run
from the repo root:

    python3 -I -m unittest discover -s tests -t . -p test_plugins_fakes_smoke.py
"""
import unittest

from tests.klippy_stub import FakePrinter, command_error
from tests.test_plugins_fakes import (FakeGCmd, FakeHeaterBed, FakeKeepOut,
                                      ScriptedGCode, ToolheadWithStatus, load)


class TestScriptedGCode(unittest.TestCase):
    def test_scripted_gcode_tracks_xyz(self):
        g = ScriptedGCode()
        g.run_script_from_command("G90\nG0 X10 Y20 F900\nG0 Z5")
        self.assertEqual(g.xyz, [10, 20, 5])
        self.assertEqual(len(g.lines), 3)

    def test_handler_called(self):
        g = ScriptedGCode()
        seen = []
        g.on("PROBE", seen.append)
        g.run_script_from_command("G0 Z5\nPROBE SAMPLES=3\nG0 Z5")
        self.assertEqual(seen, ["PROBE SAMPLES=3"])

    def test_handler_may_raise_and_prefix(self):
        g = ScriptedGCode()

        def boom(line):
            raise command_error("no")
        g.on("G1 E", boom)
        g.run_script_from_command("G1 X5")
        with self.assertRaises(command_error):
            g.run_script_from_command("G1 E1.00 F60")

    def test_relative_and_async(self):
        g = ScriptedGCode()
        g.run_script_from_command("G0 X1 Y1 Z1\nG91\nG1 X2 Z-0.5\nG90")
        self.assertEqual(g.xyz, [3, 1, 0.5])
        g.run_script("M117 hi")
        self.assertEqual(g.async_lines, ["M117 hi"])


class TestFakes(unittest.TestCase):
    def test_gcmd_limits(self):
        g = ScriptedGCode()
        cmd = FakeGCmd({"TEMP": "200", "N": "0"}, g)
        self.assertEqual(cmd.get_float("TEMP"), 200.0)
        self.assertEqual(cmd.get_float("MISSING", 1.5), 1.5)
        with self.assertRaises(command_error):
            cmd.get_int("N", minval=1)
        with self.assertRaises(command_error):
            cmd.get("MISSING")
        cmd.respond_info("x")
        self.assertEqual(g.responses, ["x"])
        self.assertIs(cmd.error, command_error)

    def test_heater_bed_handlers(self):
        g = ScriptedGCode()
        bed = FakeHeaterBed(0.0, 25.0, gcode=g)
        g.run_script_from_command("M190 S60")
        self.assertEqual((bed.heater.target_temp, bed.heater.temp),
                         (60.0, 60.0))
        g.run_script_from_command(
            "SET_HEATER_TEMPERATURE HEATER=heater_bed TARGET=0")
        self.assertEqual(bed.heater.target_temp, 0.0)

    def test_keep_out_and_toolhead(self):
        ko = FakeKeepOut(lambda a, b: "zone1" if b[1] > 290 else None)
        ko.check_segment((0, 0), (0, 10))
        with self.assertRaises(command_error):
            ko.check_segment((0, 0), (0, 300))
        st = ToolheadWithStatus().get_status(0.0)
        self.assertEqual(st["homed_axes"], "xyz")
        self.assertEqual(st["axis_maximum"], [306.5, 306, 300])

    def test_load_registers_module(self):
        import sys
        mod = load("probe_retry")
        self.assertIs(sys.modules[mod.__name__], mod)
        FakePrinter()


if __name__ == "__main__":
    unittest.main()
