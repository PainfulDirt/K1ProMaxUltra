"""FL3 (W3): LIDAR_SOAK, the differential glass soak with the LiDAR and its
fallback to the probe soak. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_soak.py'
"""
import json
import logging
import re
import unittest

from tests.lidar_fixture import Recorder, command_error, make_lidar, \
    run_command

from lidar_checks import soak_back, soak_change, soak_settled


def setUpModule():
    logging.disable(logging.CRITICAL)


def tearDownModule():
    logging.disable(logging.NOTSET)


class TestSoakMath(unittest.TestCase):
    def test_soak_change_common_drift_cancels(self):
        prev = [3.0, 3.1, 2.9, 3.05]
        cur = [v + 0.05 for v in prev]
        self.assertAlmostEqual(soak_change(prev, cur), 0.0, places=9)

    def test_soak_change_worst_spot(self):
        self.assertAlmostEqual(
            soak_change([3.0, 3.0, 3.0], [3.0, 3.02, 2.97]), 0.03)

    def test_soak_change_missing(self):
        self.assertAlmostEqual(
            soak_change([3.0, None, 3.0], [3.0, 3.5, 3.01]), 0.01)
        self.assertIsNone(soak_change([None, 3.0], [3.0, 3.0]))
        self.assertIsNone(soak_change([3.0, None], [3.0, 3.0]))
        self.assertIsNone(soak_change([], [3.0]))
        self.assertIsNone(soak_change([3.0, 3.0], [3.0]))

    def test_soak_settled_two_in_row(self):
        self.assertTrue(soak_settled([0.03, 0.01, 0.011]))
        self.assertFalse(soak_settled([0.01, 0.03]))
        self.assertFalse(soak_settled([0.01]))
        self.assertFalse(soak_settled([0.01, None]))
        self.assertFalse(soak_settled([0.01, 0.012]))
        self.assertTrue(soak_settled([0.05, 0.001], needed=1))

    def test_soak_back(self):
        # back where it was two checks ago, only noise in between
        self.assertTrue(soak_back([0.014, 0.0135], 0.004))
        # it moved away and came back: not noise
        self.assertFalse(soak_back([0.05, 0.05], 0.0))
        # small steps the same way add up
        self.assertFalse(soak_back([0.011, 0.013], 0.024))
        # the reading from before the wipe, no check in between
        self.assertTrue(soak_back([], 0.011))
        self.assertFalse(soak_back([], None))
        self.assertFalse(soak_back([None], 0.001))
        # only the last `needed` changes count
        self.assertTrue(soak_back([0.08, 0.02, 0.01], 0.01))


# --- the command -------------------------------------------------------------
class FakeMacro:
    def __init__(self, **variables):
        self.variables = dict(variables)

    def get_status(self, eventtime):
        return dict(self.variables)


class FakePin:
    def __init__(self, value):
        self.value = value

    def get_status(self, eventtime):
        return {"value": self.value}


G0 = re.compile(r"G0 X(-?[\d.]+) Y(-?[\d.]+)")


