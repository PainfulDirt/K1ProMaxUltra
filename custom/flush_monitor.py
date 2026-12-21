# Step-flush timing monitor (diagnostic, changes nothing)
#
# Kalico's motion_queuing generates the steps in batches while printing: a
# batch is due when only BGFLUSH_SG_LOW_TIME (0.45 s) of generated motion is
# left in the MCU queues. If the host is later than that (a hung reactor, a
# slow step generation, a long gc), the MCU gets steps whose time has
# already passed: "Timer too close" (Pellcorp's MCU firmware only warns, the
# late steps then go out in a burst and the motor may skip).
#
# This measures, while the printer is stepping:
#   margin   generated motion left in the queues when a flush starts (s);
#            < 0 means the MCU ran out of steps
#   gen      time one flush (step generation + queueing) took (s)
#   lag      how late a 25 ms reactor timer ran (main loop blocked) (s)
#   gc       Python garbage collection pauses per generation (s)
# and, when the main loop is blocked longer than stack_after, logs the stack
# of the main thread (a watchdog thread samples it).
#
#   [flush_monitor]
#   summary: 60         # s between summary lines in klippy.log (0 = none)
#   margin_log: 0.15    # log a flush that starts with less margin (s)
#   lag_log: 0.10       # log a reactor lag above this (s)
#   gc_log: 0.05        # log a gc pause above this (s)
#   stack_after: 0.15   # main loop blocked this long -> log its stack (s)
#
# It wraps Kalico's private motion_queuing._advance_flush_time. At connect it
# checks the internals it reads (_advance_flush_time(want_flush_time,
# want_step_gen_time), last_step_gen_time, need_step_gen_time,
# drip_start_times, mcu.estimated_print_time); when one changed it logs a
# warning and stays off (no wrapper, timer or thread). The wrapper always
# calls the original exactly once and returns its result; a measuring error
# is logged once and never touches the flush. A restart (klippy:disconnect)
# removes the gc callback.
#
# FLUSH_MONITOR [RESET=1] reports the totals (RESET=1 starts over).
# Status: printer["flush_monitor"] (totals since the last reset).
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import gc
import inspect
import logging
import sys
import threading
import time
import traceback

TICK = 0.025
# motion_queuing._advance_flush_time's parameters this wrapper expects
SIGNATURE = ("want_flush_time", "want_step_gen_time")
# margin histogram: 5 ms bins from HIST_LO, everything below/above in the
# first/last bin (fixed size: Fluidd may query the status several times/s)
HIST_LO = -0.5
HIST_BIN = 0.005
HIST_N = 400


class _Stats:
    def __init__(self):
        self.flushes = 0
        self.hist = [0] * HIST_N
        self.n_margin = 0
        self.margin_min = None
        self.late = 0          # flushes that started with margin < 0
        self.gen_max = 0.0
        self.gen_sum = 0.0
        self.lag_max = 0.0
        self.lags = 0          # reactor lags above lag_log
        self.gc_max = [0.0, 0.0, 0.0]
        self.gc_n = [0, 0, 0]
        self.stalls = 0        # main loop blocked > stack_after

    def add_margin(self, m):
        i = int((m - HIST_LO) / HIST_BIN)
        self.hist[min(HIST_N - 1, max(0, i))] += 1
        self.n_margin += 1
        if self.margin_min is None or m < self.margin_min:
            self.margin_min = m
        if m < 0.0:
            self.late += 1

    def pct(self, q):
        """Lower edge of the bin holding the q quantile."""
        if not self.n_margin:
            return None
        want = q * self.n_margin
        acc = 0
        for i, c in enumerate(self.hist):
            acc += c
            if acc > want:
                return HIST_LO + i * HIST_BIN
        return HIST_LO + (HIST_N - 1) * HIST_BIN

    def line(self):
        f = lambda v: "-" if v is None else "%.3f" % v
        return ("flushes=%d margin min=%s p1=%s p5=%s late=%d gen avg=%.4f "
                "max=%.4f lag max=%.3f (>log %d) stalls=%d gc max g0/g1/g2="
                "%.3f/%.3f/%.3f n=%d/%d/%d" % (
                    self.flushes, f(self.margin_min), f(self.pct(.01)),
                    f(self.pct(.05)), self.late,
                    self.gen_sum / self.flushes if self.flushes else 0.0,
                    self.gen_max, self.lag_max, self.lags, self.stalls,
                    self.gc_max[0], self.gc_max[1], self.gc_max[2],
                    self.gc_n[0], self.gc_n[1], self.gc_n[2]))

    def status(self):
        return {"flushes": self.flushes, "margin_min": self.margin_min,
                "margin_p1": self.pct(.01), "margin_p5": self.pct(.05),
                "late": self.late, "gen_max": self.gen_max,
                "lag_max": self.lag_max, "stalls": self.stalls,
                "gc_max": list(self.gc_max), "gc_n": list(self.gc_n),
                "hist_lo": HIST_LO, "hist_bin": HIST_BIN}


