# Quieter X/Y motors: chopper registers of the TMC2209 found by measuring
#
# A stepper driver switches the motor current on and off tens of thousands of
# times a second. How (TBL, TOFF, HSTRT, HEND: driver_* in [tmc2209 ...])
# decides how smoothly the motor turns at the speeds where it hums. This moves
# one motor back and forth with one setting after the other and keeps the one
# that shakes the head least.
#
# CHOPPER_TUNE [MOTOR=A|B|BOTH] [SPEEDS=48,70]: ~15 min per motor. Needs a
# homed printer, a clear plate and the Pi. On a CoreXY printer a diagonal
# turns one motor only: along X+Y motor A = stepper_x, along X-Y motor B =
# stepper_y.
#   1. with the present setting, 20 to 100 mm/s: the two speeds where the
#      motor shakes most (SPEEDS= skips this)
#   2. a search at those speeds, from four starting points (130-210 settings)
#   3. the best three once more
#   4. the winner against the present setting, turn and turn about, at nine
#      speeds from 25 to 200 mm/s: only that decides
# The driver has the old setting again afterwards, whatever happened, and X
# and Y are homed. Phase correction is off meanwhile (it is made for one
# setting).
# CHOPPER_TUNE_SAVE [MOTOR=]: put a better setting in printer.cfg
# (SAVE_CONFIG). Phase correction has to be calibrated again after that.
#
# The accelerometer's samples go straight to the Pi (helper/lidar_chopper.py);
# the K1 only moves and compares numbers.
#
# The method (one motor at a time, search order, click and whine limits) is
# chopper-autotune's, github.com/anton-vinogradov/chopper-autotune (MIT); the
# code here is written for this printer and shares none of it.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections
import itertools
import logging

try:
    from . import shaper_remote
except ImportError:
    import shaper_remote

Setting = collections.namedtuple("Setting", "tbl toff hstrt hend")
FIELDS = Setting._fields
FCLK = 12e6
BLANK = (16, 24, 32, 40)        # clocks per TBL, TMC2208/2209
TBL, TOFF = (1, 2, 3), tuple(range(1, 9))
HSTRT, HEND = tuple(range(8)), tuple(range(16))
# below this the chopper itself can be heard (its frequency is an estimate
# from above, a TMC2209 still whined at 27 kHz of it)
WHINE = 30e3
HYST_MAX = 15                   # effective; 16 is the data sheet's limit
STEPPERS = {"A": "stepper_x", "B": "stepper_y"}
WAYS = {"A": (0.7071068, 0.7071068), "B": (0.7071068, -0.7071068)}
SCAN = tuple(range(20, 101, 4))
CHECK = (25, 38, 50, 70, 90, 110, 140, 170, 200)
ACCEL = 5000.0
EVEN = 0.6                      # s at constant speed that count
MARGIN = 0.04                   # s left out on both sides of them
# the winner has to shake at least this much less at the tuned speeds, no
# speed of the check may get this much worse
BETTER, WORSE = 0.10, 0.20


def frequency(s):
    """Upper bound of the chopper frequency (two slow decays, the rest at its
    shortest)."""
    return FCLK / (2.0 * (BLANK[s.tbl] + 24 + 32 * s.toff))


def allowed(s):
    """Whether the search may try s."""
    return (s.tbl in TBL and s.toff in TOFF and s.hstrt in HSTRT
            and s.hend in HEND
            and not (s.toff == 1 and s.tbl < 2)         # data sheet
            and s.hstrt + 1 + s.hend - 3 <= HYST_MAX
            and frequency(s) >= WHINE)


def text(s):
    return "%d/%d/%d/%d" % s


def search(score, starts, rounds=2):
    """Coordinate descent from every start: TBL with TOFF, then HSTRT, then
    HEND, then HSTRT against HEND (the same hysteresis split another way),
    until nothing gets better. score(setting) -> lower is better, called once
    per setting. Returns {setting: score}."""
    seen = {}

    def value(s):
        if s not in seen:
            seen[s] = score(s)
        return seen[s]

    for best in starts:
        value(best)
        for _ in range(rounds):
            before = best
            for step in (
                    lambda b: [b._replace(tbl=t, toff=o)
                               for t, o in itertools.product(TBL, TOFF)],
                    lambda b: [b._replace(hstrt=v) for v in HSTRT],
                    lambda b: [b._replace(hend=v) for v in HEND],
                    lambda b: [b._replace(hstrt=v, hend=b.hstrt + b.hend - v)
                               for v in HSTRT]):
                for s in step(best):
                    if allowed(s) and value(s) < seen[best]:
                        best = s
            if best == before:
                break
    return seen


