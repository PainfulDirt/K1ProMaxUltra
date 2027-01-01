"""chopper_tune: the search, what decides, and a whole run against the real
service over a socket.

    python3 -I -m unittest discover -s tests -t . -p test_plugins_chopper_tune.py
"""
import importlib.util
import json
import math
import os
import random
import sys
import tempfile
import threading
import time
import types
import unittest

from tests.klippy_stub import ROOT, command_error
from tests.test_plugins_fakes import load

HAVE_NUMPY = importlib.util.find_spec("numpy") is not None
RATE = 400.0

# head speed: vibration, motors A and B, measured on the K1 2026-12-17
DECEMBER = {
    "A": {22: 650, 26: 601, 30: 826, 34: 754, 38: 1431, 42: 1118, 46: 1283,
          50: 2050, 54: 920, 58: 1043, 62: 923, 66: 1145, 70: 1334, 74: 1151,
          78: 995, 82: 929, 86: 1030, 90: 1151, 94: 1174, 98: 1069},
    "B": {22: 508, 26: 533, 30: 575, 34: 583, 38: 1261, 42: 846, 46: 1571,
          50: 1083, 54: 779, 58: 671, 62: 743, 66: 851, 70: 1484, 74: 989,
          78: 857, 82: 866, 86: 938, 90: 961, 94: 972, 98: 995}}


def modules():
    sr = load("shaper_remote")
    sys.modules["shaper_remote"] = sr
    return load("chopper_tune")


class TestSearch(unittest.TestCase):
    def setUp(self):
        self.m = modules()

    def test_allowed(self):
        S = self.m.Setting
        for ok in (S(2, 1, 0, 0), S(2, 3, 5, 0), S(3, 4, 0, 15), S(1, 2, 7, 10)):
            self.assertTrue(self.m.allowed(ok), ok)
        for bad in (S(0, 3, 0, 0),              # TBL 0
                    S(1, 1, 0, 0),              # TOFF 1 needs TBL 2
                    S(2, 0, 0, 0),              # driver off
                    S(2, 5, 0, 0),              # can be heard
                    S(2, 3, 7, 11), S(2, 3, 8, 0), S(2, 3, 0, 16)):
            self.assertFalse(self.m.allowed(bad), bad)
        self.assertAlmostEqual(self.m.frequency(S(2, 3, 5, 0)), 39474, delta=1)

    def test_search_finds_the_valley_with_few_measurements(self):
        S = self.m.Setting
        goal = S(3, 2, 2, 9)

        def score(s):
            self.assertTrue(self.m.allowed(s), s)
            calls.append(s)
            return (abs(s.tbl - goal.tbl) + abs(s.toff - goal.toff)
                    + 0.2 * abs(s.hstrt + s.hend - goal.hstrt - goal.hend)
                    + 0.1 * abs(s.hstrt - goal.hstrt))
        calls = []
        seen = self.m.search(score, [S(2, 1, 0, 0), S(2, 3, 3, 7)])
        self.assertEqual(min(seen, key=seen.get), goal)
        self.assertEqual(len(calls), len(set(calls)))
        self.assertLess(len(calls), 130)

    def test_worst_speeds_on_the_december_data(self):
        for motor, must in (("A", 50), ("B", 46)):
            curve = sorted(DECEMBER[motor].items())
            got = self.m.worst_speeds(curve)
            self.assertEqual(len(got), 2)
            self.assertIn(must, got)
            self.assertLess(max(got), 80)

    def test_a_plain_rise_has_no_worst_speed(self):
        self.assertEqual(self.m.worst_speeds(
            [(v, 10.0 * v) for v in range(20, 101, 4)]), [])


class Reactor:
    def monotonic(self):
        return time.monotonic()

    def pause(self, until):
        time.sleep(max(0.0, min(until - time.monotonic(), 0.001)))


class Fields:
    def __init__(self, s):
        self.v = dict(s)

    def get_field(self, f):
        return self.v[f]

    def set_field(self, f, value):
        self.v[f] = value
        return dict(self.v)


class Tmc:
    def __init__(self, **s):
        self.fields = Fields(s)
        self.chip = dict(s)             # what the driver itself holds
        self.writes = []
        self.mcu_tmc = self

    def set_register(self, reg, val, print_time):
        assert reg == "CHOPCONF"
        self.chip = dict(val)
        self.writes.append(tuple(val[f] for f in
                                 ("tbl", "toff", "hstrt", "hend")))


