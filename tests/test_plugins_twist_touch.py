"""twist_touch: pass check, failure path, API checks (P7, P9, P10, P11).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_twist_touch.py
"""
import unittest

from tests.klippy_stub import FakeConfig, FakePrinter, command_error
from tests.test_plugins_fakes import (FakeBedMesh, FakeGCmd, FakeGCodeMove,
                                      FakeLoadCell, FakeLoadCellObj,
                                      FakeProbe, ScriptedGCode,
                                      ToolheadWithStatus, load)

OLD_TABLE = [0.0] * 7


def end_spot_meas(n=7, bad_spot=6, bad_pass=1, value=0.05):
    """pass 0 at spot i at time i; pass 1 at spot i at time n+(n-1-i)."""
    meas = []
    for i in range(n):
        meas.append((i, 0, float(i), value if (i, 0) == (bad_spot, bad_pass)
                     else 0.0))
    for i in reversed(range(n)):
        meas.append((i, 1, float(n + (n - 1 - i)),
                     value if (i, 1) == (bad_spot, bad_pass) else 0.0))
    return meas


# --- Kalico aug2026 shapes ---------------------------------------------------
class LegacyATCChanged:
    """aug2026 axis_twist_compensation without get_z_compensation_value."""

    def __init__(self, table=None):
        self.z_compensations = list(table if table is not None else OLD_TABLE)
        self.compensation_start_x = 30.0
        self.compensation_end_x = 270.0
        self.calibrate_start_x = 30.0
        self.calibrate_end_x = 270.0
        self.calibrate_y = 150.0

    def clear_compensations(self, axis):
        self.z_compensations = []


class LegacyATC(LegacyATCChanged):
    def get_z_compensation_value(self, pos):
        return 0.0


# --- Kalico nov2026 shapes ---------------------------------------------------
class NovATC:
    """No _create_compensation: an API change."""

    def __init__(self):
        self.config = FakeConfig({"calibrate_start_x": 30,
                                  "calibrate_end_x": 270,
                                  "calibrate_y": 150})

    def get_compensation(self, probe):
        return None


def _import_legacy_mesh(values, probe):   # what the nov2026 module has
    return None


class ProbeList:
    def __init__(self, lc, default):
        self.lc, self.default = lc, default

    def get_default_probe(self):
        return self.default

    def get_probe(self, name):
        return self.lc if name == "load_cell_probe" else None


class ConfigFile:
    def __init__(self):
        self.values = {}

    def set(self, section, option, value):
        self.values[(section, option)] = value


class Rig:
    def __init__(self, nov=False, retry=False):
        self.mod = load("twist_touch")
        self.gcode = ScriptedGCode()
        self.gcode.ready_gcode_handlers = {}
        self.printer = FakePrinter(gcode=self.gcode)
        self.probe = FakeProbe()
        self.printer.add_object("probe", self.probe)
        self.lc = FakeLoadCell()
        self.lc._probe = lambda speed, gcmd: ([0.0, 0.0, 0.0], True)
        if nov:
            self.atc = NovATC()
            self.printer.add_object("load_cell_probe", object())
            self.printer.add_object("probe_list",
                                    ProbeList(self.lc, self.probe))
        else:
            self.atc = LegacyATC()
            self.printer.add_object("load_cell_probe",
                                    FakeLoadCellObj(self.lc))
        self.printer.add_object("axis_twist_compensation", self.atc)
        self.printer.add_object("toolhead", ToolheadWithStatus())
        self.printer.add_object("gcode_move", FakeGCodeMove(0.0))
        self.old_mesh = object()
        self.bed_mesh = FakeBedMesh(self.old_mesh)
        self.printer.add_object("bed_mesh", self.bed_mesh)
        self.configfile = ConfigFile()
        self.printer.add_object("configfile", self.configfile)
        if retry:
            self.printer.add_object("probe_retry", object())
        self.tt = self.mod.load_config(
            FakeConfig({}, self.printer, name="twist_touch"))
        # every touch takes time (the drift fit needs distinct times)
        self.gcode.on("LOAD_CELL_PROBE",
                      lambda line: self.printer.reactor.advance(10.0))

    def cmd(self, **params):
        fn = self.gcode.commands["AXIS_TWIST_TOUCH_CALIBRATE"]
        return fn(FakeGCmd(params, self.gcode))

    def fail_load_cell_on(self, n, exc):
        count = [0]
        self.failed = False

        def handler(line):
            count[0] += 1
            if count[0] == n:
                self.failed = True
                raise exc
        self.gcode.on("LOAD_CELL_PROBE", handler)


