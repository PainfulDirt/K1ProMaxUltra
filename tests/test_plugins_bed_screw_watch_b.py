"""bed_screw_watch feature B: SCREWS_TILT_TOUCH (screw heights by nozzle touch).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_bed_screw_watch_b.py
"""
import unittest

from tests.klippy_stub import FakeConfig, command_error
from tests.test_plugins_bed_screw_watch_a import Env as EnvA
from tests.test_plugins_fakes import (FakeExtruder, FakeFan, FakeHeater,
                                      FakeKeepOut, FakeLoadCellObj,
                                      FakePrintStats, FakeProbe,
                                      ToolheadWithStatus, _params, load)

SCREWS = [(19.0, 23.0), (278.0, 23.0), (248.0, 272.0), (48.0, 272.0)]
PLANE_H = [-0.035, 0.028, 0.028, -0.021]
REF = (153.0, 173.3)
PIN = (153.0, 153.0)
PARK = (153.0, 10.0)


def bilinear(heights, screws=SCREWS):
    """c0 + c1 x + c2 y + c3 x y through the four screw heights."""
    m = [[1.0, x, y, x * y, h] for (x, y), h in zip(screws, heights)]
    n = 4
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [a - f * b for a, b in zip(m[r], m[c])]
    k = [m[i][n] / m[i][i] for i in range(n)]
    return lambda x, y: k[0] + k[1] * x + k[2] * y + k[3] * x * y


class Macro:
    def __init__(self, variables):
        self.variables = dict(variables)


class Env(EnvA):
    """EnvA plus what SCREWS_TILT_TOUCH needs. The load cell answers with
    the bilinear surface through ``heights`` at the nozzle; ``extra`` maps
    (screw index, visit number at that screw) to a value added to a tap."""

    def __init__(self, heights=None, options=None, bed_target=0.0, **kw):
        EnvA.__init__(self, options=options, **kw)
        self.reactor = self.printer.reactor
        self.bed.heater.target_temp = float(bed_target)
        self.bed.heater.temp = 21.0
        self.toolhead = ToolheadWithStatus([10.0, 10.0, 20.0, 0.0])
        self.printer.add_object("toolhead", self.toolhead)
        self.ps = FakePrintStats("standby")
        self.printer.add_object("print_stats", self.ps)
        self.lc_obj = FakeLoadCellObj()
        self.lc = self.lc_obj.lc
        self.printer.add_object("load_cell_probe", self.lc_obj)
        self.probe = FakeProbe(z_offset=1.2)
        self.printer.add_object("probe", self.probe)
        self.printer.add_object("probe_retry", object())
        self.keep_out = FakeKeepOut()
        self.printer.add_object("keep_out", self.keep_out)
        self.tt = load("twist_touch")
        self.printer.add_object("twist_touch", self.tt.load_config(
            FakeConfig({}, self.printer, name="twist_touch")))
        self.printer.add_object("gcode_macro _LOAD_CELL_TOUCH_Z", Macro(
            {"touch_temp": 150, "min_difference": -0.03,
             "max_difference": 0.15}))
        self.extruder = FakeExtruder(FakeHeater(25.0, 0.0))
        self.printer.add_object("extruder", self.extruder)
        self.fan = FakeFan(0.0)
        self.printer.add_object("fan", self.fan)
        self.heights = list(heights if heights is not None else PLANE_H)
        self.extra = {}
        self.fail_at = None         # (x, y) where a tap raises
        self.clean_diff = 0.0
        self.wipes = 0
        self.visits = {}
        self.taps = []              # (x, y, samples line)
        self.on_tap = None
        g = self.gcode
        g.on("LOAD_CELL_PROBE", self._lcp)
        g.on("PROBE_RETRY", self._probe)
        g.on("_TOUCH_NOZZLE_WIPE", self._wipe)
        g.on("M109", self._m109)
        g.on("M104", self._m104)
        g.on("M106", self._m106)
        g.on("G28", self._g28)

    def surface(self, x, y):
        return bilinear(self.heights)(x, y)

    def _lcp(self, line):
        x, y = self.gcode.xyz[0], self.gcode.xyz[1]
        self.reactor.advance(10.0)
        self.taps.append((x, y, line))
        if self.on_tap is not None:
            self.on_tap(x, y, line)
        if self.fail_at is not None and (x, y) == self.fail_at:
            raise command_error("No trigger on probe after full movement")
        z = self.surface(x, y)
        if (x, y) in SCREWS and "median" in line:
            i = SCREWS.index((x, y))
            k = self.visits.get(i, 0)
            self.visits[i] = k + 1
            z += self.extra.get((i, k), 0.0)
        self.lc.last_z_result = z

    def _probe(self, line):
        x, y = self.gcode.xyz[0], self.gcode.xyz[1]
        self.probe.last_z_result = (self.surface(x, y + 20.3)
                                    + self.probe.z_offset + self.clean_diff)

    def _wipe(self, line):
        self.wipes += 1

    def _m109(self, line):
        self.extruder.heater.set_temp(float(_params(line)["S"]))
        self.extruder.heater.temp = self.extruder.heater.target_temp

    def _m104(self, line):
        self.extruder.heater.set_temp(float(_params(line)["S"]))

    def _m106(self, line):
        self.fan.speed = float(_params(line).get("S", "255")) / 255.0

    def _g28(self, line):
        self.toolhead.homed_axes = "xyz"

    def touch(self, **params):
        params.setdefault("CLEAN", 0)
        return self.run("SCREWS_TILT_TOUCH", **params)

    def median_taps(self):
        return [(x, y) for x, y, l in self.taps if "median" in l]


