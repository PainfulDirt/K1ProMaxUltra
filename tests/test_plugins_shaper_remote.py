"""shaper_remote: the samples reach the Pi service over a real socket, the fit
comes back and is applied; a failure changes nothing.

    python3 -I -m unittest discover -s tests -t . -p test_plugins_shaper_remote.py
"""
import importlib.util
import math
import os
import sys
import tempfile
import threading
import time
import types
import unittest

from tests.klippy_stub import ROOT, command_error
from tests.test_plugins_fakes import load

HAVE_NUMPY = importlib.util.find_spec("numpy") is not None


class Reactor:
    def monotonic(self):
        return time.monotonic()

    def pause(self, until):
        time.sleep(max(0.0, min(until - time.monotonic(), 0.05)))


class GCmd:
    error = command_error

    def __init__(self, **p):
        self.p = p
        self.said = []

    def get(self, k, d=None):
        return self.p.get(k, d)

    def get_int(self, k, d=None):
        return int(self.p.get(k, d))

    def get_float(self, k, d=None, **kw):
        v = self.p.get(k, d)
        return None if v is None else float(v)

    def respond_info(self, m, log=True):
        self.said.append(m)


class Toolhead:
    t = 100.0

    def get_last_move_time(self):
        return self.t

    def manual_move(self, *a):
        self.moved = True

    def wait_moves(self):
        pass

    def dwell(self, s):
        pass

    def get_status(self, now):
        return {"square_corner_velocity": 5.0}


class Bulk:
    def add_client(self, cb):
        self.cb = cb


class Chip:
    def __init__(self):
        self.batch_bulk = Bulk()


def _parse_axis(gcmd, direction):
    # found through the module of the tester's class, as on the printer
    return types.SimpleNamespace(matches=lambda m: True)


class Tester:
    """ResonanceTester with a printer that rings at `ring` Hz."""
    max_smoothing = None
    move_speed = 50.0
    probe_points = [(150.0, 150.0, 10.0)]

    def __init__(self, toolhead, seconds=20.0, ring=50.0):
        self.th, self.seconds, self.ring = toolhead, seconds, ring
        self.chip = Chip()
        self.accel_chips = [("xy", self.chip)]
        self.generator = self.executor = self
        self.local = 0

    def cmd_SHAPER_CALIBRATE(self, gcmd):
        self.local += 1

    def _check_active_fans(self, gcmd):
        pass

    def _get_max_calibration_freq(self):
        return 200.0

    def get_accel_per_hz(self):
        return 75.0

    def prepare_test(self, gcmd):
        pass

    def gen_test(self):
        return []

    def run_test(self, seq, axis, gcmd):
        t0, n = self.th.t, int(self.seconds * 3200)
        if self.printer.before is None:
            self.printer.before = list(self.printer.scripts)
        for i in range(0, n, 320):
            data = []
            for k in range(i, min(i + 320, n)):
                t = k / 3200.0
                v = 1000.0 * math.sin(2 * math.pi * self.ring * t)
                data.append((t0 + t, v, 0.1 * v, 5.0))
            if not self.chip.batch_bulk.cb({"data": data, "overflows": 0}):
                break
        self.th.t = t0 + self.seconds


class Printer:
    command_error = command_error

    def __init__(self, tester, toolhead):
        self.reactor = Reactor()
        self.scripts = []
        self.saved = {}
        # G-code sent before the accelerometer's first sample
        self.before = None
        gcode = types.SimpleNamespace(
            register_command=lambda *a, **k: None,
            run_script_from_command=self.scripts.append)
        cf = types.SimpleNamespace(
            set=lambda s, o, v: self.saved.update({(s, o): v}))
        self.objs = {"gcode": gcode, "toolhead": toolhead, "configfile": cf,
                     "input_shaper": object()}
        self.tester = tester

    def get_reactor(self):
        return self.reactor

    def load_object(self, config, name):
        return self.tester

    def lookup_object(self, name, default=None):
        return self.objs.get(name, default)


