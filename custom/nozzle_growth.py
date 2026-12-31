# Nozzle growth with temperature, measured with the load cells
#
# The True Zero touch makes Z=0 with the nozzle at 150 C (hotter would mark
# the plate), but the first layer prints at 210-250 C: the hot nozzle is
# longer, so it sits closer to the plate than Z says. This measures by how
# much per degree.
#
# NOZZLE_GROWTH_CALIBRATE [TEMPS=100,125,150,170] [SOAK=60] [SAMPLES=3]
#   [SAVE=1]: at each temperature (up, then down again) the Microprobe and the
#   nozzle touch the same spot. The nozzle's reading minus the probe's is
#   how far the nozzle sticks out, whatever the bed does meanwhile; a line
#   through them, with a steady drift in time taken out, is the growth. Bed
#   heater off during the touches. Needs a homed printer and a clean nozzle
#   (the button NOZZLE_GROWTH_RUN does all of it). A run that doesn't fit a
#   line (ooze on the nozzle) or gives an implausible value is not saved.
# NOZZLE_GROWTH [VALUE=<um per C>]: show it, set it by hand, 0 = forget it.
#
# Saved as nozzle_growth = {"k": um/C, "ref": C, ...} in variables.cfg.
# FILAMENT_APPLY (custom/filament_store.py) uses it at print start: ref is the
# first-layer temperature [load_cell_probe] z_offset was tuned at, and only
# what is hotter than that is lifted.
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging
import math
import time

# um per C; a brass or steel nozzle in a K1 hotend: others measured 0.46-1.13
K_MIN, K_MAX = 0.1, 2.5
# the touches may never be hotter than this (textured PEI)
TOUCH_MAX = 180.0
TOUCH_MIN = 40.0


def fit_growth(meas):
    """meas: (nozzle C, time s, nozzle - probe mm). Fits
    value = a + k * T + drift * t. Returns (k mm/C, drift mm/s, rms, the
    largest residual, the standard error of k); ValueError when the
    temperatures can't be told apart from the time."""
    n = len(meas)
    if n < 4:
        raise ValueError("need at least 4 measurements")
    mt = sum(m[0] for m in meas) / float(n)
    ms = sum(m[1] for m in meas) / float(n)
    mv = sum(m[2] for m in meas) / float(n)
    T = [m[0] - mt for m in meas]
    s = [m[1] - ms for m in meas]
    v = [m[2] - mv for m in meas]
    tt, ss = sum(a * a for a in T), sum(a * a for a in s)
    ts = sum(a * b for a, b in zip(T, s))
    tv = sum(a * b for a, b in zip(T, v))
    sv = sum(a * b for a, b in zip(s, v))
    det = tt * ss - ts * ts
    # temperature and time have to be independent of each other
    if tt < 1.0 or ss <= 0.0 or det < 0.2 * tt * ss:
        raise ValueError("the temperatures can't be told from the drift")
    k = (tv * ss - sv * ts) / det
    drift = (sv * tt - tv * ts) / det
    res = [c - k * a - drift * b for a, b, c in zip(T, s, v)]
    rss = sum(r * r for r in res)
    err = math.sqrt(rss / (n - 3) * ss / det) if n > 3 else 0.0
    return (k, drift, math.sqrt(rss / n), max(abs(r) for r in res), err)


def _load_cell_probe(printer):
    """The load cell's probe object (last_z_result) or None: Kalico aug2026
    via get_printer_probe(), nov2026 via probe_list."""
    lcp = printer.lookup_object("load_cell_probe", None)
    if lcp is None:
        return None
    get = getattr(lcp, "get_printer_probe", None)
    if get is not None:
        return get()
    pl = printer.lookup_object("probe_list", None)
    return pl.get_probe("load_cell_probe") if pl is not None else None