class RefusalTest(unittest.TestCase):
    def test_refused_while_printing(self):
        for state in ("printing", "paused"):
            env = Env()
            env.ps.state = state
            with self.assertRaises(command_error):
                env.touch(BED=60, CLEAN=1)
            self.assertEqual(env.gcode.lines, [])

    def test_no_load_cell_or_twist_touch(self):
        for name in ("load_cell_probe", "twist_touch"):
            env = Env()
            env.printer.objects.pop(name)
            with self.assertRaises(command_error) as cm:
                env.touch()
            self.assertIn("SCREWS_TILT_TOUCH", str(cm.exception))
            self.assertEqual(env.gcode.lines, [])

    def test_screw_in_zone_refused_before_heating(self):
        def blocked(a, b):
            if (248.0, 272.0) in (tuple(a[:2]), tuple(b[:2])):
                return "rear right corner"
            return None
        env = Env()
        env.keep_out.blocked = blocked
        with self.assertRaises(command_error) as cm:
            env.touch(BED=60, CLEAN=1)
        self.assertIn("rear right", str(cm.exception))
        self.assertEqual(env.gcode.lines_starting("M109"), [])
        self.assertEqual(env.gcode.lines_starting("M140"), [])
        self.assertEqual(env.gcode.lines_starting("G0"), [])

    def test_every_leg_checked(self):
        env = Env()
        env.touch()
        legs = set(env.keep_out.calls)
        for leg in [(REF, SCREWS[0]), (SCREWS[0], SCREWS[1]),
                    (SCREWS[1], SCREWS[2]), (SCREWS[2], SCREWS[3]),
                    (SCREWS[3], REF), (REF, PIN), (PIN, REF), (REF, PARK),
                    (SCREWS[0], PARK), (SCREWS[3], PARK), ((10.0, 10.0), REF)]:
            self.assertIn(leg, legs)

    def test_screw_outside_travel(self):
        env = Env(options={"screw3": "310, 272"})
        with self.assertRaises(command_error) as cm:
            env.touch()
        self.assertIn("rear right", str(cm.exception))
        self.assertEqual(env.gcode.lines, [])

    def test_bad_ref_and_direction(self):
        for params in ({"REF": "middle"}, {"DIRECTION": "up"}):
            env = Env()
            with self.assertRaises(command_error):
                env.touch(**params)
            self.assertEqual(env.gcode.lines, [])

    def test_bed_below_40_refused(self):
        # M4 finding 8: an M190 below the chamber temperature may never end
        env = Env()
        with self.assertRaises(command_error) as cm:
            env.touch(BED=30)
        self.assertIn("40", str(cm.exception))
        self.assertEqual(env.gcode.lines_starting("M190"), [])
        self.assertEqual(env.gcode.lines_starting("M140"), [])
        self.assertEqual(env.taps, [])

    def test_homes_when_needed(self):
        env = Env()
        env.toolhead.homed_axes = ""
        env.touch()
        self.assertEqual(env.gcode.lines_starting("G28"), ["G28"])


