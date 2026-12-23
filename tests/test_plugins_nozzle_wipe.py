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


class TestWipeFailure(unittest.TestCase):
    """M4 finding 5: a wipe failing after the heat step leaves the hotend at
    AFTER_TEMP, not at the wipe or cool temperature."""

    def test_failure_after_heat_sets_after_temp(self):
        r = Rig()

        def boom(line):
            raise command_error("extruder jammed")
        r.gcode.on("G1 E", boom)
        r.cmd("NOZZLE_WIPE", TEMP="240", AFTER_TEMP="150")
        self.assertTrue(any(m.startswith("Nozzle wipe skipped")
                            for m in r.gcode.responses))
        fail_at = max(i for i, l in enumerate(r.gcode.lines)
                      if l.startswith("G1 E"))
        after = [l for l in r.gcode.lines[fail_at + 1:]
                 if l.startswith(("M104", "M109", "TEMPERATURE_WAIT"))]
        self.assertEqual(after, ["M109 S150"])

    def test_failing_temp_on_error_path_is_reported(self):
        r = Rig()
        failed = []

        def boom(line):
            failed.append(line)
            raise command_error("extruder jammed")

        def heater(line):
            if failed:
                raise command_error("heater extruder not heating")
        r.gcode.on("G1 E", boom)
        r.gcode.on("M109 S150", heater)
        r.cmd("NOZZLE_WIPE", TEMP="240", AFTER_TEMP="150")
        self.assertTrue(any("extruder jammed" in m
                            for m in r.gcode.responses), r.gcode.responses)
        self.assertTrue(any("not heating" in m for m in r.gcode.responses),
                        r.gcode.responses)


class TestClean(unittest.TestCase):
    """printer.nozzle_wipe.clean: START_PRINT wipes during the glass soak and
    the True Zero touch skips its own wipe while the nozzle is still clean."""

    def clean(self, r):
        now = r.printer.get_reactor().monotonic()
        return r.nw.get_status(now)["clean"]

    def wiped(self):
        r = Rig()
        r.cmd("NOZZLE_WIPE", TEMP="220", AFTER_TEMP="150")
        r.heater.temp, r.heater.target_temp = 150.0, 150.0
        return r

    def test_not_clean_before_a_wipe(self):
        self.assertIs(self.clean(Rig()), False)

    def test_clean_after_a_wipe(self):
        self.assertIs(self.clean(self.wiped()), True)

    def test_failed_wipe_is_not_clean(self):
        r = self.wiped()

        def boom(line):
            raise command_error("extruder jammed")
        r.gcode.on("G1 E", boom)
        r.cmd("NOZZLE_WIPE", TEMP="220", AFTER_TEMP="150")
        self.assertIs(self.clean(r), False)

    def test_extruding_makes_it_dirty(self):
        r = self.wiped()
        r.toolhead.position[3] += 1.0
        self.assertIs(self.clean(r), False)

    def test_retracting_keeps_it_clean(self):
        r = self.wiped()
        r.toolhead.position[3] -= 1.0
        self.assertIs(self.clean(r), True)

    def test_hot_nozzle_is_not_clean(self):
        # it oozes above the temperature it was peeled at
        r = self.wiped()
        r.heater.target_temp = 220.0
        self.assertIs(self.clean(r), False)

    def test_old_wipe_is_not_clean(self):
        r = self.wiped()
        t = r.printer.get_reactor().monotonic()
        self.assertIs(r.nw.get_status(t + 1801.0)["clean"], False)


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

    def test_scrub_return_detours_in_front_of_zone(self):
        # M4 finding 4: a tap at the rear right of the strip: the straight
        # way back from the strip crosses zone1, the way in front does not
        r = Rig(temp=150.0, target=150.0)
        tap = [160.0, 292.0, 2.0, 0.0]
        r.toolhead.position = list(tap)
        self.fresh(r)
        ko = load("keep_out").load_config(FakeConfig(
            {"zone1": "130, 293, 170, 320"}, r.printer, name="keep_out"))
        r.printer.add_object("keep_out", ko)
        r.cmd("NOZZLE_SCRUB")
        self.assertFalse(any("can't go back" in m for m in r.gcode.responses),
                         r.gcode.responses)
        self.assertEqual(r.toolhead.position[:3], tap[:3])
        xy = [(c[0], c[1]) for c, _ in r.toolhead.moves if c[0] is not None]
        self.assertEqual(xy[-1], (tap[0], tap[1]))
        self.assertTrue(any(p[1] == 292.0 and p[0] < 130.0 for p in xy), xy)
        # every leg of the way back is clear
        for a, b in zip(xy, xy[1:]):
            ko.check_segment(a, b)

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