class TestShaperRemote(unittest.TestCase):
    def setUp(self):
        for d in ("custom", "helper"):
            p = os.path.join(ROOT, d)
            if p not in sys.path:
                sys.path.insert(0, p)
        import lidar_service
        self.tmp = tempfile.TemporaryDirectory()
        self.srv = lidar_service.Server(("127.0.0.1", 0),
                                        lidar_service.Handler)
        self.srv.svc = lidar_service.Service(None, self.tmp.name)
        self.srv.allow = None
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addr = "127.0.0.1:%d" % (self.srv.server_address[1],)
        self.mod = load("shaper_remote")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def make(self, addr=None, **kw):
        self.th = Toolhead()
        self.tester = Tester(self.th, **kw)
        self.printer = self.tester.printer = Printer(self.tester, self.th)
        cfg = types.SimpleNamespace(
            get_printer=lambda: self.printer,
            get=lambda k, d=None: addr or self.addr)
        return self.mod.load_config(cfg)

    @unittest.skipUnless(HAVE_NUMPY, "needs numpy")
    def test_measures_and_applies(self):
        sr = self.make()
        g = GCmd(BELTS="1")
        sr.cmd_SHAPER_CALIBRATE(g)
        st = sr.get_status(0)
        self.assertTrue(st["applied"])
        # the accelerometer fills the toolhead board's serial link; answers of
        # the extruder's driver to Kalico's check every second got lost there
        # until Kalico shut down (2027-01-01). A motor that is off isn't asked
        self.assertEqual(len(self.printer.before), 1)
        self.assertTrue(self.printer.before[0].startswith(
            "SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0\n"))
        self.assertEqual(len(self.printer.scripts), 3)
        self.assertEqual(set(self.printer.saved), {
            ("input_shaper", "shaper_%s_%s" % (k, a))
            for k in ("type", "freq") for a in "xy"})
        self.assertGreater(st["result"]["belts"], 99.0)
        self.assertAlmostEqual(st["result"]["x"][1], 50.0, delta=15.0)

    @unittest.skipUnless(HAVE_NUMPY, "needs numpy")
    def test_belts_only(self):
        sr = self.make()
        sr.cmd_SHAPER_CALIBRATE(GCmd(AXIS="NONE", BELTS="1"))
        self.assertFalse(sr.applied)
        self.assertGreater(sr.result["belts"], 99.0)
        self.assertEqual(self.printer.saved, {})

    @unittest.skipUnless(HAVE_NUMPY, "needs numpy")
    def test_short_sweep_changes_nothing(self):
        sr = self.make(seconds=0.5)
        with self.assertRaises(command_error):
            sr.cmd_SHAPER_CALIBRATE(GCmd())
        self.assertFalse(sr.applied)
        self.assertEqual(self.printer.saved, {})

    def test_pi_down_before_any_move(self):
        sr = self.make(addr="127.0.0.1:1")
        with self.assertRaises(command_error):
            sr.cmd_SHAPER_CALIBRATE(GCmd())
        g = GCmd(ON_FAIL="report")
        sr.cmd_SHAPER_CALIBRATE(g)         # reported, not raised
        self.assertIn("Nothing changed", g.said[-1])
        self.assertFalse(sr.applied)
        self.assertFalse(hasattr(self.th, "moved"))

    @unittest.skipUnless(HAVE_NUMPY, "needs numpy")
    def test_a_bug_is_a_command_error(self):
        # any other exception would shut Klipper down
        sr = self.make()
        self.tester.prepare_test = lambda g: 1 // 0
        with self.assertRaises(command_error):
            sr.cmd_SHAPER_CALIBRATE(GCmd())
        self.assertFalse(sr.busy)

    def test_local_runs_kalicos_own(self):
        sr = self.make()
        sr.cmd_SHAPER_CALIBRATE(GCmd(LOCAL="1"))
        self.assertEqual(self.tester.local, 1)


if __name__ == "__main__":
    unittest.main()