class FlushMonitor:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.summary = config.getfloat("summary", 60.0, minval=0.0)
        self.margin_log = config.getfloat("margin_log", 0.15)
        self.lag_log = config.getfloat("lag_log", 0.10, above=0.0)
        self.gc_log = config.getfloat("gc_log", 0.05, above=0.0)
        self.stack_after = config.getfloat("stack_after", 0.15, above=0.05)
        self.total = _Stats()
        self.window = _Stats()
        self.window_start = None
        self.mq = self.mcu = None
        self.prev_need_sg = 0.0
        self.last_gc = None    # (generation, duration, monotonic end)
        self._gc_t0 = None
        self._tick = time.monotonic()
        self._next_tick = None
        self._dumped = False
        self._main_ident = threading.get_ident()
        self._stop = False
        self._measure_logged = False
        self._status = None
        self._status_time = 0.0
        self.printer.register_event_handler("klippy:connect", self._connect)
        self.printer.register_event_handler("klippy:shutdown", self._halt)
        self.printer.register_event_handler("klippy:disconnect",
                                            self._disconnect)
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command(
            "FLUSH_MONITOR", self.cmd_FLUSH_MONITOR,
            desc="Step-flush timing totals (RESET=1 starts over)")

    # setup -----------------------------------------------------------------
    def _connect(self):
        self.mq = self.printer.lookup_object("motion_queuing", None)
        self.mcu = self.printer.lookup_object("mcu", None)
        problems = self._api_problems()
        if problems:
            logging.warning("flush_monitor: Kalico internals changed (%s), "
                            "not active", "; ".join(problems))
            return
        orig = self.mq._advance_flush_time

        def wrapper(*args, **kwargs):
            # orig runs exactly once, outside any try: the monitor must
            # never skip or repeat a flush, or swallow its error
            before = self._measure_before(args, kwargs)
            result = orig(*args, **kwargs)
            if before is not None:
                self._measure_after(before)
            return result
        self.mq._advance_flush_time = wrapper
        gc.callbacks.append(self._gc_cb)
        now = self.reactor.monotonic()
        self._next_tick = now + TICK
        self.reactor.register_timer(self._lag_timer, self._next_tick)
        if self.summary:
            self.reactor.register_timer(self._summary_timer,
                                        now + self.summary)
        t = threading.Thread(target=self._watchdog, name="flush_monitor")
        t.daemon = True
        t.start()
        logging.info("flush_monitor: active")

    def _api_problems(self):
        """What is missing of the Kalico internals this wraps ([] = ok)."""
        mq, problems = self.mq, []
        if mq is None:
            return ["no motion_queuing"]
        for attr in ("_advance_flush_time", "last_step_gen_time",
                     "need_step_gen_time", "drip_start_times"):
            if not hasattr(mq, attr):
                problems.append("motion_queuing." + attr)
        if self.mcu is None or not hasattr(self.mcu, "estimated_print_time"):
            problems.append("mcu.estimated_print_time")
        if hasattr(mq, "_advance_flush_time"):
            try:
                names = list(inspect.signature(
                    mq._advance_flush_time).parameters)
            except Exception:
                names = None
            if names != list(SIGNATURE):
                problems.append("_advance_flush_time%s" % (
                    "(?)" if names is None else "(%s)" % ", ".join(names)))
        return problems

    def _halt(self):
        self._stop = True

    def _disconnect(self):
        # a restart (FIRMWARE_RESTART, RESTART) loads a new instance; the
        # old callback must not keep running for every gc
        self._stop = True
        try:
            while self._gc_cb in gc.callbacks:
                gc.callbacks.remove(self._gc_cb)
        except ValueError:
            pass

    # measurements ----------------------------------------------------------
    def _measure_failed(self):
        if not self._measure_logged:
            self._measure_logged = True
            logging.exception("flush_monitor: measuring failed (logged once)")

    def _measure_before(self, args, kwargs):
        """(start time, estimated print time, margin, stepping, want_sg),
        or None when measuring failed."""
        try:
            mq = self.mq
            want_sg = (args[1] if len(args) > 1
                       else kwargs.get("want_step_gen_time", 0.0))
            now = self.reactor.monotonic()
            est = self.mcu.estimated_print_time(now)
            # stepping without a gap since the last flush: motion was
            # pending that the last flush had not generated yet
            # (homing/probing "drip" moves run with small margins on purpose)
            stepping = (self.prev_need_sg > mq.last_step_gen_time + 0.001
                        and not mq.drip_start_times)
            margin = mq.last_step_gen_time - est
            return now, est, margin, stepping, want_sg
        except Exception:
            self._measure_failed()
            return None

    def _measure_after(self, before):
        try:
            now, est, margin, stepping, want_sg = before
            gen = self.reactor.monotonic() - now
            self.prev_need_sg = self.mq.need_step_gen_time
            for s in (self.total, self.window):
                s.flushes += 1
                s.gen_sum += gen
                s.gen_max = max(s.gen_max, gen)
                if stepping:
                    s.add_margin(margin)
            if stepping and margin < self.margin_log:
                logging.info(
                    "flush_monitor: flush with margin %.3f s (gen %.4f s, "
                    "want_sg %.3f, est %.3f, last gc %s)", margin, gen,
                    want_sg, est, self._gc_text())
        except Exception:
            self._measure_failed()

    def _lag_timer(self, eventtime):
        try:
            self._lag_check(eventtime)
        except Exception:
            logging.exception("flush_monitor: lag check failed")
        self._next_tick = eventtime + TICK
        return self._next_tick

    def _lag_check(self, eventtime):
        lag = eventtime - self._next_tick
        self._tick = time.monotonic()
        self._dumped = False
        if lag > 0.0:
            for s in (self.total, self.window):
                s.lag_max = max(s.lag_max, lag)
                if lag > self.lag_log:
                    s.lags += 1
            if lag > self.lag_log:
                logging.info("flush_monitor: reactor lag %.3f s (last gc %s)",
                             lag, self._gc_text())

    def _gc_cb(self, phase, info):
        if phase == "start":
            self._gc_t0 = time.monotonic()
            return
        if self._gc_t0 is None:
            return
        end = time.monotonic()
        d = end - self._gc_t0
        g = min(2, max(0, int(info.get("generation", 0))))
        self._gc_t0 = None
        self.last_gc = (g, d, end)
        for s in (self.total, self.window):
            s.gc_n[g] += 1
            s.gc_max[g] = max(s.gc_max[g], d)
        if d > self.gc_log:
            logging.info("flush_monitor: gc generation %d took %.3f s "
                         "(collected %s)", g, d, info.get("collected"))

    def _gc_text(self):
        if self.last_gc is None:
            return "none"
        g, d, end = self.last_gc
        return "g%d %.3f s, %.2f s ago" % (g, d, time.monotonic() - end)

    def _watchdog(self):
        while not self._stop:
            time.sleep(0.02)
            blocked = time.monotonic() - self._tick
            if blocked < self.stack_after or self._dumped:
                continue
            self._dumped = True
            frame = sys._current_frames().get(self._main_ident)
            stack = ("".join(traceback.format_stack(frame, limit=12))
                     if frame is not None else "(no frame)\n")
            for s in (self.total, self.window):
                s.stalls += 1
            logging.info("flush_monitor: main loop blocked %.3f s, stack:\n%s",
                         blocked, stack)

    def _summary_timer(self, eventtime):
        # a diagnostic must never shut Klipper down: an exception in a
        # reactor timer is "Unhandled exception during run" (2026-12-14)
        try:
            if self.window.flushes and self.window.n_margin:
                logging.info("flush_monitor: last %.0f s: %s", self.summary,
                             self.window.line())
        except Exception:
            logging.exception("flush_monitor: summary failed")
        self.window = _Stats()
        return eventtime + self.summary

    # interface -------------------------------------------------------------
    def get_status(self, eventtime):
        # cheap: recomputed at most once a second
        if self._status is None or eventtime - self._status_time > 1.0:
            self._status = self.total.status()
            self._status_time = eventtime
        return self._status

    def cmd_FLUSH_MONITOR(self, gcmd):
        gcmd.respond_info("flush_monitor: " + self.total.line())
        if gcmd.get_int("RESET", 0):
            self.total = _Stats()
            self._status = None
            gcmd.respond_info("flush_monitor: reset")


def load_config(config):
    return FlushMonitor(config)
