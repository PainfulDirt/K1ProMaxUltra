"""nozzle_growth: how much longer the nozzle gets per degree.

    python3 -I -m unittest discover -s tests -t . -p test_plugins_nozzle_growth.py
"""
import shlex
import unittest

from tests.klippy_stub import (FakeConfig, FakePrinter, FakeSaveVariables,
                               command_error)
from tests.test_plugins_fakes import (FakeExtruder, FakeGCmd, FakeHeater,
                                      FakeHeaterBed, FakeLoadCell,
                                      FakeLoadCellObj,
                                      FakePrintStats, FakeProbe,
                                      ScriptedGCode, ToolheadWithStatus,
                                      _params, load)


class ConfigFile:
    def __init__(self, ref=(153.0, 173.3)):
        self.ref = ref

    def get_status(self, eventtime):
        return {"settings": {"bed_mesh": {"zero_reference_position":
                                          self.ref}}}


class Rig:
    """The nozzle gets k mm/C longer; the probe and the nozzle both see the
    plate move by bed(t); the probe itself drifts by drift mm/s."""

    def __init__(self, k=0.0006, drift=0.0, bed=None, variables=None,
                 state="standby", options=None, start=150.0, bed_target=60.0):
        self.mod = load("nozzle_growth")
        self.gcode = ScriptedGCode()
        self.printer = FakePrinter(gcode=self.gcode)
        self.re = self.printer.reactor
        self.k, self.drift = k, drift
        self.bed = bed or (lambda t: 0.0)
        self.ooze = lambda n: 0.0
        self.heater = FakeHeater(start, start)
        self.printer.add_object("extruder", FakeExtruder(self.heater))
        self.heater_bed = FakeHeaterBed(bed_target, bed_target)
        self.heater_bed.attach(self.gcode)
        self.printer.add_object("heater_bed", self.heater_bed)
        self.probe = FakeProbe(1.326)
        self.printer.add_object("probe", self.probe)
        self.lc = FakeLoadCell()
        self.printer.add_object("load_cell_probe", FakeLoadCellObj(self.lc))
        th = ToolheadWithStatus()
        self.toolhead = th
        self.printer.add_object("toolhead", th)
        self.printer.add_object("configfile", ConfigFile())
        self.printer.add_object("print_stats", FakePrintStats(state))
        self.sv = FakeSaveVariables(variables)
        self.printer.add_object("save_variables", self.sv)
        self.touches = []
        for word, fn in (("M104", self._heat), ("M109", self._heat),
                         ("G4", self._dwell), ("PROBE", self._probe),
                         ("LOAD_CELL_PROBE", self._touch),
                         ("SAVE_VARIABLE", self._save)):
            self.gcode.on(word, fn)
        self.ng = self.mod.load_config(FakeConfig(
            options or {}, self.printer, name="nozzle_growth"))

    def _heat(self, line):
        self.heater.set_temp(float(_params(line)["S"]))
        self.heater.temp = self.heater.target_temp
        self.re.advance(15.0)

    def _dwell(self, line):
        self.re.advance(float(_params(line)["P"]) / 1000.0)

    def _probe(self, line):
        self.re.advance(8.0)
        t = self.re.monotonic() - 1000.0
        self.probe.last_z_result = 1.326 + self.bed(t) + self.drift * t

    def _touch(self, line):
        self.re.advance(8.0)
        t = self.re.monotonic() - 1000.0
        self.touches.append((line, self.heater.temp,
                             self.heater_bed.heater.target_temp,
                             tuple(self.gcode.xyz)))
        self.lc.last_z_result = (self.bed(t) + self.k
                                 * (self.heater.temp - 150.0)
                                 + self.ooze(len(self.touches)))

    def _save(self, line):
        params = dict(w.split("=", 1) for w in shlex.split(line)[1:])
        self.sv.cmd_SAVE_VARIABLE(FakeGCmd(params, self.gcode))

    def cmd(self, name, **params):
        self.gcode.commands[name](FakeGCmd(params, self.gcode))
        return "\n".join(self.gcode.responses)

    @property
    def saved(self):
        return self.sv.allVariables.get("nozzle_growth")


class TestFit(unittest.TestCase):
    def test_growth_is_told_from_drift_in_time(self):
        mod = load("nozzle_growth")
        temps = [100, 125, 150, 170, 150, 125, 100]
        meas = [(t, 90.0 * i, 0.4 + 0.0007 * (t - 150) + 2e-5 * 90.0 * i)
                for i, t in enumerate(temps)]
        k, drift, rms, worst, err = mod.fit_growth(meas)
        self.assertAlmostEqual(k, 0.0007, 7)
        self.assertAlmostEqual(drift, 2e-5, 9)
        self.assertLess(rms, 1e-7)
        self.assertLess(worst, 1e-7)
        self.assertLess(err, 1e-7)

    def test_too_few_temperatures(self):
        mod = load("nozzle_growth")
        with self.assertRaises(ValueError):
            mod.fit_growth([(150, 0, 0.1), (150, 90, 0.1), (150, 180, 0.1),
                            (150, 270, 0.1)])
        with self.assertRaises(ValueError):
            mod.fit_growth([(100, 0, 0.1), (150, 90, 0.1), (170, 180, 0.1)])