class FakeHomingState:
    def __init__(self, axes):
        self.axes = list(axes)

    def get_axes(self):
        return self.axes


class TestStripInvalidated(unittest.TestCase):
    """M4 finding 1: the strip height is toolhead Z of the last full wipe;
    any change of the Z frame (or of the bed under the strip) drops it, and
    NOZZLE_SCRUB then refuses instead of pressing blind."""

    def fresh(self, r):
        r.nw.strip = (40.0, 0.0, 0.0, r.printer.reactor.monotonic())

    def assert_refused(self, r):
        self.assertIsNone(r.nw.strip)
        r.gcode.lines[:] = []
        r.cmd("NOZZLE_SCRUB")
        self.assertTrue(any("no fresh strip height" in m
                            for m in r.gcode.responses), r.gcode.responses)
        self.assertFalse([l for l in r.gcode.lines if l.startswith("G1")])
        self.assertEqual(r.toolhead.moves, [])

    def test_z_homing_drops_strip(self):
        r = Rig(temp=150.0, target=150.0)
        r.printer.send_event("klippy:ready")
        self.fresh(r)
        r.printer.send_event("homing:home_rails_end", FakeHomingState([2]),
                             [])
        self.assert_refused(r)
        self.assertTrue(any("Z homed" in m for m in r.gcode.responses),
                        r.gcode.responses)

    def test_xy_homing_keeps_strip(self):
        r = Rig(temp=150.0, target=150.0)
        r.printer.send_event("klippy:ready")
        self.fresh(r)
        r.printer.send_event("homing:home_rails_end",
                             FakeHomingState([0, 1]), [])
        self.assertIsNotNone(r.nw.strip)

    def test_homing_state_unknown_drops_strip(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r)
        r.printer.send_event("homing:home_rails_end", object(), [])
        self.assertIsNone(r.nw.strip)

    def test_set_kinematic_position_drops_strip(self):
        r = Rig(temp=150.0, target=150.0)
        seen = []
        r.gcode.register_command("SET_KINEMATIC_POSITION",
                                 lambda g: seen.append(g), desc="orig")
        r.printer.send_event("klippy:ready")
        self.fresh(r)
        r.cmd("SET_KINEMATIC_POSITION", Z="5")
        self.assertEqual(len(seen), 1)
        self.assert_refused(r)

    def test_load_cell_home_drops_strip(self):
        r = Rig(temp=150.0, target=150.0)
        seen = []

        def lcp(gcmd):
            seen.append(gcmd.get("HOME", None))
            # a bad tap inside True Zero: the strip is still from the
            # frame the tap runs in, NOZZLE_SCRUB may use it
            self.assertIsNotNone(r.nw.strip)
        # registered at klippy:connect (twist_touch on nov2026)
        r.printer.register_event_handler(
            "klippy:connect",
            lambda: r.gcode.register_command("LOAD_CELL_PROBE", lcp))
        r.printer.send_event("klippy:connect")
        r.printer.send_event("klippy:ready")
        self.fresh(r)
        r.cmd("LOAD_CELL_PROBE", SAMPLES="1")
        self.assertIsNotNone(r.nw.strip)
        r.cmd("LOAD_CELL_PROBE", HOME="Z")
        self.assertEqual(seen, [None, "Z"])
        self.assert_refused(r)

    def test_load_cell_home_failing_drops_strip(self):
        r = Rig(temp=150.0, target=150.0)

        def lcp(gcmd):
            raise command_error("no trigger")
        r.gcode.register_command("LOAD_CELL_PROBE", lcp)
        r.printer.send_event("klippy:ready")
        self.fresh(r)
        with self.assertRaises(command_error):
            r.cmd("LOAD_CELL_PROBE", HOME="Z")
        self.assertIsNone(r.nw.strip)

    def test_invalidate_api(self):
        r = Rig(temp=150.0, target=150.0)
        self.fresh(r)
        r.nw.invalidate_strip("bed screws turned")
        self.assert_refused(r)
        self.assertTrue(any("bed screws turned" in m
                            for m in r.gcode.responses), r.gcode.responses)

    def test_restart_has_no_strip(self):
        # the strip lives in memory only: a klippy restart builds a new
        # object without one
        r = Rig(temp=150.0, target=150.0)
        r.printer.send_event("klippy:ready")
        self.assertIsNone(r.nw.strip)

    def test_full_wipe_measures_again(self):
        r = Rig()
        r.printer.send_event("klippy:ready")
        r.printer.send_event("homing:home_rails_end", FakeHomingState([2]),
                             [])
        r.lc.last_z_result = 0.02
        r.cmd("NOZZLE_WIPE")
        self.assertIsNotNone(r.nw.strip)
        self.assertEqual(r.nw.strip[1], 0.02)


if __name__ == "__main__":
    unittest.main()