class NozzleGrowth:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        # the first-layer temperature [load_cell_probe] z_offset was tuned at
        self.ref = config.getfloat("reference_temp", 220.0, minval=150.0,
                                   maxval=300.0)
        # beside the True Zero touch's own spot (the mesh's zero reference)
        self.dx = config.getfloat("spot_dx", 15.0)
        # a fit off by more than this at any touch isn't saved
        self.max_error = config.getfloat("max_error", 0.012, above=0.0)
        for name in ("NOZZLE_GROWTH_CALIBRATE", "NOZZLE_GROWTH"):
            self.gcode.register_command(name, getattr(self, "cmd_" + name),
                                        desc=getattr(self, "desc_" + name))

    def _run(self, script):
        self.gcode.run_script_from_command(script)

    def _saved(self):
        sv = self.printer.lookup_object("save_variables", None)
        g = sv.allVariables.get("nozzle_growth") if sv is not None else None
        return g if isinstance(g, dict) and g.get("k") else None

    def _save(self, value):
        self._run('SAVE_VARIABLE VARIABLE=nozzle_growth VALUE="%s"'
                  % (repr(value).replace(" ", ""),))

    @staticmethod
    def _effect(k, ref):
        return ", ".join("%dC %+.3f" % (t, k * (t - ref) / 1000.0)
                         for t in (230, 250, 270) if t > ref)

    def _heater(self, name):
        obj = self.printer.lookup_object(name, None)
        return obj.get_heater() if name == "extruder" and obj else obj

    def _target(self, name):
        h = self._heater(name)
        if h is None:
            return 0.0
        return float(h.get_status(self.reactor.monotonic())["target"])

    def _nozzle(self, temp):
        """To temp, cooling included (M109 only waits while heating up)."""
        if temp <= 0.0:
            self._run("M104 S0")
            return
        now = self.reactor.monotonic()
        if self._heater("extruder").get_temp(now)[0] > temp + 3.0:
            self._run("M104 S%.0f\nTEMPERATURE_WAIT SENSOR=extruder"
                      " MAXIMUM=%.0f" % (temp, max(temp + 3.0, 40.0)))
        else:
            self._run("M109 S%.0f" % (temp,))

    def _temps(self, gcmd):
        text = gcmd.get("TEMPS", "100,125,150,170")
        try:
            temps = sorted(set(float(t) for t in text.split(",")
                               if t.strip()))
        except ValueError:
            raise gcmd.error("NOZZLE_GROWTH_CALIBRATE: TEMPS=%s is not a list"
                             " of temperatures" % (text,))
        if len(temps) < 3 or temps[0] < TOUCH_MIN or temps[-1] > TOUCH_MAX:
            raise gcmd.error(
                "NOZZLE_GROWTH_CALIBRATE: TEMPS needs 3 or more temperatures"
                " from %.0f to %.0f C (hotter would mark the plate)"
                % (TOUCH_MIN, TOUCH_MAX))
        return temps

    desc_NOZZLE_GROWTH_CALIBRATE = (
        "Measure how much longer the nozzle gets per degree (load cell"
        " touches at TEMPS=, clean nozzle, homed printer)")

    def cmd_NOZZLE_GROWTH_CALIBRATE(self, gcmd):
        temps = self._temps(gcmd)
        soak = gcmd.get_float("SOAK", 60.0, minval=0.0, maxval=600.0)
        samples = gcmd.get_int("SAMPLES", 3, minval=1, maxval=9)
        now = self.reactor.monotonic()
        ps = self.printer.lookup_object("print_stats", None)
        if ps is not None and ps.get_status(now)["state"] in ("printing",
                                                              "paused"):
            raise gcmd.error("NOZZLE_GROWTH_CALIBRATE: not available while"
                             " printing")
        toolhead = self.printer.lookup_object("toolhead")
        homed = toolhead.get_status(now)["homed_axes"]
        if any(a not in homed for a in "xyz"):
            raise gcmd.error("NOZZLE_GROWTH_CALIBRATE: home first (G28)")
        lc = _load_cell_probe(self.printer)
        probe = self.printer.lookup_object("probe", None)
        if lc is None or probe is None:
            raise gcmd.error("NOZZLE_GROWTH_CALIBRATE: needs [probe] and"
                             " [load_cell_probe]")
        ref = self.printer.lookup_object("configfile").get_status(now)[
            "settings"]["bed_mesh"].get("zero_reference_position") \
            or (153.0, 173.3)
        x, y = ref[0] + self.dx, ref[1]
        nozzle, bed = self._target("extruder"), self._target("heater_bed")
        order = temps + temps[-2::-1]
        gcmd.respond_info(
            "Nozzle growth: %d touches at %s C at X%.0f Y%.0f, about %.0f min"
            % (len(order), ", ".join("%.0f" % t for t in order), x, y,
               len(order) * (soak + 45.0) / 60.0))
        meas = []
        try:
            for i, temp in enumerate(order):
                self._run("G90\nG0 Z10 F900")
                self._nozzle(temp)
                self._run("G4 P%.0f" % (soak * 1000.0,))
                meas.append(self._touch(lc, probe, x, y, samples, bed,
                                        first=not i))
                gcmd.respond_info("  %.0f C: %.4f" % (meas[-1][0],
                                                      meas[-1][2]))
        finally:
            # off the bed, heaters as they were; a failing lift must not
            # hide the error that led here
            for script in ("G90\nG0 Z10 F900", "M104 S%.0f" % (nozzle,)):
                try:
                    self._run(script)
                except Exception:
                    logging.exception("nozzle_growth: %s", script)
        self._result(gcmd, meas)

    def _touch(self, lc, probe, x, y, samples, bed, first):
        """The probe, then the nozzle on the same spot. Returns (nozzle C,
        time, nozzle - probe)."""
        x_off, y_off = probe.get_offsets()[:2]
        probe_cmd = ("PROBE_RETRY" if self.printer.lookup_object(
            "probe_retry", None) is not None else "PROBE")
        off = on = ""
        if bed > 0.0:
            # the bed heater's switching disturbs the load cells
            off = ("SET_HEATER_TEMPERATURE HEATER=heater_bed TARGET=0\n"
                   "G4 P300\n")
            on = ("SET_HEATER_TEMPERATURE HEATER=heater_bed TARGET=%.1f"
                  % (bed,))
        self._run("G0 Z5 F900\nG0 X%.2f Y%.2f F9000\n%s SAMPLES=%d"
                  " SAMPLES_RESULT=median\nG0 Z5 F900\nG0 X%.2f Y%.2f F9000\n"
                  "G0 Z2 F900" % (x - x_off, y - y_off, probe_cmd, samples,
                                  x, y))
        probe_z = probe.last_z_result
        try:
            if first:
                # the first tap after a wipe reads off: throw it away
                self._run(off + "LOAD_CELL_PROBE SAMPLES=1")
                off = ""
            self._run("%sLOAD_CELL_PROBE SAMPLES=%d SAMPLES_RESULT=median"
                      % (off, samples))
        finally:
            if on:
                self._run(on)
        now = self.reactor.monotonic()
        temp = self._heater("extruder").get_temp(now)[0]
        return temp, now, lc.last_z_result - probe_z

    def _result(self, gcmd, meas):
        try:
            k, drift, rms, worst, err = fit_growth(meas)
        except ValueError as e:
            gcmd.respond_info("Nozzle growth: not saved, %s" % (e,))
            return
        k *= 1000.0
        msg = ("Nozzle growth: %.2f +-%.2f um per C (fit within %.0f um,"
               " drift %+.1f um/min)" % (k, err * 1000.0, worst * 1000.0,
                                         drift * 60000.0))
        if worst > self.max_error:
            gcmd.respond_info(
                "%s\n  not saved: the touches don't fit a line (limit %.0f"
                " um). Plastic on the nozzle? Clean it, or unload the"
                " filament, and measure again"
                % (msg, self.max_error * 1000.0))
        elif not K_MIN <= k <= K_MAX:
            gcmd.respond_info("%s\n  not saved: %.1f to %.1f is plausible"
                              % (msg, K_MIN, K_MAX))
        elif not gcmd.get_int("SAVE", 1):
            gcmd.respond_info("%s\n  not saved (SAVE=0)" % (msg,))
        else:
            self._save({"k": round(k, 3), "ref": self.ref,
                        "err": round(err * 1000.0, 3),
                        "t": time.strftime("%Y-%m-%d")})
            gcmd.respond_info(
                "%s\n  saved; first layers hotter than %.0f C are lifted:"
                " %s mm (a filament with a learned Z offset keeps that)"
                % (msg, self.ref, self._effect(k, self.ref)))

    desc_NOZZLE_GROWTH = ("Show the nozzle growth in use, VALUE=<um per C>"
                          " sets it, VALUE=0 forgets it")

    def cmd_NOZZLE_GROWTH(self, gcmd):
        value = gcmd.get_float("VALUE", None)
        if value is not None:
            if value and not K_MIN <= value <= K_MAX:
                raise gcmd.error("NOZZLE_GROWTH: VALUE=%g is implausible"
                                 " (%.1f to %.1f um per C, 0 = forget it)"
                                 % (value, K_MIN, K_MAX))
            self._save({"k": round(value, 3), "ref": self.ref,
                        "t": time.strftime("%Y-%m-%d")} if value else {})
        g = {"k": value, "ref": self.ref} if value else (
            self._saved() if value is None else None)
        if not g:
            gcmd.respond_info("Nozzle growth: nothing saved, first layers"
                              " are not lifted (NOZZLE_GROWTH_RUN measures"
                              " it)")
            return
        gcmd.respond_info("Nozzle growth: %.2f um per C above %.0f C: %s mm"
                          % (g["k"], g["ref"], self._effect(g["k"],
                                                            g["ref"])))


def load_config(config):
    return NozzleGrowth(config)