class SoakRig:
    """The plugin with the soak's macros, switches and mesh area; frames
    come from ``bed(check, spot)`` (mm, None = no points), the spot found
    from the last G0 X Y the plugin sent, the check from the laser-on
    count."""

    HOME = (150.0, 150.0)
    MESH_MIN = (20.0, 20.0)
    MESH_MAX = (250.0, 280.0)

    def __init__(self, bed=None, switch=1, soak_vars=None, homing=None):
        self.lidar, self.printer = make_lidar()
        self.printer.add_object("output_pin Adaptive_Glass_Soak",
                                FakePin(switch))
        sv = {"enabled": True, "interval": 40, "threshold": 0.012,
              "settled_needed": 2, "max_checks": 18, "memory_min": 20}
        sv.update(soak_vars or {})
        self.printer.add_object("gcode_macro _GLASS_SOAK", FakeMacro(**sv))
        hp = {"home_x": self.HOME[0], "home_y": self.HOME[1]}
        if homing is not None:
            hp = homing
        self.printer.add_object("gcode_macro _HOMING_PARAMS",
                                FakeMacro(**hp))
        bm = self.printer.lookup_object("bed_mesh")
        bm.bmc.orig_config = {"mesh_min": self.MESH_MIN,
                              "mesh_max": self.MESH_MAX}
        self.bed = bed or (lambda check, spot: 3.0)
        self.lidar._call_raw = Recorder(fn=self._frame)
        self.frames = 0

    @property
    def gcode(self):
        return self.printer.lookup_object("gcode")

    @property
    def reactor(self):
        return self.lidar.reactor

    def check_no(self):
        return sum(1 for c in self.lidar._laser.calls if c[0][0] is True)

    def spots(self):
        """The laser spots the soak watches, from its plan."""
        return self.lidar._soak_last_spots

    def where(self):
        for s in reversed(self.gcode.scripts):
            for line in reversed(s.split("\n")):
                m = G0.search(line)
                if m:
                    z = self.lidar.scan_z
                    return (float(m.group(1)) + self.lidar._xo(z),
                            float(m.group(2)) + self.lidar._yo(z))
        return None

    def _frame(self, msg, timeout=10.0):
        assert msg == {"control": "get_point_cloud"}, msg
        self.frames += 1
        pos = self.where()
        spots = self.spots()
        k = min(range(len(spots)), key=lambda i: abs(spots[i][0] - pos[0])
                + abs(spots[i][1] - pos[1]))
        d = self.bed(self.check_no(), k)
        if isinstance(d, Exception):
            raise d
        pc = [] if d is None else [[0, 0, d * 1000.0 + o]
                                   for o in (-2, 0, 2)]
        raw = json.dumps({"result": {"point_cloud": pc}}).encode()
        return raw, self.reactor.monotonic()

    def run(self, **params):
        run_command(self.printer, "LIDAR_SOAK", **params)

    def said(self):
        return "\n".join(self.gcode.responses)

    def scripts(self):
        return "\n".join(self.gcode.scripts)


def converging(check, spot):
    """The back corners move 0.05 at check 2, then less than 0.012 (checks
    3 and 4: settled after 4)."""
    if spot == 0:
        return 3.0 + 0.01 * check            # drift: cancels
    lift = {1: 0.0, 2: 0.05, 3: 0.055, 4: 0.06}.get(check, 0.065)
    return 3.0 + 0.01 * check - (lift if spot >= 3 else 0.0)