class TestPassDisagreement(unittest.TestCase):
    def test_pass_disagreement_end_spot(self):
        mod = load("twist_touch")
        res = mod.pass_disagreement(end_spot_meas(), 7, 2)
        self.assertEqual(len(res), 7)
        self.assertLess(abs(res[6] - 0.05), 1e-9)

    def test_pass_disagreement_three_spots(self):
        mod = load("twist_touch")
        meas = end_spot_meas(n=3, bad_spot=0, bad_pass=1)
        res = mod.pass_disagreement(meas, 3, 2)
        self.assertLess(abs(res[0] - 0.05), 1e-9)

    def test_pass_disagreement_needs_three_spots(self):
        mod = load("twist_touch")
        with self.assertRaises(ValueError):
            mod.pass_disagreement(end_spot_meas(n=2), 2, 2)

    def test_fit_twist_kept(self):
        mod = load("twist_touch")
        means, offsets, drift, res = mod.fit_twist(end_spot_meas(value=0.0),
                                                   7, 2)
        self.assertEqual(len(means), 7)
        self.assertTrue(callable(mod.load_cell_probe))


class TestProbeResult(unittest.TestCase):
    def test_probe_result_rejects_end_error(self):
        r = Rig()
        msgs = []
        xs = [30.0 + 40.0 * i for i in range(7)]
        applied = []

        class TW:
            def apply(self, *a):
                applied.append(a)
        r.tt._probe_result(FakeGCmd({}, r.gcode), TW(), end_spot_meas(), 7,
                           xs, 30.0, 270.0, 0.0, OLD_TABLE, msgs.append)
        self.assertEqual(applied, [])
        self.assertFalse(r.tt.applied)
        self.assertEqual(len(msgs), 1)
        self.assertIn("X270", msgs[0])
        self.assertIn("0.050", msgs[0])