class World:
    """Toolhead + accelerometer: how much a move shakes depends on the
    moving motor's setting and on the speed."""

    def __init__(self, shake):
        self.shake = shake
        self.t, self.pos, self.queue = 100.0, [150.0, 150.0, 20.0], []
        self.moves = []
        self.cb = None
        self.accel_chips = [("xy", types.SimpleNamespace(batch_bulk=self))]
        self.homed_axes = "xyz"

    def add_client(self, cb):
        self.cb = cb

    def get_status(self, now):
        return {"homed_axes": self.homed_axes, "max_accel": 12000.0,
                "minimum_cruise_ratio": 0.5}

    def get_last_move_time(self):
        return self.t

    def dwell(self, s):
        self.t += s

    def manual_move(self, to, v):
        dx, dy = to[0] - self.pos[0], to[1] - self.pos[1]
        d = math.hypot(dx, dy)
        self.pos[:2] = to
        if d < 1e-6:
            return
        ramp = v / 5000.0
        t0, self.t = self.t, self.t + d / v + ramp
        self.moves.append((dx, dy, v))
        self.queue.append((t0, self.t, "A" if dx * dy > 0 else "B", v))

    def wait_moves(self):
        data, last = [], self.t + 0.05
        n = int(math.ceil((self.queue[0][0] - 0.1) * RATE))
        for t0, t1, motor, v in self.queue:
            amp = self.shake(motor, v)
            while n / RATE <= t1:
                t = n / RATE
                a = amp if t >= t0 else 5.0
                p = random.uniform(0, 2 * math.pi)
                data.append((t, a * math.cos(p), a * math.sin(p), 9800.0))
                n += 1
        while n / RATE <= last:
            data.append((n / RATE, 0.0, 0.0, 9800.0))
            n += 1
        self.t, self.queue = last, []
        self.cb({"data": data, "overflows": 0})


class GCmd:
    error = command_error

    def __init__(self, **p):
        self.p, self.said = p, []

    def get(self, k, d=None):
        return self.p.get(k, d)

    def respond_info(self, m, log=True):
        self.said.append(m)


class PhaseCorrection:
    enabled = True

    def get_status(self, now):
        return {"enabled": self.enabled}