class TestSoakCommand(unittest.TestCase):
    def test_registered(self):
        rig = SoakRig()
        self.assertIn("LIDAR_SOAK", rig.gcode.commands)

    def test_default_spots_home_and_inset_corners(self):
        rig = SoakRig(bed=converging)
        rig.run()
        self.assertEqual(rig.spots(), [(150.0, 150.0), (35.0, 30.0),
                                       (235.0, 30.0), (235.0, 270.0),
                                       (35.0, 270.0)])

    def test_default_home_spot_is_where_the_probe_reads(self):
        # review fix: _HOMING_PARAMS home_x/home_y is the nozzle's position;
        # the probe (and the spot START_PRINT passes) is at + its offset
        class Probe:
            def get_offsets(self):
                return (0.0, 20.3, 0.5)
        rig = SoakRig(bed=converging)
        rig.printer.add_object("probe", Probe())
        rig.run()
        self.assertEqual(rig.spots()[0], (150.0, 170.3))
        self.assertEqual(rig.spots()[1:], [(35.0, 30.0), (235.0, 30.0),
                                           (235.0, 270.0), (35.0, 270.0)])

    def test_soak_runs_until_settled(self):
        rig = SoakRig(bed=converging)
        reports = []
        rig.lidar._report = lambda sid, msg="", **v: reports.append(
            (sid, msg, v))
        trend = []
        rig.lidar._trend_log = lambda kind, rec: trend.append((kind, rec))
        t0 = rig.reactor.monotonic()
        rig.run()
        self.assertEqual(rig.check_no(), 4)
        self.assertGreaterEqual(rig.reactor.monotonic() - t0, 3 * 40.0)
        # W1 removed _START_STATE (Z is always re-homed hot): no write
        self.assertNotIn("_START_STATE", rig.scripts())
        self.assertEqual(reports[-1][0], "soak")
        self.assertEqual(reports[-1][2]["method"], "lidar")
        self.assertIs(reports[-1][2]["settled"], True)
        self.assertEqual(rig.lidar._laser.calls[-1][0], (False,))
        # laser on during each check and off after it
        self.assertEqual([c[0][0] for c in rig.lidar._laser.calls],
                         [True, False] * 4)
        self.assertIn("LiDAR soak: settled after 4 checks", rig.said())
        self.assertNotIn("_GLASS_SOAK", rig.scripts())
        # 5 frames per spot, per check
        self.assertEqual(rig.frames, 5 * 5 * 4)
        self.assertEqual([k for k, r in trend], ["soak"] * 4)
        self.assertEqual(trend[-1][1]["check"], 4)
        self.assertIn("module_c", trend[-1][1])
        self.assertLess(trend[-1][1]["change"], 0.012)
        # the G-code state is restored
        self.assertTrue(rig.gcode.scripts[-2].startswith(
            "RESTORE_GCODE_STATE NAME=_lidar_soak") or any(
            s.startswith("RESTORE_GCODE_STATE NAME=_lidar_soak")
            for s in rig.gcode.scripts))

    def test_waits_with_reactor_pause(self):
        rig = SoakRig(bed=converging)
        rig.run()
        waits = [p for p in rig.reactor.pauses]
        self.assertTrue(any(w >= 1000.0 + 40.0 for w in waits))

    def test_soak_max_checks(self):
        def never(check, spot):
            return 3.0 + (0.05 * (check % 2) if spot == 1 else 0.0)
        rig = SoakRig(bed=never)
        rig.run()
        self.assertEqual(rig.check_no(), 18)
        self.assertIn("LiDAR soak: not settled after 18 checks", rig.said())
        self.assertNotIn("_GLASS_SOAK", rig.scripts())
        self.assertEqual(rig.lidar._laser.calls[-1][0], (False,))

    def test_soak_settings_from_glass_soak(self):
        def never(check, spot):
            return 3.0 + (0.05 * (check % 2) if spot == 1 else 0.0)
        rig = SoakRig(bed=never, soak_vars={"max_checks": 3,
                                            "interval": 10})
        t0 = rig.reactor.monotonic()
        rig.run()
        self.assertEqual(rig.check_no(), 3)
        self.assertIn("not settled after 3 checks", rig.said())
        self.assertLess(rig.reactor.monotonic() - t0, 3 * 40.0)

    def test_soak_failure_falls_back(self):
        def broken(check, spot):
            if check == 2 and spot == 2:
                return command_error("LiDAR: driver timeout")
            return 3.0
        rig = SoakRig(bed=broken)
        rig.run()
        self.assertEqual(rig.check_no(), 2)
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)
        self.assertEqual(rig.lidar._laser.calls[-1][0], (False,))
        # the G-code state was restored before the probe soak
        i = rig.gcode.scripts.index("_GLASS_SOAK FORCE=1 METHOD=probe")
        self.assertTrue(any(s.startswith("RESTORE_GCODE_STATE NAME=_lidar_"
                                         "soak")
                            for s in rig.gcode.scripts[:i]))

    def test_fallback_0_reports_failure_runs_nothing(self):
        # review fix: called from inside _GLASS_SOAK (FALLBACK=0) the probe
        # soak must not be started from here: _GLASS_SOAK calling itself is
        # refused by Klipper as recursive. The status says it failed and
        # _GLASS_SOAK_PROBE IF_LIDAR_FAILED=1 runs the probe soak
        rig = SoakRig(bed=lambda c, s: command_error("x"))
        self.assertIsNone(rig.lidar.get_status(0.0)["soak_failed"])
        rig.run(FALLBACK="0")
        self.assertNotIn("_GLASS_SOAK", rig.scripts())
        self.assertIs(rig.lidar.get_status(0.0)["soak_failed"], True)
        self.assertIn("the probe soak runs instead", rig.said())

    def test_success_clears_soak_failed(self):
        rig = SoakRig(bed=lambda c, s: command_error("x"))
        rig.run(FALLBACK="0")
        rig.bed = converging
        rig.run(FALLBACK="0")
        self.assertIs(rig.lidar.get_status(0.0)["soak_failed"], False)

    def test_switch_off_is_not_a_failure(self):
        rig = SoakRig(switch=0)
        rig.run(FALLBACK="0")
        self.assertIs(rig.lidar.get_status(0.0)["soak_failed"], False)

    def test_laser_on_failure_switches_off(self):
        rig = SoakRig(bed=converging)

        def laser(on):
            if on:
                raise command_error("LiDAR: open_flow failed")
        rig.lidar._laser = Recorder(fn=laser)
        rig.run()
        self.assertEqual(rig.lidar._laser.calls[-1][0], (False,))
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)

    def test_unexpected_error_falls_back_never_raises(self):
        rig = SoakRig(bed=lambda c, s: RuntimeError("bug"))
        rig.run()
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)
        self.assertEqual(rig.lidar._laser.calls[-1][0], (False,))

    def test_home_spot_without_points_falls_back(self):
        rig = SoakRig(bed=lambda c, s: None if s == 0 else 3.0)
        rig.run()
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)

    def test_fallback_failing_never_raises(self):
        rig = SoakRig(bed=lambda c, s: command_error("x"))

        def script(s):
            rig.gcode.scripts.append(s)
            if s.startswith("_GLASS_SOAK"):
                raise command_error("probe failed")
        rig.gcode.run_script_from_command = script
        rig.run()
        self.assertIn("probe soak", rig.said())

    def test_soak_switch_off_noop(self):
        rig = SoakRig(switch=0)
        rig.run(BED_TEMP=60)
        self.assertEqual(rig.gcode.scripts, [])
        self.assertEqual(rig.lidar._laser.calls, [])
        self.assertIn("switched off", rig.said())

    def test_soak_switch_missing_is_off(self):
        rig = SoakRig()
        del rig.printer.objects["output_pin Adaptive_Glass_Soak"]
        rig.run()
        self.assertEqual(rig.gcode.scripts, [])

    def test_soak_disabled_variable_noop(self):
        rig = SoakRig(soak_vars={"enabled": False})
        rig.run(FORCE=1)
        self.assertEqual(rig.gcode.scripts, [])

    def test_force_runs_with_switch_off(self):
        rig = SoakRig(bed=converging, switch=0)
        rig.run(FORCE=1)
        self.assertEqual(rig.check_no(), 4)

    def test_soak_bed_temp(self):
        rig = SoakRig(bed=converging)
        rig.run(BED_TEMP=60)
        self.assertEqual(rig.gcode.scripts[0], "M190 S60")

    def test_soak_preflight_blocked_falls_back(self):
        rig = SoakRig(bed=converging)
        rig.lidar.preflight = {"ok": False, "reason": "module: x",
                               "time": rig.reactor.monotonic()}
        rig.run()
        self.assertEqual(rig.gcode.scripts,
                         ["_GLASS_SOAK FORCE=1 METHOD=probe"])
        self.assertEqual(rig.lidar._laser.calls, [])
        self.assertIn("pre-flight", rig.said())

    def test_spots_param(self):
        rig = SoakRig(bed=converging)
        rig.run(SPOTS="150,150;40,40;200,40;200,250;40,250")
        self.assertEqual(rig.spots(), [(150.0, 150.0), (40.0, 40.0),
                                       (200.0, 40.0), (200.0, 250.0),
                                       (40.0, 250.0)])
        self.assertEqual(rig.check_no(), 4)

    def test_bad_spots_falls_back(self):
        rig = SoakRig()
        rig.run(SPOTS="150,150;junk")
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)
        self.assertEqual(rig.lidar._laser.calls, [])

    def test_refused_corner_skipped(self):
        rig = SoakRig(bed=converging)
        ko = rig.printer.lookup_object("keep_out")

        def check(p0, p1):
            ko.calls.append((tuple(p0[:2]), tuple(p1[:2])))
            # the nozzle at the front-right corner's laser spot
            xo, yo = rig.lidar._xo(3.0), rig.lidar._yo(3.0)
            if abs(p1[0] - (235.0 - xo)) < 0.01 and \
                    abs(p1[1] - (30.0 - yo)) < 0.01:
                raise command_error("keep_out: zone 'clip'")
        ko.check_segment = check
        rig.run()
        self.assertNotIn((235.0, 30.0), rig.spots())
        self.assertEqual(len(rig.spots()), 4)
        self.assertNotIn("_GLASS_SOAK", rig.scripts())

    def test_refused_home_spot_falls_back(self):
        # home spot out of the nozzle's travel for the laser (X-36)
        rig = SoakRig(homing={"home_x": 300.0, "home_y": 150.0})
        rig.run()
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)
        self.assertEqual(rig.lidar._laser.calls, [])

    def test_no_home_params_falls_back(self):
        rig = SoakRig(homing={})
        rig.run()
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)

    def test_no_reachable_corner_falls_back(self):
        rig = SoakRig(bed=converging)
        rig.printer.lookup_object("keep_out").fail = None
        rig.run(SPOTS="150,150;290,40")
        self.assertIn("_GLASS_SOAK FORCE=1 METHOD=probe", rig.gcode.scripts)

    def test_every_move_checked(self):
        rig = SoakRig(bed=converging)
        rig.run()
        ko = rig.printer.lookup_object("keep_out")
        xo, yo = rig.lidar._xo(3.0), rig.lidar._yo(3.0)
        ends = set((round(b[0] + xo, 3), round(b[1] + yo, 3))
                   for a, b in ko.calls)
        for s in rig.spots():
            self.assertIn((round(s[0], 3), round(s[1], 3)), ends)

    def test_no_moves_while_shut_down(self):
        rig = SoakRig(bed=converging)

        def pause(waketime):
            rig.reactor.now = max(rig.reactor.now, waketime)
            if waketime - rig.reactor.now >= 0 and waketime > 1030.0:
                rig.printer.invoke_shutdown("MCU shutdown")
            return rig.reactor.now
        rig.reactor.pause = pause
        rig.run()
        self.assertNotIn("_GLASS_SOAK", rig.scripts())
        self.assertEqual(rig.check_no(), 1)

    def test_noise_does_not_repeat_the_checks(self):
        # 2026-12-28: the glass stood still, single changes of 12-16 um kept
        # the soak going for 10 checks. The home spot and one corner, um
        seen = [21, 17, 15, 15, 14, 19, 18, 21, 18, 15]
        back = [63, 49, 60, 59, 66, 53, 41, 41, 48, 49]

        def bed(check, spot):
            return 3.0 + {1: seen, 2: back}.get(spot, [0] * 10)[
                check - 1] / 1000.0
        rig = SoakRig(bed=bed)
        rig.run()
        self.assertEqual(rig.check_no(), 3)
        self.assertIn("settled after 3 checks", rig.said())