class TestCommand(unittest.TestCase):
    def test_success_applies(self):
        r = Rig()
        r.cmd(LIDAR="0")
        self.assertTrue(r.tt.applied)
        self.assertEqual(r.tt.get_status(0.0),
                         {"applied": True, "api_error": ""})

    def test_measure_fail_lifts_and_raises(self):
        r = Rig()
        r.fail_load_cell_on(3, command_error("load cell: bad tap"))
        with self.assertRaises(command_error) as cm:
            r.cmd(LIDAR="0")
        self.assertEqual(str(cm.exception),
                         "Axis twist: measuring failed (load cell: bad tap)")
        fail_at = [i for i, l in enumerate(r.gcode.lines)
                   if l.startswith("LOAD_CELL_PROBE")][2]
        self.assertEqual(r.gcode.lines[fail_at + 1], "G0 Z5 F900")
        self.assertEqual(r.atc.z_compensations, OLD_TABLE)
        self.assertIs(r.bed_mesh.set_calls[-1], r.old_mesh)
        self.assertFalse(r.tt.applied)

    def test_measure_fail_lift_error_ignored(self):
        r = Rig()
        r.fail_load_cell_on(3, command_error("bad tap"))

        def lift(line):
            if line == "G0 Z5 F900" and r.failed:
                raise command_error("lift failed")
        r.gcode.on("G0", lift)
        with self.assertRaises(command_error) as cm:
            r.cmd(LIDAR="0")
        self.assertIn("measuring failed (bad tap)", str(cm.exception))
        self.assertEqual(r.atc.z_compensations, OLD_TABLE)

    def test_measure_fail_on_fail_report(self):
        r = Rig()
        r.fail_load_cell_on(3, command_error("bad tap"))
        r.cmd(LIDAR="0", ON_FAIL="report")
        self.assertIs(r.tt.applied, False)
        self.assertEqual(r.atc.z_compensations, OLD_TABLE)
        self.assertTrue(any("measuring failed (bad tap)" in m
                            for m in r.gcode.responses))

    def test_on_fail_invalid(self):
        r = Rig()
        with self.assertRaises(command_error):
            r.cmd(LIDAR="0", ON_FAIL="ignore")
        self.assertEqual(r.gcode.lines, [])

    def test_internal_error_becomes_command_error(self):
        r = Rig()
        r.fail_load_cell_on(3, KeyError("boom"))
        with self.assertLogs(level="ERROR"):
            with self.assertRaises(command_error) as cm:
                r.cmd(LIDAR="0", ON_FAIL="report")
        self.assertIn("Axis twist: internal error", str(cm.exception))
        self.assertEqual(r.atc.z_compensations, OLD_TABLE)
        self.assertIs(r.bed_mesh.set_calls[-1], r.old_mesh)

    def test_internal_error_in_result(self):
        r = Rig()

        def bad(*a, **kw):
            raise KeyError("fit")
        r.mod.fit_twist = bad
        with self.assertLogs(level="ERROR"):
            with self.assertRaises(command_error) as cm:
                r.cmd(LIDAR="0")
        self.assertIn("Axis twist: internal error", str(cm.exception))
        self.assertEqual(r.atc.z_compensations, OLD_TABLE)

    def test_uses_probe_retry(self):
        r = Rig(retry=True)
        r.cmd(LIDAR="0")
        self.assertTrue([l for l in r.gcode.lines
                         if l.startswith("PROBE_RETRY SAMPLES=3")])
        self.assertFalse([l for l in r.gcode.lines
                          if l.startswith("PROBE ")])

    def test_plain_probe_without_retry(self):
        r = Rig()
        r.cmd(LIDAR="0")
        self.assertTrue([l for l in r.gcode.lines
                         if l.startswith("PROBE SAMPLES=3")])


class TestApi(unittest.TestCase):
    def test_api_problem_blocks_command(self):
        r = Rig(nov=True)
        probs = r.mod.api_problems(r.printer)
        self.assertEqual(len(probs), 1)
        self.assertIn("_create_compensation", probs[0])
        with self.assertRaises(command_error):
            r.cmd(LIDAR="0")
        self.assertEqual(r.gcode.lines, [])

    def test_api_ok_nov2026(self):
        r = Rig(nov=True)
        r.atc._create_compensation = lambda probe, error: None
        self.assertEqual(r.mod.api_problems(r.printer), [])

    def test_api_ok_aug2026(self):
        r = Rig()
        self.assertEqual(r.mod.api_problems(r.printer), [])

    def test_connect_with_problem_skips_patch(self):
        r = Rig()
        r.printer.add_object("axis_twist_compensation", LegacyATCChanged())
        orig = r.lc._probe
        with self.assertLogs(level="ERROR"):
            r.tt._connect()
        self.assertIs(r.lc._probe, orig)
        r.printer.send_event("klippy:ready")
        lines = [m for m in r.gcode.responses
                 if m.startswith("twist_touch: Kalico API changed: ")]
        self.assertEqual(len(lines), 1)
        self.assertIn("get_z_compensation_value", lines[0])
        self.assertIn("get_z_compensation_value",
                      r.tt.get_status(0.0)["api_error"])
        with self.assertRaises(command_error):
            r.cmd(LIDAR="0")
        self.assertEqual(r.gcode.lines, [])

    def test_connect_patches_when_ok(self):
        r = Rig()
        orig = r.lc._probe
        r.tt._connect()
        self.assertIsNot(r.lc._probe, orig)
        r.printer.send_event("klippy:ready")
        self.assertFalse([m for m in r.gcode.responses
                          if "API changed" in m])


if __name__ == "__main__":
    unittest.main()
