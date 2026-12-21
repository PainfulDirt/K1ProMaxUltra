"""Tests of the stub klippy (tests/klippy_stub.py) and of loading the plugins
through it. Run from the repo root:

    python3 -I -m unittest discover -s tests -t .
"""
import os
import sys
import unittest

from tests import klippy_stub
from tests.klippy_stub import (FakeConfig, FakeGCode, FakePrinter,
                               FakeReactor, FakeSaveVariables, FakeToolhead,
                               load_plugin)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# tuning.cfg [probe_retry]
PROBE_RETRY_OPTS = {"retries": "2", "lift": "3.0", "stow_gcode": "PROBE_UP"}


class _Cmd:
    """The smallest gcmd FakeSaveVariables needs (W2 has the full FakeGCmd)."""
    def __init__(self, **params):
        self.params = params

    def get(self, name, default=None):
        return self.params.get(name, default)


class TestLoadPlugins(unittest.TestCase):
    def test_load_probe_retry(self):
        mod = load_plugin("custom/probe_retry.py")
        printer = FakePrinter()
        obj = mod.load_config(FakeConfig(PROBE_RETRY_OPTS, printer,
                                         name="probe_retry"))
        self.assertIn("PROBE_RETRY", printer.lookup_object("gcode").commands)
        self.assertEqual(obj.retries, 2)
        self.assertEqual(obj.lift, 3.0)
        self.assertEqual(obj.stow, "PROBE_UP")

    def test_module_is_in_fake_extras_package(self):
        mod = load_plugin(os.path.join(ROOT, "custom", "probe_retry.py"))
        self.assertEqual(mod.__name__, "extras.probe_retry")
        self.assertEqual(mod.__package__, "extras")
        self.assertIs(sys.modules["extras.probe_retry"], mod)
        self.assertIs(sys.modules["extras"].probe_retry, mod)

    def test_load_is_fresh_each_time(self):
        a = load_plugin("custom/probe_retry.py")
        b = load_plugin("custom/probe_retry.py")
        self.assertIsNot(a, b)

    def test_load_keep_out(self):
        mod = load_plugin("custom/keep_out.py")
        printer = FakePrinter()
        cfg = FakeConfig({"zone1": "130, 293, 170, 330",
                          "zone2": "-10, 292, 19, 330"}, printer,
                         name="keep_out")
        obj = mod.load_config(cfg)
        self.assertEqual(obj.zones, [(130.0, 293.0, 170.0, 330.0),
                                     (-10.0, 292.0, 19.0, 330.0)])
        self.assertIn("KEEP_OUT_STATUS", printer.lookup_object("gcode").commands)
        self.assertIn("klippy:connect", printer.event_handlers)
        self.assertIn("zone1", cfg.accessed)
        self.assertIn("zone9", cfg.accessed)

    def test_load_filament_store(self):
        mod = load_plugin("custom/filament_store.py")
        printer = FakePrinter()
        mod.load_config(FakeConfig({}, printer, name="filament_store"))
        cmds = printer.lookup_object("gcode").commands
        for c in ("FILAMENT_APPLY", "FILAMENT_STATUS", "FILAMENT_ALIAS"):
            self.assertIn(c, cmds)

    def test_missing_file_raises(self):
        with self.assertRaises((IOError, OSError, ImportError)):
            load_plugin("custom/does_not_exist.py")