@unittest.skipUnless(HAVE_NUMPY, "needs numpy")
class TestRun(unittest.TestCase):
    OLD = {"tbl": 2, "toff": 1, "hstrt": 0, "hend": 0}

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
        self.m = modules()
        random.seed(1)
        self.world = World(self.shake)
        self.tmc = {"A": Tmc(**self.OLD), "B": Tmc(**self.OLD)}
        self.scripts, self.saved = [], {}
        self.pc = PhaseCorrection()
        self.state, self.down = "standby", False
        objs = {
            "gcode": types.SimpleNamespace(
                register_command=lambda *a, **k: None,
                run_script_from_command=self.script),
            "toolhead": self.world, "tmc2209 stepper_x": self.tmc["A"],
            "tmc2209 stepper_y": self.tmc["B"],
            "phase_correction": self.pc,
            "print_stats": types.SimpleNamespace(
                get_status=lambda now: {"state": self.state}),
            "configfile": types.SimpleNamespace(
                set=lambda s, o, v: self.saved.update({(s, o): v}))}
        printer = types.SimpleNamespace(
            command_error=command_error, get_reactor=lambda: Reactor(),
            is_shutdown=lambda: self.down,
            lookup_object=lambda n, d=None: objs.get(n, d),
            load_object=lambda c, n: self.world)
        self.ct = self.m.load_config(types.SimpleNamespace(
            get_printer=lambda: printer,
            get=lambda k, d=None: "127.0.0.1:%d" % (
                self.srv.server_address[1],),
            getfloat=lambda k, d=None, **kw: d,
            getfloatlist=lambda k, d=None, **kw: d))

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def script(self, s):
        if s.startswith("SET_STEPPER_ENABLE"):
            # before the accelerometer's stream, or it does not help
            self.assertIsNone(self.world.cb)
        self.scripts.extend(s.split("\n"))
        if s.startswith("PHASE_CORRECTION_"):
            self.pc.enabled = s.endswith("ENABLE")

    def shake(self, motor, v):
        """1000 with the old setting at 48 mm/s, 500 at the best one."""
        assert not self.pc.enabled
        s = self.tmc[motor].chip
        off = (abs(s["tbl"] - 2) + abs(s["toff"] - 3)
               + 0.2 * abs(s["hstrt"] + s["hend"] - 9))
        hum = 80.0 * off * math.exp(-((v - 48.0) / 6.0) ** 2)
        return 400.0 + 2.0 * v + hum * self.gain

    gain = 1.0

    def test_finds_reports_and_saves(self):
        g = GCmd(MOTOR="A")
        self.ct.cmd_CHOPPER_TUNE(g)
        r = self.ct.result["A"]
        self.assertTrue(r["better"], g.said)
        self.assertEqual((r["best"].tbl, r["best"].toff), (2, 3))
        self.assertAlmostEqual(r["best"].hstrt + r["best"].hend, 9, delta=2)
        self.assertIn("tuning at 48 mm/s", g.said[0])
        # print time, without waiting for the samples
        self.assertLess(self.world.t - 100.0, 15 * 60.0)
        self.assertIn("CHOPPER_TUNE_SAVE", g.said[-1])
        # motor A only turns along X+Y, and nothing leaves the middle
        self.assertTrue(all(dx * dy > 0 for dx, dy, v in self.world.moves
                            if v != 100.0))
        # the old setting is back, in the driver too
        self.assertEqual(self.tmc["A"].chip, self.OLD)
        self.assertEqual(self.tmc["A"].fields.v, self.OLD)
        self.assertEqual(self.tmc["B"].writes, [])
        # the extruder's driver is not asked over the busy link (test_shaper)
        self.assertIn("SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0",
                      self.scripts)
        self.assertEqual(self.scripts[-3:], [
            "G28 X Y", "SET_VELOCITY_LIMIT ACCEL=12000"
            " MINIMUM_CRUISE_RATIO=0.500", "PHASE_CORRECTION_ENABLE"])
        self.assertFalse(self.ct.busy)
        # its numbers on the Pi, the job's memory given back
        files = os.listdir(os.path.join(self.tmp.name, "chopper"))
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.tmp.name, "chopper", files[0])) as f:
            self.assertGreater(len(json.load(f)["tried"]), 30)
        self.assertIsNone(self.srv.svc.chopper)
        self.ct.cmd_CHOPPER_TUNE_SAVE(GCmd())
        self.assertEqual(set(self.saved), {
            ("tmc2209 stepper_x", "driver_" + f)
            for f in ("tbl", "toff", "hstrt", "hend")})
        self.assertEqual(self.saved["tmc2209 stepper_x", "driver_toff"], "3")

    def test_nothing_to_gain_is_not_saved(self):
        self.gain = 0.02                # 400 + 96 against at most +8
        g = GCmd(MOTOR="B", SPEEDS="48")
        self.ct.cmd_CHOPPER_TUNE(g)
        self.assertFalse(self.ct.result["B"]["better"])
        self.assertIn("keep the present setting", g.said[-1])
        with self.assertRaises(command_error):
            self.ct.cmd_CHOPPER_TUNE_SAVE(GCmd())
        self.assertEqual(self.saved, {})

    def test_a_failure_puts_everything_back(self):
        n = [0]

        def broken(motor, v):
            n[0] += 1
            if n[0] == 60:
                raise command_error("boom")
            return 500.0
        self.world.shake = broken
        with self.assertRaises(command_error) as cm:
            self.ct.cmd_CHOPPER_TUNE(GCmd(MOTOR="A", SPEEDS="48"))
        self.assertIn("boom", str(cm.exception))
        self.assertEqual(self.tmc["A"].chip, self.OLD)
        self.assertTrue(self.pc.enabled)
        self.assertIn("G28 X Y", self.scripts)
        self.assertFalse(self.ct.busy)

    def test_a_shutdown_is_told_as_it_is(self):
        def broken(motor, v):
            self.down = True
            raise command_error("boom")
        self.world.shake = broken
        with self.assertRaises(command_error) as cm:
            self.ct.cmd_CHOPPER_TUNE(GCmd(MOTOR="A", SPEEDS="48"))
        self.assertIn("FIRMWARE_RESTART", str(cm.exception))
        self.assertNotIn("old setting", str(cm.exception))
        self.assertNotIn("G28 X Y", self.scripts)   # nothing would run
        self.assertFalse(self.ct.busy)

    def test_missing_samples_fail(self):
        real = self.world.cb

        def add_client(cb):
            self.world.cb = lambda msg: cb(
                {"data": msg["data"][::8], "overflows": 0})
        self.world.add_client = add_client
        with self.assertRaises(command_error) as cm:
            self.ct.cmd_CHOPPER_TUNE(GCmd(MOTOR="A", SPEEDS="48"))
        self.assertIn("samples", str(cm.exception))
        self.assertIsNone(real)

    def test_refuses_before_anything_moves(self):
        for kw, state, homed in (({}, "printing", "xyz"),
                                 ({}, "paused", "xyz"),
                                 ({}, "standby", "xy"),
                                 ({"MOTOR": "C"}, "standby", "xyz"),
                                 ({"SPEEDS": "5"}, "standby", "xyz"),
                                 ({"SPEEDS": "a"}, "standby", "xyz"),
                                 ({"SPEEDS": "300"}, "standby", "xyz")):
            with self.subTest(kw=kw, state=state, homed=homed):
                self.state, self.world.homed_axes = state, homed
                with self.assertRaises(command_error):
                    self.ct.cmd_CHOPPER_TUNE(GCmd(**kw))
                self.assertEqual(self.scripts, [])
                self.assertEqual(self.world.moves, [])

    def test_pi_down(self):
        self.ct.service = "127.0.0.1:1"
        with self.assertRaises(command_error):
            self.ct.cmd_CHOPPER_TUNE(GCmd())
        self.assertEqual(self.scripts, [])
        self.assertEqual(self.tmc["A"].writes, [])


if __name__ == "__main__":
    unittest.main()
