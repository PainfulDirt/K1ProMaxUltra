"""The purge pad of the first-layer check: the nozzle cools down and heats up
low over a spot beside the part, not where the scan ended (2026-12-23: 76 s of
heating over the plate, the ooze string was dragged across the part). Run from
the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_fl_pad.py'
"""
import logging
import unittest

from tests.lidar_fixture import Recorder, command_error, gcmd, make_lidar
from tests.test_lidar_robust import _fl_result, _fl_state


def setUpModule():
    logging.disable(logging.CRITICAL)


def tearDownModule():
    logging.disable(logging.NOTSET)


def _square(x0, y0, x1, y1):
    return [{"name": "part", "polygon": [[x0, y0], [x1, y0], [x1, y1],
                                         [x0, y1], [x0, y0]]}]


class PadTests(unittest.TestCase):
    STOP = (150.0, 150.0)       # FakeGCodeMove: where the print stopped

    def setUp(self):
        self.lidar, self.printer = make_lidar()
        self.gcode = self.printer.lookup_object("gcode")
        self.printer.lookup_object("print_stats").state = "printing"
        self.heater = self.printer.lookup_object("toolhead").extruder.heater
        self.heater.temp, self.heater.target = 220.0, 220.0
        self.lidar.fl = dict(_fl_state(), objects=_square(100, 100, 200, 200))
        self.lidar._svc = Recorder(result={"ok": True,
                                           "result": _fl_result()})

        def scans(g, phase):
            self.gcode.scripts.append("SCAN")
            self.lidar.fl["z_" + phase] = 3.0
        self.lidar._fl_scans = Recorder(fn=scans)

    def after(self, **params):
        """The G-code lines of one FIRST_LAYER_SCAN PHASE=after."""
        self.res = self.lidar._fl_after(gcmd(
            self.printer, "FIRST_LAYER_SCAN", PHASE="after", **params))
        return [l for s in self.gcode.scripts for l in s.split("\n")]

    def in_order(self, L, want):
        at = -1
        for w in want:
            nxt = [i for i, l in enumerate(L) if i > at and l.startswith(w)]
            self.assertTrue(nxt, "%r missing after line %d of %s" % (w, at, L))
            at = nxt[0]

    def test_cools_on_the_pad_before_the_scan(self):
        L = self.after()
        # in front of the part (Y100 - 8), the far end of the purge line; off
        # it only when the plastic has stopped running
        self.in_order(L, [
            "G1 E-3.00", "M104 S160", "G0 Z3.000", "G0 X160.000 Y92.000",
            "G0 Z0.300", "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=195",
            "G0 X170.000 Y92.000", "G0 Z3.000", "SCAN"])

    def test_heats_on_the_pad_after_the_scan(self):
        L = self.after()
        tail = L[L.index("SCAN"):]
        self.in_order(tail, [
            "G0 X140.000 Y92.000", "G0 Z0.300", "M109 S220", "G0 Z0.500",
            "G1 E8.00", "G1 X160.000 Y92.000 E20.000", "G1 E-0.50",
            "G0 X170.000 Y92.000", "G0 Z3.000", "G0 X150.000 Y150.000",
            "RESTORE_GCODE_STATE NAME=_fl_after MOVE=1", "G1 E0.50"])
        # hot only over the pad
        self.assertFalse([l for l in L[:L.index("SCAN")]
                          if l.startswith("M109")], L)
        self.assertEqual(len([l for l in L if l.startswith("M109")]), 1)

    def test_ends_like_the_start_purge(self):
        # one way only: a fast move on past the end snaps the string. Never
        # back over the line (2026-12-23, seen by the user: the nozzle
        # ploughed through the hot plastic it had just laid)
        L = self.after()
        i = L.index("G1 X160.000 Y92.000 E20.000 F144")
        self.assertTrue(L[i + 1].startswith("G1 E-0.50"), L[i:])
        self.assertEqual(L[i + 2], "G0 X170.000 Y92.000 F%.0f"
                         % (self.lidar.speed * 60.0))
        j = next(k for k in range(i, len(L)) if L[k].startswith("G0 Z"))
        self.assertFalse([l for l in L[i + 3:j] if " X" in l], L[i:j + 1])

    def test_no_room_heats_as_before(self):
        self.lidar._check_reach = Recorder(raises=command_error("no reach"))
        L = self.after()
        self.in_order(L, ["G1 E-1.00", "M104 S190", "SCAN", "M109 S220",
                          "G0 X150.000 Y150.000",
                          "RESTORE_GCODE_STATE NAME=_fl_after MOVE=1",
                          "G1 E1.00"])
        self.assertFalse([l for l in L if l.startswith("TEMPERATURE_WAIT")])
        self.assertTrue(any("prime skipped" in r
                            for r in self.gcode.responses))

    def test_no_prime_heats_as_before(self):
        L = self.after(TIP=0, PRIME=0)
        self.in_order(L, ["G1 E-1.00", "M104 S190", "SCAN", "M109 S220"])
        self.assertFalse([l for l in L if l.startswith("TEMPERATURE_WAIT")])

    def test_end_of_the_print_no_pad(self):
        # FINAL=1: a one-layer print is over, nothing is printed after it
        L = self.after(FINAL=1)
        self.in_order(L, ["G1 E-1.00", "M104 S190", "SCAN",
                          "RESTORE_GCODE_STATE NAME=_fl_after"])
        self.assertFalse([l for l in L if l.startswith(
            ("TEMPERATURE_WAIT", "M109"))])

    def test_failed_scan_still_heats_on_the_pad(self):
        self.lidar._fl_scans = Recorder(raises=command_error("driver gone"))
        L = self.after()
        self.assertIsNone(self.res)
        self.in_order(L, ["TEMPERATURE_WAIT", "G0 X140.000 Y92.000",
                          "G0 Z0.300", "M109 S220", "G1 X160.000 Y92.000 E",
                          "RESTORE_GCODE_STATE NAME=_fl_after MOVE=1"])

    def test_wait_never_below_the_standby(self):
        # COOL=10: the nozzle never gets to target - 25
        L = self.after(COOL=10)
        self.in_order(L, ["M104 S210",
                          "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=215"])

    def test_cold_heater_never_waits(self):
        self.heater.target = 0.0
        L = self.after()
        self.assertFalse([l for l in L if l.startswith(
            ("TEMPERATURE_WAIT", "M109", "M104"))], L)

    def test_given_retract_and_cool_win(self):
        L = self.after(RETRACT=2, COOL=40)
        self.in_order(L, ["G1 E-2.00", "M104 S180", "SCAN", "M109 S220",
                          "G1 E7.00"])