class TestFakeConfig(unittest.TestCase):
    def setUp(self):
        self.printer = FakePrinter()
        self.cfg = FakeConfig({"a": "1", "f": "2.5", "b": "yes", "s": "text",
                               "l": "1, 2,3", "fl": "1.5, -2",
                               "mode": "stop", "Upper": "x"},
                              self.printer, name="sect")

    def test_get_and_defaults(self):
        c = self.cfg
        self.assertEqual(c.get("s"), "text")
        self.assertEqual(c.get("missing", "d"), "d")
        self.assertIsNone(c.get("missing", None))
        self.assertEqual(c.getint("a"), 1)
        self.assertEqual(c.getfloat("f"), 2.5)
        self.assertIs(c.getboolean("b"), True)
        self.assertEqual(c.getint("missing", 7), 7)
        self.assertEqual(c.get("upper"), "x")

    def test_missing_required_raises_error(self):
        for fn in (self.cfg.get, self.cfg.getint, self.cfg.getfloat,
                   self.cfg.getboolean, self.cfg.getlist,
                   self.cfg.getfloatlist):
            with self.assertRaises(klippy_stub.error):
                fn("nope")
        self.assertIs(self.cfg.error, klippy_stub.error)
        self.assertIs(self.printer.config_error, klippy_stub.error)

    def test_limits(self):
        with self.assertRaises(klippy_stub.error):
            self.cfg.getint("a", minval=2)
        with self.assertRaises(klippy_stub.error):
            self.cfg.getint("a", maxval=0)
        with self.assertRaises(klippy_stub.error):
            self.cfg.getfloat("f", above=2.5)
        with self.assertRaises(klippy_stub.error):
            self.cfg.getfloat("f", below=2.5)
        self.assertEqual(self.cfg.getfloat("f", minval=2.5, maxval=2.5), 2.5)

    def test_bad_value_raises_error(self):
        with self.assertRaises(klippy_stub.error):
            self.cfg.getint("s")
        with self.assertRaises(klippy_stub.error):
            self.cfg.getboolean("s")

    def test_lists(self):
        self.assertEqual(self.cfg.getlist("l"), ["1", "2", "3"])
        self.assertEqual(self.cfg.getintlist("l"), [1, 2, 3])
        self.assertEqual(self.cfg.getfloatlist("fl"), [1.5, -2.0])
        self.assertIsNone(self.cfg.getfloatlist("missing", None, count=4))
        with self.assertRaises(klippy_stub.error):
            self.cfg.getfloatlist("fl", count=4)
        self.assertEqual(self.cfg.getlists("l", parser=int), [1, 2, 3])

    def test_choice(self):
        c = self.cfg
        self.assertEqual(c.getchoice("mode", {"dwell": 1, "stop": 2}), 2)
        self.assertEqual(c.getchoice("mode", ["dwell", "stop"]), "stop")
        self.assertEqual(c.getchoice("missing", {"x": 9}, "x"), 9)
        with self.assertRaises(klippy_stub.error):
            c.getchoice("s", {"dwell": 1})

    def test_accessed_records_every_read(self):
        c = self.cfg
        c.get("s")
        c.getint("a")
        c.getfloat("f")
        c.getboolean("b")
        c.getlist("l")
        c.getfloatlist("fl")
        c.getchoice("mode", ["dwell", "stop"])
        c.getint("missing", 3)
        self.assertEqual(c.accessed, {"s", "a", "f", "b", "l", "fl", "mode",
                                      "missing"})
        self.assertEqual(c.get_unread_options(), {"upper"})

    def test_sections(self):
        cfg = FakeConfig({"x": "1"}, self.printer, name="main",
                         sections={"other": {"y": "2"}})
        self.assertEqual(cfg.get_name(), "main")
        self.assertIs(cfg.get_printer(), self.printer)
        self.assertTrue(cfg.has_section("other"))
        self.assertFalse(cfg.has_section("none"))
        other = cfg.getsection("other")
        self.assertEqual(other.get_name(), "other")
        self.assertEqual(other.getint("y"), 2)
        self.assertEqual(cfg.get_prefix_options("x"), ["x"])

    def test_default_printer(self):
        cfg = FakeConfig({})
        self.assertIsInstance(cfg.get_printer(), FakePrinter)


class TestFakePrinter(unittest.TestCase):
    def test_objects(self):
        p = FakePrinter()
        self.assertIsInstance(p.lookup_object("gcode"), FakeGCode)
        self.assertIsNone(p.lookup_object("nothing", None))
        with self.assertRaises(klippy_stub.error):
            p.lookup_object("nothing")
        obj = object()
        p.add_object("thing", obj)
        self.assertIs(p.lookup_object("thing"), obj)
        g2 = FakeGCode()
        p.add_object("gcode", g2)           # replacing is allowed
        self.assertIs(p.lookup_object("gcode"), g2)

    def test_reactor_and_errors(self):
        r = FakeReactor()
        p = FakePrinter(reactor=r)
        self.assertIs(p.get_reactor(), r)
        self.assertTrue(issubclass(p.command_error, Exception))
        self.assertIs(p.command_error, klippy_stub.command_error)

    def test_events(self):
        p = FakePrinter()
        seen = []
        p.register_event_handler("klippy:connect", lambda: seen.append(1))
        p.register_event_handler("klippy:connect", lambda: seen.append(2))
        p.send_event("klippy:connect")
        self.assertEqual(seen, [1, 2])

    def test_load_object(self):
        p = FakePrinter()
        cfg = FakeConfig({}, p)
        a = p.load_object(cfg, "motion_report")
        self.assertIs(p.load_object(cfg, "motion_report"), a)
        self.assertIs(p.lookup_object("motion_report"), a)