class HappyPathTest(unittest.TestCase):
    def test_happy_path(self):
        env = Env()
        old_mesh = env.bed_mesh.z_mesh
        out = env.touch(PASSES=2)
        # the first tap is at the reference
        self.assertEqual(env.taps[0][:2], REF)
        disc = [t for t in env.taps if "SAMPLES=1" in t[2]]
        self.assertTrue(all(t[:2] == REF for t in disc))
        self.assertEqual(env.median_taps(),
                         [SCREWS[i] for i in (0, 1, 2, 3, 3, 2, 1, 0)])
        h = env.tilt["touch"]["h"]
        for a, b in zip(h, PLANE_H):
            self.assertAlmostEqual(a, b, delta=1e-6)
        self.assertEqual(env.tilt["touch"]["bed"], 21)
        text = "\n".join(out)
        self.assertIn("CCW 00:04", text)
        self.assertIn("span 0.063 mm, of which twist", text)
        self.assertIn("measured at 21 C; the tilt at print temperature can"
                      " differ", text)
        # mesh off for the taps, then back; the bed target untouched
        self.assertIn(None, env.bed_mesh.set_calls)
        self.assertIs(env.bed_mesh.z_mesh, old_mesh)
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        moves = env.gcode.lines_starting("G0")
        self.assertEqual(moves[-2:], ["G0 Z50 F900", "G0 X153.00 Y10.00 F9000"])
        self.assertEqual(env.gcode.lines_starting("SAVE_GCODE_STATE")[:1],
                         env.gcode.lines[:1])
        self.assertTrue(env.gcode.lines_starting("RESTORE_GCODE_STATE"))
        # CLEAN=0: no heating, no wipe, but the check ran
        self.assertEqual(env.gcode.lines_starting("M109"), [])
        self.assertEqual(env.wipes, 0)
        self.assertEqual(len(env.gcode.lines_starting("PROBE_RETRY")), 1)

    def test_tap_sequence(self):
        env = Env(bed_target=60.0)
        env.touch(PASSES=1)
        lines = env.gcode.lines
        i = lines.index("G0 X19.00 Y23.00 F9000")
        self.assertEqual(lines[i - 1], "G0 Z5 F900")
        self.assertEqual(lines[i + 1:i + 6], [
            "G0 Z3.00 F900", "M140 S0", "G4 P300",
            "LOAD_CELL_PROBE SAMPLES=3 SAMPLES_RESULT=median", "M140 S60"])
        self.assertEqual(lines[i + 6], "G0 Z5 F900")
        self.assertEqual(env.bed.heater.target_temp, 60.0)

    def test_clean_wipes_and_restores_extruder(self):
        env = Env()
        env.touch(CLEAN=1)
        self.assertEqual(env.gcode.lines_starting("M109"), ["M109 S150"])
        self.assertEqual(env.wipes, 1)
        self.assertEqual(env.extruder.heater.target_temp, 0.0)
        i = env.gcode.lines.index("_TOUCH_NOZZLE_WIPE")
        self.assertLess(i, env.gcode.lines.index("PROBE_RETRY SAMPLES=3"
                                                 " SAMPLES_RESULT=median"))

    def test_clean_restores_extruder_after_failed_wipe(self):
        # M4 finding 5: a wipe that failed hot leaves another target than
        # touch_temp; the run still turns the heater back to what it found
        env = Env()

        def wipe(line):
            env.wipes += 1
            env.extruder.heater.set_temp(240.0)
        env.gcode.handlers = [(k, f) for k, f in env.gcode.handlers
                              if k != "_TOUCH_NOZZLE_WIPE"]
        env.gcode.on("_TOUCH_NOZZLE_WIPE", wipe)
        env.touch(CLEAN=1)
        self.assertEqual(env.extruder.heater.target_temp, 0.0)

    def test_tripped_heater_not_turned_back_on(self):
        # a heater someone turned off (hotend_guard) stays off
        env = Env()
        env.extruder.heater.set_temp(200.0)

        def wipe(line):
            env.wipes += 1
            env.extruder.heater.set_temp(0.0)
        env.gcode.handlers = [(k, f) for k, f in env.gcode.handlers
                              if k != "_TOUCH_NOZZLE_WIPE"]
        env.gcode.on("_TOUCH_NOZZLE_WIPE", wipe)
        env.touch(CLEAN=1)
        self.assertEqual(env.extruder.heater.target_temp, 0.0)

    def test_clean_hot_nozzle_cools_with_floor(self):
        env = Env()
        env.extruder.heater.temp = 230.0
        env.touch(CLEAN=1)
        self.assertEqual(env.gcode.lines_starting("TEMPERATURE_WAIT"),
                         ["TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=155"])

    def test_measure_api(self):
        env = Env()
        gcmd = env.gcode.commands  # registered
        self.assertIn("SCREWS_TILT_TOUCH", gcmd)
        from tests.test_plugins_fakes import FakeGCmd
        h, info = env.obj.measure(FakeGCmd({}, env.gcode), passes=2,
                                  samples=3, clean=0)
        for a, b in zip(h, PLANE_H):
            self.assertAlmostEqual(a, b, delta=1e-6)
        self.assertEqual(info["passes"], 2)
        self.assertIn("spread", info)