class StartReport:
    def __init__(self, since):
        self.since = since

    def get_status(self, eventtime):
        return {"bed_stable_since": self.since}


class TestSoakBaseline(unittest.TestCase):
    """LIDAR_SOAK BASELINE=1: one reading before the nozzle wipe, so the
    ~140 s of the wipe count as soak time."""
    WIPE = 144.0

    def rig(self, bed=None, since=0.0):
        rig = SoakRig(bed=bed)
        rig.printer.add_object("start_report", StartReport(since))
        return rig

    def wipe(self, rig, seconds=WIPE):
        rig.reactor.pause(rig.reactor.monotonic() + seconds)

    def test_still_glass_needs_one_check_after_the_wipe(self):
        rig = self.rig()
        rig.run(BASELINE="1")
        self.assertEqual(rig.check_no(), 1)
        self.assertEqual(rig.lidar._laser.calls[-1][0], (False,))
        self.assertIsNone(rig.lidar.get_status(0.0)["soak_failed"])
        self.wipe(rig)
        t0 = rig.reactor.monotonic()
        rig.run()
        self.assertEqual(rig.check_no(), 2)
        self.assertLess(rig.reactor.monotonic() - t0, 40.0)
        self.assertIn("settled after 1 check", rig.said())
        self.assertIn("before the nozzle wipe", rig.said())

    def test_moved_during_the_wipe_soaks_on(self):
        def bed(check, spot):
            return 3.0 + (0.03 if spot == 3 and check > 1 else 0.0)
        rig = self.rig(bed=bed)
        rig.run(BASELINE="1")
        self.wipe(rig)
        rig.run()
        # the usual three checks after it
        self.assertEqual(rig.check_no(), 1 + 3)

    def test_used_once(self):
        rig = self.rig()
        rig.run(BASELINE="1")
        self.wipe(rig)
        rig.run()
        rig.run()
        self.assertEqual(rig.check_no(), 2 + 3)

    def test_only_on_a_bed_that_has_been_hot(self):
        # just heated up: it moves for sure, the reading would be wasted
        for since in (None, 990.0):
            rig = self.rig(since=since)
            rig.run(BASELINE="1")
            self.assertEqual(rig.check_no(), 0)
            self.assertEqual(rig.gcode.scripts, [])

    def test_no_start_report_no_baseline(self):
        rig = SoakRig()
        rig.run(BASELINE="1")
        self.assertEqual(rig.check_no(), 0)

    def test_no_wipe_in_between_counts_nothing(self):
        # the wipe was skipped after a few seconds: too short to say anything
        rig = self.rig()
        rig.run(BASELINE="1")
        self.wipe(rig, 11.0)
        rig.run()
        self.assertEqual(rig.check_no(), 1 + 3)

    def test_bed_not_stable_since(self):
        rig = self.rig()
        rig.run(BASELINE="1")
        self.wipe(rig)
        rig.printer.lookup_object("start_report").since = \
            rig.reactor.monotonic() - 60.0
        rig.run()
        self.assertEqual(rig.check_no(), 1 + 3)

    def test_other_spots(self):
        rig = self.rig()
        rig.run(BASELINE="1", SPOTS="150,150;40,40;200,40")
        self.wipe(rig)
        rig.run(SPOTS="150,150;60,40;200,40")
        self.assertEqual(rig.check_no(), 1 + 3)

    def test_failure_is_silent(self):
        for exc in (command_error("LiDAR: driver timeout"),
                    RuntimeError("bug")):
            rig = self.rig(bed=lambda c, s: exc)
            rig.run(BASELINE="1")
            self.assertIsNone(rig.lidar.get_status(0.0)["soak_failed"])
            self.assertNotIn("_GLASS_SOAK", rig.scripts())
            self.assertEqual(rig.lidar._laser.calls[-1][0], (False,))
            rig.bed = lambda c, s: 3.0
            n = rig.check_no()
            rig.run()
            self.assertEqual(rig.check_no(), n + 3)

    def test_switch_off(self):
        rig = self.rig()
        rig.printer.lookup_object(
            "output_pin Adaptive_Glass_Soak").value = 0
        rig.run(BASELINE="1")
        self.assertEqual(rig.check_no(), 0)


if __name__ == "__main__":
    unittest.main()