class TestCalibrate(unittest.TestCase):
    def test_measures_and_saves(self):
        r = Rig(k=0.0006, drift=1e-5,
                bed=lambda t: 0.03 * (1 - 2.718 ** (-t / 300.0)))
        text = r.cmd("NOZZLE_GROWTH_CALIBRATE")
        self.assertAlmostEqual(r.saved["k"], 0.6, 1)
        self.assertEqual(r.saved["ref"], 220.0)
        self.assertRegex(text, r"growth: 0\.(5[89]|6[012]) ")
        self.assertIn("\n  saved;", text)
        # one throw-away tap, then up and down again
        self.assertEqual([t[1] for t in r.touches],
                         [100, 100, 125, 150, 170, 150, 125, 100])

    def test_same_spot_for_both_sensors_and_bed_heater_off(self):
        r = Rig()
        r.cmd("NOZZLE_GROWTH_CALIBRATE")
        self.assertEqual(set(t[3][:2] for t in r.touches), {(168.0, 173.3)})
        moves = r.gcode.lines_starting("G0 X")
        self.assertIn("G0 X168.00 Y153.00 F9000", moves)
        # the bed heater is off for the touches and back on afterwards
        self.assertEqual(set(t[2] for t in r.touches), {0.0})
        self.assertEqual(r.heater_bed.heater.target_temp, 60.0)

    def test_nozzle_goes_back_to_its_target(self):
        r = Rig(start=150.0)
        r.cmd("NOZZLE_GROWTH_CALIBRATE")
        self.assertEqual(r.heater.target_temp, 150.0)
        self.assertEqual(r.gcode.xyz[2], 10.0)

    def test_ooze_is_not_saved(self):
        # after the hottest step a string hangs on the nozzle
        r = Rig()
        r.ooze = lambda n: 0.05 if n == 7 else 0.0
        text = r.cmd("NOZZLE_GROWTH_CALIBRATE")
        self.assertIsNone(r.saved)
        self.assertIn("not saved", text)

    def test_implausible_growth_is_not_saved(self):
        for k in (-0.0006, 0.0, 0.004):
            with self.subTest(k=k):
                r = Rig(k=k, variables={"nozzle_growth": {"k": 0.5,
                                                          "ref": 220.0}})
                self.assertIn("not saved", r.cmd("NOZZLE_GROWTH_CALIBRATE"))
                self.assertEqual(r.saved["k"], 0.5)

    def test_save_0_only_reports(self):
        r = Rig()
        self.assertIn("SAVE=0", r.cmd("NOZZLE_GROWTH_CALIBRATE", SAVE="0"))
        self.assertIsNone(r.saved)

    def test_refuses(self):
        for kw, params in (({"state": "printing"}, {}),
                           ({"state": "paused"}, {}),
                           ({}, {"TEMPS": "100,125,150,220"}),
                           ({}, {"TEMPS": "100,150"}),
                           ({}, {"TEMPS": "100,x,150"}),
                           ({}, {"TEMPS": "20,100,150"})):
            with self.subTest(kw=kw, params=params):
                r = Rig(**kw)
                with self.assertRaises(command_error):
                    r.cmd("NOZZLE_GROWTH_CALIBRATE", **params)
                self.assertEqual(r.gcode.lines, [])

    def test_refuses_when_not_homed(self):
        r = Rig()
        r.toolhead.homed_axes = "xy"
        with self.assertRaises(command_error):
            r.cmd("NOZZLE_GROWTH_CALIBRATE")
        self.assertEqual(r.gcode.lines, [])

    def test_a_failed_touch_lifts_and_restores_the_heaters(self):
        r = Rig()

        def boom(line):
            if len(r.touches) == 4:
                raise command_error("tap quality")
        r.gcode.on("LOAD_CELL_PROBE", boom)
        with self.assertRaises(command_error) as cm:
            r.cmd("NOZZLE_GROWTH_CALIBRATE")
        self.assertIn("tap quality", str(cm.exception))
        self.assertEqual(r.gcode.xyz[2], 10.0)
        self.assertEqual(r.heater_bed.heater.target_temp, 60.0)
        self.assertEqual(r.heater.target_temp, 150.0)
        self.assertIsNone(r.saved)

    def test_cold_nozzle_and_bed_stay_off_afterwards(self):
        r = Rig(start=0.0, bed_target=0.0)
        r.heater.temp = 25.0
        r.cmd("NOZZLE_GROWTH_CALIBRATE")
        self.assertEqual(r.heater.target_temp, 0.0)
        self.assertEqual(r.gcode.lines_starting("SET_HEATER_TEMPERATURE"), [])


class TestGrowthCommand(unittest.TestCase):
    def test_shows_sets_and_clears(self):
        r = Rig()
        self.assertIn("nothing saved", r.cmd("NOZZLE_GROWTH"))
        r.cmd("NOZZLE_GROWTH", VALUE="0.7")
        self.assertEqual((r.saved["k"], r.saved["ref"]), (0.7, 220.0))
        text = r.cmd("NOZZLE_GROWTH")
        # what it does to a 250 C first layer
        self.assertIn("250C +0.021", text)
        r.cmd("NOZZLE_GROWTH", VALUE="0")
        self.assertFalse(r.saved)

    def test_refuses_an_implausible_value(self):
        r = Rig()
        for v in ("-1", "5"):
            with self.assertRaises(command_error):
                r.cmd("NOZZLE_GROWTH", VALUE=v)


if __name__ == "__main__":
    unittest.main()
