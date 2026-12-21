"""probe_retry: counter parse and a failing SAVE_VARIABLE (P13).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_probe_retry.py
"""
import unittest
from unittest import mock

from tests.klippy_stub import (FakeConfig, FakePrinter, FakeSaveVariables,
                               command_error)
from tests.test_plugins_fakes import (FakeGCmd, FakeGCodeMove, ScriptedGCode,
                                      _params, load)

GLITCH = "Probe triggered prior to movement"


class Rig:
    def __init__(self, variables=None, save_fails=False):
        self.mod = load("probe_retry")
        self.gcode = ScriptedGCode()
        self.printer = FakePrinter(gcode=self.gcode)
        self.sv = FakeSaveVariables(variables)
        self.printer.add_object("save_variables", self.sv)
        self.printer.add_object("gcode_move", FakeGCodeMove())
        self.save_fails = save_fails
        self.pr = self.mod.load_config(
            FakeConfig({}, self.printer, name="probe_retry"))
        self.gcode.on("SAVE_VARIABLE", self._save)

    def _save(self, line):
        if self.save_fails:
            raise command_error("Unable to save variable")
        self.sv.cmd_SAVE_VARIABLE(FakeGCmd(_params(line), self.gcode))

    def saves(self):
        return self.gcode.lines_starting("SAVE_VARIABLE")


class TestCount(unittest.TestCase):
    def test_count_int_counter(self):
        r = Rig({"probe_glitches": 3})
        self.assertEqual(r.pr._count("probe_glitches"), 4)
        self.assertEqual(r.sv.allVariables["probe_glitches"], 4)

    def test_count_missing_counter(self):
        r = Rig({})
        self.assertEqual(r.pr._count("probe_glitches"), 1)

    def test_count_non_int_counter(self):
        r = Rig({"probe_glitches": "abc"})
        self.assertEqual(r.pr._count("probe_glitches"), 1)
        self.assertEqual(r.saves(),
                         ["SAVE_VARIABLE VARIABLE=probe_glitches VALUE=1"])

    def test_count_none_counter(self):
        r = Rig({"probe_glitches": None})
        self.assertEqual(r.pr._count("probe_glitches"), 1)

    def test_count_float_string(self):
        r = Rig({"probe_glitches": "3.0"})
        self.assertEqual(r.pr._count("probe_glitches"), 4)
        self.assertEqual(r.saves(),
                         ["SAVE_VARIABLE VARIABLE=probe_glitches VALUE=4"])

    def test_count_save_failure_ignored(self):
        r = Rig({"probe_glitches": 3}, save_fails=True)
        with mock.patch.object(r.mod.logging, "exception") as lex:
            self.assertEqual(r.pr._count("probe_glitches"), 4)
        self.assertTrue(lex.called)

    def test_count_without_save_variables(self):
        r = Rig()
        del r.printer.objects["save_variables"]
        self.assertIsNone(r.pr._count("probe_glitches"))


class TestRetry(unittest.TestCase):
    def test_retry_goes_on_after_save_failure(self):
        r = Rig({"probe_glitches": 3}, save_fails=True)
        probes = []

        def probe(line):
            probes.append(line)
            if len(probes) == 1:
                raise command_error(GLITCH)
        r.gcode.on("PROBE", probe)
        with mock.patch.object(r.mod.logging, "exception"):
            r.gcode.commands["PROBE_RETRY"](
                FakeGCmd({"SAMPLES": "1"}, r.gcode))
        self.assertEqual(probes, ["PROBE SAMPLES=1", "PROBE SAMPLES=1"])
        self.assertTrue(any("retry 1/2, 4 so far (probe_glitches)" in m
                            for m in r.gcode.responses), r.gcode.responses)

    def test_other_error_raises(self):
        r = Rig({})

        def probe(line):
            raise command_error("Must home first")
        r.gcode.on("PROBE", probe)
        with self.assertRaises(command_error):
            r.gcode.commands["PROBE_RETRY"](FakeGCmd({}, r.gcode))
        self.assertEqual(r.saves(), [])


if __name__ == "__main__":
    unittest.main()