class OutlierTest(unittest.TestCase):
    def test_outlier_recovered(self):
        env = Env()
        env.extra[(2, 0)] = 0.05     # rear right, first visit
        out = env.touch(PASSES=2)
        # one extra pass: three visits at every screw
        self.assertEqual(len(env.median_taps()), 12)
        h = env.tilt["touch"]["h"]
        for a, b in zip(h, PLANE_H):
            self.assertAlmostEqual(a, b, delta=0.005)
        self.assertTrue(any("extra pass" in r for r in out), out)

    def test_outlier_error(self):
        env = Env()
        env.extra[(2, 1)] = 0.05
        env.extra[(2, 2)] = 0.10
        with self.assertRaises(command_error) as cm:
            env.touch(PASSES=2)
        self.assertIn("rear right: touches disagree by", str(cm.exception))
        self.assertIn("dirty nozzle or plate not seated", str(cm.exception))
        self.assertIsNone(env.tilt)
        self.assertEqual(env.gcode.lines_starting("G0 Z50"), [])


class FailureTest(unittest.TestCase):
    def test_tap_failure_restores(self):
        env = Env(bed_target=0.0)
        old_mesh = env.bed_mesh.z_mesh
        env.fail_at = SCREWS[2]

        def wipe(line):
            env.wipes += 1
            env.fan.speed = 1.0     # a wipe that left the fan on
        env.gcode.handlers = [(k, f) for k, f in env.gcode.handlers
                              if k != "_TOUCH_NOZZLE_WIPE"]
        env.gcode.on("_TOUCH_NOZZLE_WIPE", wipe)
        with self.assertRaises(command_error) as cm:
            env.touch(BED=60, SOAK=0, CLEAN=1)
        msg = str(cm.exception)
        self.assertIn("tap failed at rear right", msg)
        self.assertIn("No trigger", msg)
        self.assertIs(env.bed_mesh.z_mesh, old_mesh)
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        self.assertEqual(env.extruder.heater.target_temp, 0.0)
        self.assertEqual(env.fan.speed, 0.0)
        lines = env.gcode.lines
        k = max(i for i, l in enumerate(lines) if l.startswith("LOAD_CELL"))
        self.assertIn("G0 Z5 F900", lines[k + 1:])
        self.assertEqual(lines[-1], "RESTORE_GCODE_STATE NAME=_bed_screws")
        self.assertEqual(env.gcode.lines_starting("G0 Z50"), [])
        self.assertIsNone(env.tilt)

    def test_internal_error_becomes_command_error(self):
        env = Env()

        def boom(x, y, line):
            if "median" in line:
                raise ZeroDivisionError("boom")
        env.on_tap = boom
        old_mesh = env.bed_mesh.z_mesh
        with self.assertRaises(command_error) as cm:
            env.touch()
        self.assertIn("internal error", str(cm.exception))
        self.assertIs(env.bed_mesh.z_mesh, old_mesh)
        self.assertEqual(env.gcode.lines[-1],
                         "RESTORE_GCODE_STATE NAME=_bed_screws")

    def test_clean_check_fails_twice(self):
        env = Env()
        env.clean_diff = -0.08
        with self.assertRaises(command_error) as cm:
            env.touch(CLEAN=1)
        self.assertIn("nozzle not clean (diff -0.080)", str(cm.exception))
        self.assertEqual(env.wipes, 2)
        self.assertEqual(env.median_taps(), [])

    def test_clean_zero_check_only(self):
        env = Env()
        env.clean_diff = 0.2
        with self.assertRaises(command_error) as cm:
            env.touch(CLEAN=0)
        self.assertIn("nozzle not clean (diff +0.200)", str(cm.exception))
        self.assertEqual(env.wipes, 0)

    def test_bed_not_restored_if_changed(self):
        env = Env(bed_target=0.0)

        def someone(x, y, line):
            if (x, y) == SCREWS[1]:
                env.bed.heater.set_temp(80.0)
        env.on_tap = someone
        env.touch(BED=60, SOAK=0, PASSES=2)
        self.assertEqual(env.bed.heater.target_temp, 80.0)

    def test_bed_restored_after_run(self):
        env = Env(bed_target=0.0)
        out = env.touch(BED=60, SOAK=0)
        self.assertEqual(env.gcode.lines_starting("M190"), ["M190 S60"])
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        self.assertNotIn("measured at", "\n".join(out))
        self.assertEqual(env.tilt["touch"]["bed"], 60)