class TestFakeGCode(unittest.TestCase):
    def test_register_and_record(self):
        g = FakeGCode()
        fn = lambda gcmd: None
        g.register_command("FOO", fn, desc="foo")
        self.assertIs(g.commands["FOO"], fn)
        self.assertEqual(g.descs["FOO"], "foo")
        with self.assertRaises(klippy_stub.error):
            g.register_command("FOO", fn)
        g.register_command("FOO", None)
        self.assertNotIn("FOO", g.commands)
        g.run_script_from_command("G28\nG1 X1")
        g.run_script("M117 hi")
        self.assertEqual(g.scripts, ["G28\nG1 X1", "M117 hi"])
        g.respond_info("line 1")
        g.respond_raw("raw")
        self.assertEqual(g.responses, ["line 1", "raw"])
        self.assertIs(g.error, klippy_stub.command_error)

    def test_mux(self):
        g = FakeGCode()
        fn = lambda gcmd: None
        g.register_mux_command("SET_X", "NAME", "a", fn)
        self.assertIs(g.mux_commands["SET_X"]["a"], fn)


class TestFakeReactor(unittest.TestCase):
    def test_time(self):
        r = FakeReactor()
        t0 = r.monotonic()
        self.assertEqual(r.pause(t0 + 2.0), t0 + 2.0)
        self.assertEqual(r.monotonic(), t0 + 2.0)
        r.pause(t0)                       # never goes back
        self.assertEqual(r.monotonic(), t0 + 2.0)
        r.advance(1.5)
        self.assertEqual(r.monotonic(), t0 + 3.5)
        self.assertEqual(r.pauses, [t0 + 2.0, t0])

    def test_timers(self):
        r = FakeReactor()
        calls = []

        def cb(eventtime):
            calls.append(eventtime)
            return r.NEVER if len(calls) >= 2 else eventtime + 1.0

        t = r.register_timer(cb, r.NOW)
        self.assertIn(t, r.timers)
        r.run_timers()
        self.assertEqual(len(calls), 1)
        r.run_timers()                   # not due yet
        self.assertEqual(len(calls), 1)
        r.advance(1.0)
        r.run_timers()
        self.assertEqual(len(calls), 2)
        self.assertEqual(t.waketime, r.NEVER)
        r.update_timer(t, r.monotonic())
        r.unregister_timer(t)
        self.assertNotIn(t, r.timers)


class TestFakeToolhead(unittest.TestCase):
    def test_moves(self):
        th = FakeToolhead([1.0, 2.0, 3.0, 0.0])
        self.assertEqual(th.get_position(), [1.0, 2.0, 3.0, 0.0])
        th.manual_move([10.0, None, 5.0], 50.0)
        self.assertEqual(th.get_position(), [10.0, 2.0, 5.0, 0.0])
        self.assertEqual(th.moves, [([10.0, None, 5.0], 50.0)])
        th.wait_moves()
        self.assertEqual(th.wait_count, 1)
        pos = th.get_position()
        pos[0] = 99.0                    # a copy
        self.assertEqual(th.get_position()[0], 10.0)


class TestFakeSaveVariables(unittest.TestCase):
    def test_save(self):
        sv = FakeSaveVariables({"a": 1})
        self.assertEqual(sv.allVariables, {"a": 1})
        sv.cmd_SAVE_VARIABLE(_Cmd(VARIABLE="b", VALUE="{'x': 1.5}"))
        sv.cmd_SAVE_VARIABLE(_Cmd(VARIABLE="c", VALUE="'s'"))
        self.assertEqual(sv.allVariables, {"a": 1, "b": {"x": 1.5}, "c": "s"})
        self.assertEqual(sv.get_status(0.0), {"variables": sv.allVariables})
        with self.assertRaises(klippy_stub.command_error):
            sv.cmd_SAVE_VARIABLE(_Cmd(VARIABLE="d", VALUE="not a literal"))


if __name__ == "__main__":
    unittest.main()