class PreheatTests(unittest.TestCase):
    """The nozzle heats up over the last bare strip (2026-12-31: 25 s of
    waiting for it after a 175 s scan)."""

    def setUp(self):
        self.lidar, self.printer = make_lidar()
        self.gcode = self.printer.lookup_object("gcode")
        self.heater = self.printer.lookup_object("toolhead").extruder.heater
        self.heater.temp, self.heater.target = 150.0, 150.0
        self.lidar.fl = dict(_fl_state(), strips=[50.0, 76.0, 102.0],
                             preheat=180.0)
        self.lidar._svc = Recorder(result={"ok": True})
        self.lidar._scan_dwell = Recorder(
            fn=lambda name, *a, **k: self.gcode.scripts.append(name))

    def scans(self, phase):
        self.lidar._fl_scans(None, phase)
        return [s for s in self.gcode.scripts
                if s.startswith(("fl_", "M10"))]

    def test_heats_over_the_last_strip(self):
        self.assertEqual(self.scans("before"),
                         ["fl_b00", "fl_b01", "M104 S180", "fl_b02"])
        # what the check records is the nozzle of the scan before
        self.assertEqual(self.lidar.fl["temps_before"][0], 150.0)

    def test_never_over_the_printed_layer(self):
        self.assertEqual(self.scans("after"), ["fl_a00", "fl_a01", "fl_a02"])

    def test_only_up_and_only_a_heated_nozzle(self):
        for target, preheat in ((0.0, 180.0), (200.0, 180.0), (150.0, 0.0),
                                (150.0, None)):
            self.gcode.scripts.clear()
            self.heater.target = target
            self.lidar.fl["preheat"] = preheat
            self.assertEqual(self.scans("before"),
                             ["fl_b00", "fl_b01", "fl_b02"])


if __name__ == "__main__":
    unittest.main()