def worst_speeds(curve, n=2):
    """curve: [(speed, vibration)], even steps. The n speeds that stand out
    most against the rising background (each against the mean of the
    quietest neighbours up to 4 steps to its left and right)."""
    out = []
    for i in range(1, len(curve) - 1):
        v, m = curve[i]
        if m < curve[i - 1][1] or m < curve[i + 1][1]:
            continue
        left = min(c[1] for c in curve[max(0, i - 4):i])
        right = min(c[1] for c in curve[i + 1:i + 5])
        out.append((m / max((left + right) / 2.0, 1e-6), v))
    out.sort(reverse=True)
    return sorted(v for r, v in out[:n] if r > 1.1)


class ChopperTune:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.service = config.get("service")
        self.center = config.getfloatlist("center", (150.0, 150.0), count=2)
        self.z = config.getfloat("z", 20.0, minval=5.0)
        self.rt = self.printer.load_object(config, "resonance_tester")
        self.gcode = self.printer.lookup_object("gcode")
        self.result = {}            # motor -> the last run's result
        self.busy = False
        for name in ("CHOPPER_TUNE", "CHOPPER_TUNE_SAVE"):
            self.gcode.register_command(name, getattr(self, "cmd_" + name),
                                        desc=getattr(self, "desc_" + name))

    def get_status(self, eventtime):
        return {"result": dict((m, {"better": r["better"],
                                    "setting": text(r["best"])})
                               for m, r in self.result.items())}

    # --- the drivers -------------------------------------------------------
    def _driver(self, motor):
        name = "tmc2209 " + STEPPERS[motor]
        tmc = self.printer.lookup_object(name, None)
        if tmc is None or not hasattr(tmc, "fields") \
                or not hasattr(tmc, "mcu_tmc"):
            raise self.printer.command_error("CHOPPER_TUNE: no [%s], or"
                                             " Kalico changed it" % (name,))
        return tmc

    def _read(self, tmc):
        return Setting(*(int(tmc.fields.get_field(f)) for f in FIELDS))

    def _write(self, tmc, s):
        """All four in one register write, so no mixture is ever active."""
        for f in FIELDS:
            val = tmc.fields.set_field(f, getattr(s, f))
        toolhead = self.printer.lookup_object("toolhead")
        tmc.mcu_tmc.set_register("CHOPCONF", val,
                                 toolhead.get_last_move_time())

    # --- moves -------------------------------------------------------------
    def _strokes(self, speeds, way):
        """There and back at every speed, all queued. Returns the moves as
        (start, end, even from, even to) in print time."""
        toolhead = self.printer.lookup_object("toolhead")
        cx, cy = self.center
        moves = []
        for v in speeds:
            ramp = v / ACCEL
            d = v * (EVEN + 2 * MARGIN + ramp)
            ends = [(cx + s * way[0] * d / 2, cy + s * way[1] * d / 2)
                    for s in (-1, 1)]
            toolhead.manual_move(ends[0], 100.0)
            for end in (ends[1], ends[0]):
                toolhead.dwell(0.1)
                toolhead.manual_move(end, float(v))
                t1 = toolhead.get_last_move_time()
                t0 = t1 - (d / v + ramp)
                moves.append((t0, t1, t0 + ramp + MARGIN,
                              t1 - ramp - MARGIN))
        toolhead.wait_moves()
        return moves

    def _measure(self, run, setting, speeds):
        """{speed: (vibration, clicks per move)} with this setting."""
        if setting != run["now"]:
            self._write(run["tmc"], setting)
            run["now"] = setting
        moves = self._strokes(speeds, run["way"])
        end = self.reactor.monotonic() + 5.0
        while True:
            if run["stream"].error is not None:
                raise shaper_remote.RemoteError(run["stream"].error)
            rep = run["chan"].call({"cmd": "chop_score", "moves": moves},
                                   10.0)
            if not rep.get("wait"):
                break
            now = self.reactor.monotonic()
            if now > end:
                raise shaper_remote.RemoteError(
                    "the accelerometer's samples don't arrive")
            self.reactor.pause(now + 0.05)
        out = {}
        for i, v in enumerate(speeds):
            a, b = rep["scores"][2 * i:2 * i + 2]
            out[v] = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        return out

    # --- one motor ---------------------------------------------------------
    def _tune(self, gcmd, run, motor, speeds):
        old = run["now"]
        if not speeds:
            curve = [(v, self._measure(run, old, [v])[v][0]) for v in SCAN]
            speeds = worst_speeds(curve)
            if not speeds:
                gcmd.respond_info(
                    "Chopper, motor %s: no speed from %d to %d mm/s stands"
                    " out, nothing to tune" % (motor, SCAN[0], SCAN[-1]))
                return
        base = self._measure(run, old, speeds)
        gcmd.respond_info(
            "Chopper, motor %s: now %s (TBL/TOFF/HSTRT/HEND), tuning at %s"
            " mm/s" % (motor, text(old), " and ".join(
                "%d" % v for v in speeds)))

        def score(s):
            m = self._measure(run, s, speeds)
            return sum(m[v][0] / max(base[v][0], 1e-6) * (1.0 + m[v][1])
                       for v in speeds) / len(speeds)

        starts = [s for s in [old] + [Setting(2, 3, 3, e) for e in (0, 7, 14)]
                  if allowed(s)]
        seen = search(score, starts)
        # one lucky measurement must not win
        top = sorted((s for s in seen if s != old), key=seen.get)[:3]
        final = dict((s, (seen[s] + score(s) + score(s)) / 3.0) for s in top)
        best = min(final, key=final.get)
        # turn and turn about, so that warming up counts for both alike
        speeds_all = sorted(set(CHECK) | set(speeds))
        sums = {old: dict.fromkeys(speeds_all, 0.0),
                best: dict.fromkeys(speeds_all, 0.0)}
        clicks = {old: 0.0, best: 0.0}
        for s in (old, best, best, old, old, best):
            for v, (m, c) in self._measure(run, s, speeds_all).items():
                sums[s][v] += m / 3.0
                clicks[s] += c
        change = dict((v, sums[best][v] / max(sums[old][v], 1e-6) - 1.0)
                      for v in speeds_all)
        tuned = sum(change[v] for v in speeds) / len(speeds)
        better = (tuned <= -BETTER and max(change.values()) < WORSE
                  and sum(change.values()) <= 0.0
                  and clicks[best] <= clicks[old])
        self.result[motor] = {"better": better, "best": best, "old": old}
        try:
            run["chan"].call({"cmd": "chop_save", "motor": motor, "result": {
                "old": list(old), "best": list(best), "better": better,
                "speeds": list(speeds),
                "tried": sorted([list(s), round(v, 4)]
                                for s, v in seen.items()),
                "check": [[v, round(sums[old][v], 1),
                           round(sums[best][v], 1)] for v in speeds_all]}})
        except Exception:
            logging.exception("chopper_tune: result not saved on the Pi")
        gcmd.respond_info(
            "Chopper, motor %s: best of %d settings %s, vibration %+.0f %% at"
            " %s mm/s\n  %s\n  %s" % (
                motor, len(seen), text(best), tuned * 100.0,
                " and ".join("%d" % v for v in speeds),
                ", ".join("%d: %+.0f %%" % (v, change[v] * 100.0)
                          for v in speeds_all),
                "better: CHOPPER_TUNE_SAVE keeps it" if better else
                "not clearly better, keep the present setting"))

    desc_CHOPPER_TUNE = (
        "Find the driver setting the X/Y motors run smoothest with"
        " (MOTOR=A|B|BOTH, ~15 min each, homed, plate clear)")

    def cmd_CHOPPER_TUNE(self, gcmd):
        motor = gcmd.get("MOTOR", "BOTH").strip().upper()
        if motor not in ("A", "B", "BOTH"):
            raise gcmd.error("CHOPPER_TUNE: MOTOR=A, B or BOTH")
        try:
            speeds = sorted(set(int(v) for v in gcmd.get(
                "SPEEDS", "").split(",") if v.strip()))
        except ValueError:
            speeds = [0]
        if len(speeds) > 4 or any(not 10 <= v <= 200 for v in speeds):
            raise gcmd.error("CHOPPER_TUNE: SPEEDS= takes up to 4 speeds from"
                             " 10 to 200 mm/s")
        now = self.reactor.monotonic()
        ps = self.printer.lookup_object("print_stats", None)
        if self.busy or ps is not None and ps.get_status(now)["state"] in (
                "printing", "paused"):
            raise gcmd.error("CHOPPER_TUNE: not available while printing")
        st = self.printer.lookup_object("toolhead").get_status(now)
        if any(a not in st["homed_axes"] for a in "xyz"):
            raise gcmd.error("CHOPPER_TUNE: home first (G28)")
        motors = ["A", "B"] if motor == "BOTH" else [motor]
        tmcs = [self._driver(m) for m in motors]
        self.busy = True
        try:
            self._run_all(gcmd, motors, tmcs, speeds, st)
        except Exception as e:
            # everything: an uncaught exception would shut Klipper down
            if not isinstance(e, (shaper_remote.RemoteError, OSError,
                                  self.printer.command_error)):
                logging.exception("chopper_tune")
            raise gcmd.error("CHOPPER_TUNE failed: %s. %s" % (
                e or type(e).__name__,
                "Klipper is shut down: after FIRMWARE_RESTART the drivers have"
                " printer.cfg's setting" if self.printer.is_shutdown() else
                "The drivers have their old setting"))
        finally:
            self.busy = False

    def _run_all(self, gcmd, motors, tmcs, speeds, st):
        run_script = self.gcode.run_script_from_command
        chips = [c for m, c in self.rt.accel_chips]
        if not chips:
            raise shaper_remote.RemoteError("no accelerometer")
        pc = self.printer.lookup_object("phase_correction", None)
        phase = pc is not None and pc.get_status(
            self.reactor.monotonic()).get("enabled")
        # its own connection for the samples: their replies must not get
        # mixed with the answers waited for
        chan = data = None
        undo = []
        try:
            chan = shaper_remote.Channel(self.reactor, self.service)
            chan.call({"cmd": "chop_begin"}, 10.0)
            data = shaper_remote.Channel(self.reactor, self.service)
            shaper_remote.rest_extruder(self.printer)
            # from here on something changes
            if phase:
                undo.append("PHASE_CORRECTION_ENABLE")
                run_script("PHASE_CORRECTION_DISABLE")
            undo.append(
                "SET_VELOCITY_LIMIT ACCEL=%.0f MINIMUM_CRUISE_RATIO=%.3f" % (
                    st["max_accel"], st["minimum_cruise_ratio"]))
            run_script("SET_VELOCITY_LIMIT ACCEL=%.0f MINIMUM_CRUISE_RATIO=0"
                       "\nG90\nG0 Z%.1f F900" % (ACCEL, self.z))
            undo.append("G28 X Y")
            for motor, tmc in zip(motors, tmcs):
                old = self._read(tmc)
                stream = shaper_remote.Stream(data, motor, "chop_data")
                run = {"tmc": tmc, "now": old, "way": WAYS[motor],
                       "chan": chan, "stream": stream}
                chips[0].batch_bulk.add_client(stream.handle_batch)
                try:
                    self._tune(gcmd, run, motor, speeds)
                finally:
                    stream.done = True
                    self._write(tmc, old)
            chan.call({"cmd": "chop_end"}, 5.0)
        finally:
            for c in (chan, data):
                if c is not None:
                    c.close()
            for script in reversed(undo if not self.printer.is_shutdown()
                                   else []):
                try:
                    run_script(script)
                except Exception:
                    logging.exception("chopper_tune: %s", script)
                    gcmd.respond_info("CHOPPER_TUNE: %s failed, run it by"
                                      " hand" % (script,))

    desc_CHOPPER_TUNE_SAVE = (
        "Put CHOPPER_TUNE's better driver settings in printer.cfg (then"
        " SAVE_CONFIG and calibrate the phase correction again)")

    def cmd_CHOPPER_TUNE_SAVE(self, gcmd):
        motor = gcmd.get("MOTOR", "BOTH").strip().upper()
        good = [m for m in sorted(self.result) if self.result[m]["better"]
                and motor in (m, "BOTH")]
        if not good:
            raise gcmd.error("CHOPPER_TUNE_SAVE: no better setting measured"
                             " since the last restart (CHOPPER_TUNE)")
        cf = self.printer.lookup_object("configfile")
        for m in good:
            best = self.result[m]["best"]
            for f in FIELDS:
                cf.set("tmc2209 " + STEPPERS[m], "driver_" + f,
                       "%d" % getattr(best, f))
            gcmd.respond_info("Motor %s: %s" % (m, text(best)))
        gcmd.respond_info(
            "SAVE_CONFIG writes it and restarts. Then"
            " PHASE_CORRECTION_CALIBRATE: the old profile belongs to the old"
            " setting")


def load_config(config):
    return ChopperTune(config)
