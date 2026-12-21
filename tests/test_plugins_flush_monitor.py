"""flush_monitor: guarded wrapper, Kalico API checks, gc callback (P5, P6).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_flush_monitor.py
"""
import gc
import unittest
from unittest import mock

from tests.klippy_stub import FakeConfig, FakePrinter
from tests.test_plugins_fakes import FakeGCmd, load

SENTINEL = object()


class FakeMotionQueuing:
    """Kalico's motion_queuing with the attributes flush_monitor reads."""

    def __init__(self):
        self.calls = []
        self.last_step_gen_time = 10.0
        self.need_step_gen_time = 10.5
        self.drip_start_times = []

    def _advance_flush_time(self, want_flush_time, want_step_gen_time=0.0):
        self.calls.append((want_flush_time, want_step_gen_time))
        self.last_step_gen_time = want_step_gen_time
        return SENTINEL


class FakeMcu:
    def __init__(self):
        self.fail = False

    def estimated_print_time(self, eventtime):
        if self.fail:
            raise RuntimeError("clock sync lost")
        return 9.8


class Rig:
    def __init__(self, mq=None, mcu=None):
        self.mod = load("flush_monitor")
        self.printer = FakePrinter()
        self.mq = mq if mq is not None else FakeMotionQueuing()
        self.mcu = mcu if mcu is not None else FakeMcu()
        self.printer.add_object("motion_queuing", self.mq)
        self.printer.add_object("mcu", self.mcu)
        self.fm = self.mod.load_config(
            FakeConfig({"summary": "0"}, self.printer, name="flush_monitor"))

    def connect(self):
        self.printer.send_event("klippy:connect")

    def stop(self):
        self.fm._stop = True
        while self.fm._gc_cb in gc.callbacks:
            gc.callbacks.remove(self.fm._gc_cb)


class TestFlushMonitor(unittest.TestCase):
    def setUp(self):
        self.rigs = []

    def tearDown(self):
        for r in self.rigs:
            r.stop()

    def rig(self, **kw):
        r = Rig(**kw)
        self.rigs.append(r)
        return r

    def test_wrapper_calls_orig_once_when_measure_fails(self):
        r = self.rig()
        r.connect()
        self.assertIn("_advance_flush_time", vars(r.mq))   # wrapped
        r.mcu.fail = True
        with mock.patch.object(r.mod.logging, "exception") as lex:
            res = r.mq._advance_flush_time(1.0, 0.5)
            res2 = r.mq._advance_flush_time(2.0, want_step_gen_time=1.5)
        self.assertIs(res, SENTINEL)
        self.assertIs(res2, SENTINEL)
        self.assertEqual(r.mq.calls, [(1.0, 0.5), (2.0, 1.5)])
        # logged once per session
        self.assertEqual(lex.call_count, 1)

    def test_wrapper_calls_orig_once_when_after_fails(self):
        r = self.rig()
        r.connect()
        del r.mq.need_step_gen_time   # the after-measure fails
        with mock.patch.object(r.mod.logging, "exception"):
            res = r.mq._advance_flush_time(1.0, 0.5)
        self.assertIs(res, SENTINEL)
        self.assertEqual(r.mq.calls, [(1.0, 0.5)])

    def test_wrapper_measures(self):
        r = self.rig()
        r.connect()
        r.mq.need_step_gen_time = 11.0
        r.mq._advance_flush_time(1.0, 10.5)   # prev_need_sg = 11.0
        r.mq.last_step_gen_time = 10.5
        r.mq._advance_flush_time(1.0, 11.0)   # stepping: 11.0 > 10.5
        self.assertEqual(r.fm.total.flushes, 2)
        self.assertEqual(r.fm.total.n_margin, 1)
        self.assertAlmostEqual(r.fm.total.margin_min, 10.5 - 9.8)

    def test_orig_error_propagates(self):
        r = self.rig()

        def boom(want_flush_time, want_step_gen_time=0.0):
            r.mq.calls.append((want_flush_time, want_step_gen_time))
            raise ValueError("flush failed")
        r.mq._advance_flush_time = boom
        r.connect()
        with self.assertRaises(ValueError):
            r.mq._advance_flush_time(1.0, 0.5)
        self.assertEqual(r.mq.calls, [(1.0, 0.5)])

    def _assert_inactive(self, r, orig=None):
        """orig: the instance attribute expected after connect (None: the
        class method, nothing set on the instance)."""
        with mock.patch.object(r.mod.logging, "warning") as lw, \
                mock.patch.object(r.mod.threading, "Thread") as th:
            r.connect()
        self.assertTrue(lw.called)
        self.assertFalse(th.called)
        self.assertIs(vars(r.mq).get("_advance_flush_time"), orig)
        self.assertEqual(r.printer.reactor.timers, [])
        self.assertNotIn(r.fm._gc_cb, gc.callbacks)

    def test_inactive_when_attr_missing(self):
        for attr in ("last_step_gen_time", "need_step_gen_time",
                     "drip_start_times"):
            mq = FakeMotionQueuing()
            delattr(mq, attr)
            r = self.rig(mq=mq)
            self._assert_inactive(r)

    def test_inactive_when_advance_missing(self):
        class NoAdvance:
            last_step_gen_time = need_step_gen_time = 0.0
            drip_start_times = []
        mq = NoAdvance()
        r = self.rig(mq=mq)
        with mock.patch.object(r.mod.logging, "warning") as lw:
            r.connect()
        self.assertTrue(lw.called)
        self.assertFalse(hasattr(mq, "_advance_flush_time"))
        self.assertEqual(r.printer.reactor.timers, [])

    def test_inactive_without_estimated_print_time(self):
        class OldMcu:
            pass
        mq = FakeMotionQueuing()
        r = self.rig(mq=mq, mcu=OldMcu())
        self._assert_inactive(r)

    def test_inactive_on_signature_change(self):
        mq = FakeMotionQueuing()

        def f(a, b, c):
            return None
        mq._advance_flush_time = f
        r = self.rig(mq=mq)
        self._assert_inactive(r, f)

    def test_inactive_when_signature_raises(self):
        r = self.rig()
        with mock.patch.object(r.mod.inspect, "signature",
                               side_effect=ValueError("no signature")):
            self._assert_inactive(r)

    def test_active_starts_timer_and_gc(self):
        r = self.rig()
        with mock.patch.object(r.mod.threading, "Thread") as th:
            r.connect()
        self.assertTrue(th.called)
        self.assertEqual(len(r.printer.reactor.timers), 1)   # summary: 0
        self.assertIn(r.fm._gc_cb, gc.callbacks)

    def test_disconnect_removes_gc_callback(self):
        r = self.rig()
        with mock.patch.object(r.mod.threading, "Thread"):
            r.connect()
        self.assertIn(r.fm._gc_cb, gc.callbacks)
        r.printer.send_event("klippy:disconnect")
        self.assertTrue(r.fm._stop)
        self.assertNotIn(r.fm._gc_cb, gc.callbacks)
        # a second disconnect does not fail
        r.printer.send_event("klippy:disconnect")

    def test_shutdown_stops(self):
        r = self.rig()
        with mock.patch.object(r.mod.threading, "Thread"):
            r.connect()
        r.printer.send_event("klippy:shutdown")
        self.assertTrue(r.fm._stop)

    def test_command_reports(self):
        r = self.rig()
        r.connect()
        g = FakeGCmd({}, r.printer.lookup_object("gcode"))
        r.printer.lookup_object("gcode").commands["FLUSH_MONITOR"](g)
        self.assertTrue(g.gcode.responses[0].startswith("flush_monitor: "))


if __name__ == "__main__":
    unittest.main()