class SoakTest(unittest.TestCase):
    def test_bed_soak_waits(self):
        env = Env()
        t = {}

        def m190(line):
            t["m190"] = env.reactor.now
            env.sr.bed_stable_since = env.reactor.now + 40.0
        env.gcode.on("M190", m190)
        env.touch(BED=60, SOAK=300)
        first = env.taps[0]
        self.assertTrue(env.reactor.pauses)
        # the taps begin only once the bed has been stable for SOAK
        waited = max(env.reactor.pauses) - t["m190"]
        self.assertGreaterEqual(waited, 340.0)
        self.assertLess(waited, 350.0)
        self.assertTrue(all(b - a <= 5.0 + 1e-9 for a, b in zip(
            [t["m190"]] + env.reactor.pauses, env.reactor.pauses)))
        self.assertEqual(first[:2], REF)

    def test_soak_gives_up(self):
        env = Env()
        with self.assertRaises(command_error) as cm:
            env.touch(BED=60, SOAK=300)
        self.assertIn("bed not stable", str(cm.exception))
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        self.assertEqual(env.taps, [])

    def test_soak_without_start_report(self):
        env = Env()
        env.printer.objects.pop("start_report")
        start = env.reactor.now
        env.touch(BED=60, SOAK=120)
        self.assertGreaterEqual(min(env.reactor.pauses), start)
        self.assertGreaterEqual(env.reactor.pauses[-1] - start, 120.0)


if __name__ == "__main__":
    unittest.main()
