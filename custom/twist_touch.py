# Axis twist calibration with the load cells instead of the paper test
#
# At spots along X, the Microprobe measures the bed and the nozzle touches the
# same spot with the load cells. The difference between the two varies along
# X by the carriage twist; that variation becomes [axis_twist_compensation].
# The compensation is for the Microprobe only: it is kept off the load cell
# touches (see _connect).
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# Works on Pellcorp's Kalico aug2026 and nov2026. nov2026 differs: the load
# cell probe has no LOAD_CELL_PROBE command of its own any more (only PROBE
# PROBE=load_cell_probe; _connect registers LOAD_CELL_PROBE so the macros keep
# working), axis_twist_compensation is a mesh per probe (and leaves the load
# cell alone by itself), and probes live in probe_list.
# Both use private Kalico APIs: api_problems() checks they are still there.
# If not, the error is logged at connect, printed once at ready and shown in
# the status (api_error); the aug2026 patch is skipped and
# AXIS_TWIST_TOUCH_CALIBRATE refuses to run, but Klipper keeps running.
#
# A run is rejected when a spot's passes disagree by more than max_pass_diff,
# after taking out the drift: both in the fit of all spots, and with that
# spot left out of the fit (an error at an end spot is otherwise mostly
# absorbed by the drift). Probe touches use PROBE_RETRY when it is loaded.
# When measuring fails, the nozzle is lifted, the compensation restored and
# the command raises (ON_FAIL=report: only a message, as START_PRINT wants).
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import importlib
import logging


def load_cell_probe(printer):
    """The load cell's probe object (last_z_result, cmd_PROBE) or None."""
    lcp = printer.lookup_object("load_cell_probe", None)
    if lcp is None:
        return None
    get = getattr(lcp, "get_printer_probe", None)
    if get is not None:                                     # aug2026
        return get()
    pl = printer.lookup_object("probe_list", None)          # nov2026
    return pl.get_probe("load_cell_probe") if pl is not None else None


class _LegacyTwist:
    """aug2026: one X table (z_compensations) inside the module."""

    def __init__(self, atc):
        self.atc = atc

    def calibrate_spots(self):
        a = self.atc
        return a.calibrate_start_x, a.calibrate_end_x, a.calibrate_y

    def current(self):
        return list(self.atc.z_compensations)

    def save(self):
        a = self.atc
        return (list(a.z_compensations), a.compensation_start_x,
                a.compensation_end_x)

    def restore(self, st):
        a = self.atc
        a.z_compensations, a.compensation_start_x, a.compensation_end_x = st

    def clear(self):
        self.atc.clear_compensations("X")

    def apply(self, comp, start, end, error):
        a = self.atc
        a.z_compensations = comp
        a.compensation_start_x = start
        a.compensation_end_x = end


class _LegacyValues:
    """Just enough of a config section for nov2026's _import_legacy_mesh."""

    def __init__(self, printer, error, values):
        self.printer, self.error, self.values = printer, error, values

    def get_printer(self):
        return self.printer

    def getlists(self, option, default=None, parser=float, **kw):
        v = self.values.get(option)
        return default if v is None else [parser(x) for x in v]

    def getfloat(self, option, default=None, **kw):
        return self.values.get(option, default)


class _MeshTwist:
    """nov2026: a compensation mesh per probe; the X table of the
    [axis_twist_compensation] section (z_compensations) is still read and
    turned into the default probe's mesh at start, as long as that probe has
    no mesh of its own saved. The table is applied the same way here."""

    def __init__(self, printer, atc, last):
        self.printer, self.atc = printer, atc
        self.probe = printer.lookup_object("probe_list").get_default_probe()
        self.last = last
        self.module = importlib.import_module(type(atc).__module__)

    def calibrate_spots(self):
        c = self.atc.config
        return (c.getfloat("calibrate_start_x"), c.getfloat("calibrate_end_x"),
                c.getfloat("calibrate_y"))

    def current(self):
        if self.last is not None:
            return list(self.last)
        return self.atc.config.getlists("z_compensations", [], parser=float)

    def _comp(self):
        return self.atc.get_compensation(self.probe)

    def save(self):
        c = self._comp()
        return c.mesh if c is not None else None

    def restore(self, st):
        c = self._comp()
        if c is not None:
            c.mesh = st

    def clear(self):
        c = self._comp()
        if c is not None:
            c.mesh = None

    def apply(self, comp, start, end, error):
        mesh = self.module._import_legacy_mesh(_LegacyValues(
            self.printer, error, {"z_compensations": comp,
                                  "compensation_start_x": start,
                                  "compensation_end_x": end}), self.probe)
        c = self._comp()
        if c is None:
            c = self.atc._create_compensation(self.probe, error)
        c.mesh = mesh


def _solve(a, b):
    """Solve a x = b (small dense system, Gauss-Jordan with pivoting)."""
    n = len(b)
    m = [list(row) + [v] for row, v in zip(a, b)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            raise ValueError("singular")
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [m[i][n] / m[i][i] for i in range(n)]


def fit_twist(meas, n_spots, n_passes):
    """meas: (spot, pass, time, probe - nozzle) per measurement.

    The run starts right after heating, on a bed that may still be settling,
    so probe - nozzle drifts while it runs. Fit it as spot value + an offset
    per pass + one linear drift in time (the passes alternate direction, which
    keeps the drift apart from the spots). Returns (spot values, pass offsets,
    drift per second, residuals per spot)."""
    t0 = meas[0][2]
    nu = n_spots + (n_passes - 1) + (1 if n_passes > 1 else 0)
    rows, vals = [], []
    for spot, p, t, d in meas:
        row = [0.0] * nu
        row[spot] = 1.0
        if n_passes > 1:
            if p:
                row[n_spots + p - 1] = 1.0
            row[-1] = t - t0
        rows.append(row)
        vals.append(d)
    ata = [[sum(r[i] * r[j] for r in rows) for j in range(nu)] for i in range(nu)]
    atb = [sum(r[i] * v for r, v in zip(rows, vals)) for i in range(nu)]
    x = _solve(ata, atb)
    offsets = [0.0] + x[n_spots:n_spots + n_passes - 1]
    drift = x[-1] if n_passes > 1 else 0.0
    res = [[] for _ in range(n_spots)]
    for (spot, p, t, d), row in zip(meas, rows):
        res[spot].append(d - sum(a * b for a, b in zip(row, x)))
    return x[:n_spots], offsets, drift, res


def pass_disagreement(meas, n_spots, n_passes):
    """How far each spot's passes disagree, leave one spot out: fit_twist on
    all the other spots, then correct this spot's own values with that fit's
    pass offsets and drift (v = d - offset[pass] - drift * (t - t_first));
    its disagreement is max(v) - min(v). meas as for fit_twist. Raises
    ValueError with fewer than 3 spots (or when a fit can't be solved)."""
    if n_spots < 3:
        raise ValueError("need at least 3 spots")
    out = []
    for i in range(n_spots):
        rest = [(s if s < i else s - 1, p, t, d)
                for s, p, t, d in meas if s != i]
        if not rest:
            raise ValueError("no measurements")
        offsets, drift = fit_twist(rest, n_spots - 1, n_passes)[1:3]
        t_first = rest[0][2]
        v = [d - offsets[p] - drift * (t - t_first)
             for s, p, t, d in meas if s == i]
        out.append(max(v) - min(v) if v else 0.0)
    return out


def _module_of(obj):
    try:
        return importlib.import_module(type(obj).__module__)
    except Exception:
        return None


def api_problems(printer):
    """The private Kalico APIs this plugin relies on that are missing, as
    readable names; [] when all are there. Only looks the attributes up,
    never calls them (except the accessors that lead to them:
    get_printer_probe and probe_list.get_probe)."""
    problems = []
    atc = printer.lookup_object("axis_twist_compensation", None)
    pl = printer.lookup_object("probe_list", None)
    if pl is None:                                          # aug2026
        lcp = printer.lookup_object("load_cell_probe", None)
        if lcp is not None:
            if not hasattr(lcp, "get_printer_probe"):
                problems.append("load_cell_probe.get_printer_probe")
            elif not hasattr(lcp.get_printer_probe(), "_probe"):
                problems.append("load cell probe._probe")
        if atc is not None and not hasattr(atc, "get_z_compensation_value"):
            problems.append("axis_twist_compensation.get_z_compensation_value")
        return problems
    if not hasattr(pl, "get_default_probe"):                # nov2026
        problems.append("probe_list.get_default_probe")
    if atc is not None:
        for name in ("get_compensation", "_create_compensation", "config"):
            if not hasattr(atc, name):
                problems.append("axis_twist_compensation.%s" % (name,))
        module = _module_of(atc)
        if module is None or not hasattr(module, "_import_legacy_mesh"):
            problems.append("axis_twist_compensation module"
                            "._import_legacy_mesh")
    if not hasattr(pl, "get_probe"):
        problems.append("probe_list.get_probe")
    else:
        lc = pl.get_probe("load_cell_probe")
        if lc is not None and not hasattr(lc, "cmd_PROBE"):
            problems.append("load cell probe.cmd_PROBE")
    return problems


class TwistTouch:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.passes = config.getint("passes", 2, minval=1)
        self.samples = config.getint("samples", 3, minval=1)
        self.points = config.getint("points", 7, minval=3)
        # a spot whose passes disagree by more than this makes the run invalid
        # (after taking out the drift, see fit_twist)
        self.max_pass_diff = config.getfloat("max_pass_diff", 0.04, above=0.0)
        # whether the last run was applied (_CALIB_TWIST_DONE reads it)
        self.applied = False
        # never apply a result this far from the current values
        self.max_change = config.getfloat("max_change", 0.1, above=0.0)
        # nov2026: the table applied in this session (the config still holds
        # the one from the start)
        self.last_table = None
        # the Kalico APIs found missing at connect ("" when fine)
        self.api_error = ""
        self.gcode = self.printer.lookup_object("gcode")
        self.printer.register_event_handler("klippy:connect", self._connect)
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.gcode.register_command(
            "AXIS_TWIST_TOUCH_CALIBRATE",
            self.cmd_AXIS_TWIST_TOUCH_CALIBRATE,
            desc=self.cmd_AXIS_TWIST_TOUCH_CALIBRATE_help,
        )

    def _ready(self):
        if self.api_error:
            self.gcode.respond_info(
                "twist_touch: Kalico API changed: %s" % (self.api_error,))

    def _connect(self):
        problems = api_problems(self.printer)
        self.api_error = "; ".join(problems)
        if problems:
            logging.error("twist_touch: Kalico API changed: %s",
                          self.api_error)
        if self.printer.lookup_object("probe_list", None) is not None:
            self._connect_nov2026()
            return
        # Pellcorp's probe.py adds the axis twist compensation to every probe
        # result, the load cell touch included. The compensation corrects the
        # Microprobe against the nozzle; on the nozzle's own touch it would
        # shift True Zero by the compensation at the touch X. Take it out.
        atc = self.printer.lookup_object("axis_twist_compensation", None)
        lcp = self.printer.lookup_object("load_cell_probe", None)
        if atc is None or lcp is None:
            return
        if problems:
            # patching a changed API could break every probe: leave it
            return
        pp = lcp.get_printer_probe()
        toolhead = self.printer.lookup_object("toolhead")
        orig = pp._probe

        def _probe(speed, gcmd):
            # same position probe.py looks the compensation up with
            pos = toolhead.get_position()
            epos, is_good = orig(speed, gcmd)
            epos = list(epos)
            epos[2] -= atc.get_z_compensation_value(pos)
            return epos, is_good

        pp._probe = _probe

    def _connect_nov2026(self):
        # The compensation is per probe here: the load cell gets none, so no
        # patch. Its LOAD_CELL_PROBE command is gone (PROBE PROBE=
        # load_cell_probe instead, which aug2026 would ignore and probe with
        # the Microprobe): give the macros their command back.
        pp = load_cell_probe(self.printer)
        if pp is None or "LOAD_CELL_PROBE" in self.gcode.ready_gcode_handlers:
            return
        if not hasattr(pp, "cmd_PROBE"):
            return
        self.gcode.register_command(
            "LOAD_CELL_PROBE", pp.cmd_PROBE,
            desc="Probe with the load cells (PROBE PROBE=load_cell_probe)")

    def _twist(self, atc):
        if hasattr(atc, "z_compensations"):
            return _LegacyTwist(atc)
        return _MeshTwist(self.printer, atc, self.last_table)

    def _run(self, script):
        self.gcode.run_script_from_command(script)

    def get_status(self, eventtime):
        return {"applied": self.applied, "api_error": self.api_error}

    cmd_AXIS_TWIST_TOUCH_CALIBRATE_help = (
        "Measure axis twist with the load cells (nozzle) against the probe"
        " and the LiDAR (LIDAR=0: probe only; ON_FAIL=report: a failed"
        " measurement is only a message)"
    )

    def cmd_AXIS_TWIST_TOUCH_CALIBRATE(self, gcmd):
        try:
            self._calibrate(gcmd)
        except self.printer.command_error:
            raise
        except Exception as e:
            # whatever was measured is restored before it gets here
            logging.exception("twist_touch: AXIS_TWIST_TOUCH_CALIBRATE")
            raise gcmd.error("Axis twist: internal error: %s" % (e,))

    def _calibrate(self, gcmd):
        on_fail = gcmd.get("ON_FAIL", "raise").strip().lower()
        if on_fail not in ("raise", "report"):
            raise gcmd.error(
                "AXIS_TWIST_TOUCH_CALIBRATE: ON_FAIL=raise or ON_FAIL=report")
        atc = self.printer.lookup_object("axis_twist_compensation", None)
        if atc is None:
            raise gcmd.error("AXIS_TWIST_TOUCH_CALIBRATE: no [axis_twist_compensation]")
        probe = self.printer.lookup_object("probe")
        lc = load_cell_probe(self.printer)
        if lc is None:
            raise gcmd.error("AXIS_TWIST_TOUCH_CALIBRATE: no load cell probe")
        problems = api_problems(self.printer)
        if problems:
            self.api_error = "; ".join(problems)
            raise gcmd.error("AXIS_TWIST_TOUCH_CALIBRATE: Kalico API changed:"
                             " %s" % (self.api_error,))
        tw = self._twist(atc)
        probe_cmd = ("PROBE_RETRY" if self.printer.lookup_object(
            "probe_retry", None) is not None else "PROBE")
        x_off, y_off = probe.get_offsets()[:2]
        x0, x1, y = tw.calibrate_spots()
        n = self.points
        xs = [x0 + (x1 - x0) * i / (n - 1) for i in range(n)]
        samples = gcmd.get_int("SAMPLES", self.samples, minval=1)
        reactor = self.printer.get_reactor()
        self.applied = False
        # the LiDAR (21mm in front, 36mm left of the nozzle) tips with the
        # toolhead too, the other way round than the probe behind it: read it
        # at the same nozzle touches. Its spots are the probe's it can reach,
        # plus the end of its reach (its mesh goes that far)
        lidar = self.printer.lookup_object("lidar", None)
        if not gcmd.get_int("LIDAR", 1) or lidar is None or not lidar.service:
            lidar = None
        lxs = []
        if lidar is not None:
            lxs = [x for x in xs if lidar.twist_reach(x, y)]
            # the end of its reach, skew correction included (it shifts X
            # along Y; without it the end spot fell out and the table
            # stopped at X243)
            end = round(lidar._reach_x(y - 1.0, y + 1.0, lidar.scan_z)[1], 1)
            if (not lxs or end > lxs[-1] + 10.0) and lidar.twist_reach(end, y):
                lxs.append(end)
            if len(lxs) < 3:
                gcmd.respond_info("Axis twist: the LiDAR can't reach enough"
                                  " spots, probe only")
                lidar, lxs = None, []
        # stops along X: (x, probe spot index or None, LiDAR spot or None)
        stops = sorted(set(xs) | set(lxs))
        stops = [(x, xs.index(x) if x in xs else None,
                  lxs.index(x) if x in lxs else None) for x in stops]
        gcode_move = self.printer.lookup_object("gcode_move")
        z_off = gcode_move.get_status(reactor.monotonic())["homing_origin"][2]
        bed_mesh = self.printer.lookup_object("bed_mesh", None)
        mesh = bed_mesh.get_mesh() if bed_mesh is not None else None

        old_table = tw.current()
        old = tw.save()

        def restore(msg):
            tw.restore(old)
            gcmd.respond_info(
                "Axis twist: %s, keeping the current compensation" % (msg,)
            )

        # measure without any compensation applied
        tw.clear()
        gcmd.respond_info(
            "Axis twist: %d spots X%.0f-X%.0f at Y%.0f, %d passes%s"
            % (n, x0, x1, y, self.passes,
               ", LiDAR at %d spots up to X%.0f" % (len(lxs), lxs[-1])
               if lidar else "")
        )
        meas = []   # (spot, pass, time, probe - nozzle)
        lmeas = []  # (LiDAR spot, pass, time, LiDAR - nozzle)
        dists = []  # LiDAR distance with the nozzle on the bed
        try:
            # the LiDAR reads in the toolhead frame: no mesh on top
            if bed_mesh is not None:
                bed_mesh.set_mesh(None)
            self._run("G90\nG0 Z5 F900")
            # the first nozzle tap after a wipe reads off, throw it away
            self._run(
                "G0 X%.2f Y%.2f F9000\nG0 Z2 F900\nLOAD_CELL_PROBE SAMPLES=1\nG0 Z5 F900"
                % (xs[0], y)
            )
            for p in range(self.passes):
                for x, i, j in (stops if p % 2 == 0 else stops[::-1]):
                    if i is not None:
                        self._run(
                            "G0 Z5 F900\nG0 X%.2f Y%.2f F9000\n"
                            "%s SAMPLES=%d SAMPLES_RESULT=median"
                            % (x - x_off, y - y_off, probe_cmd, samples)
                        )
                        probe_z = probe.last_z_result
                    self._run(
                        "G0 Z5 F900\nG0 X%.2f Y%.2f F9000\nG0 Z2 F900\n"
                        "LOAD_CELL_PROBE SAMPLES=%d SAMPLES_RESULT=median"
                        % (x, y, samples)
                    )
                    nz = lc.last_z_result
                    if i is not None:
                        meas.append((i, p, reactor.monotonic(), probe_z - nz))
                    if j is not None:
                        h = lidar.twist_reading(x, y)
                        lmeas.append((j, p, reactor.monotonic(), h - nz))
                        dists.append(-h - (lidar.scan_z + z_off - nz))
                self._run("G0 Z5 F900")
        except Exception as e:
            # off the bed first; a failing lift must not hide the error
            try:
                self._run("G0 Z5 F900")
            except Exception:
                pass
            if not isinstance(e, self.printer.command_error):
                restore("measuring failed")
                raise   # internal error: logged and raised by the caller
            restore("measuring failed (%s)" % (e,))
            if on_fail == "raise":
                raise gcmd.error("Axis twist: measuring failed (%s)" % (e,))
            return
        finally:
            if bed_mesh is not None:
                bed_mesh.set_mesh(mesh)
        # a failing LiDAR save must not keep the probe result from being
        # applied (nor leave the compensation cleared): report it at the end
        lidar_err = None
        if lidar is not None:
            try:
                self._lidar_result(gcmd, lidar, lmeas, lxs, y, dists)
            except Exception as e:
                if not isinstance(e, self.printer.command_error):
                    logging.exception("twist_touch: LiDAR twist result")
                lidar_err = e
        try:
            self._probe_result(gcmd, tw, meas, n, xs, x0, x1, x_off,
                               old_table, restore)
        except Exception:
            if not self.applied:
                restore("applying the result failed")
            raise
        if lidar_err is not None:
            raise gcmd.error("LiDAR twist: not saved (%s)" % (lidar_err,))

    def _probe_result(self, gcmd, tw, meas, n, xs, x0, x1, x_off, old_table,
                      restore):
        try:
            means, offsets, drift, res = fit_twist(meas, n, self.passes)
            loo = (pass_disagreement(meas, n, self.passes)
                   if self.passes > 1 else None)
        except ValueError:
            restore("could not separate the drift from the twist")
            return
        spreads = [max(r) - min(r) for r in res]
        spread = max(spreads)
        gcmd.respond_info(
            "Axis twist: pass offsets %s, drift %+.4fmm/min"
            % (", ".join("%+.3f" % o for o in offsets), drift * 60.0)
        )
        bad = self._disagree(loo, spreads, xs)
        if bad:
            restore(bad)
            return
        avg = sum(means) / len(means)
        comp = [avg - m for m in means]
        if len(old_table) == len(comp):
            change = max(abs(a - b) for a, b in zip(comp, old_table))
            if change > self.max_change:
                restore("result differs %.3fmm from the current values" % (change,))
                return
        # Klipper looks the value up by the nozzle X at the moment it probes,
        # which is the spot minus the probe x_offset
        start, end = x0 - x_off, x1 - x_off
        tw.apply(comp, start, end, gcmd.error)
        self.last_table = list(comp)
        configfile = self.printer.lookup_object("configfile")
        section = "axis_twist_compensation"
        configfile.set(section, "z_compensations", ", ".join("%.6f" % c for c in comp))
        configfile.set(section, "compensation_start_x", "%.1f" % start)
        configfile.set(section, "compensation_end_x", "%.1f" % end)
        self.applied = True
        gcmd.respond_info(
            "Axis twist: %s (probe-nozzle offset %.3f, pass spread %.3f). "
            "In use now, saved by the next SAVE_CONFIG"
            % (", ".join("%+.3f" % c for c in comp), avg, spread)
        )

    def _disagree(self, loo, spreads, xs):
        """None, or why the passes disagree too much: the worst spot, by
        both the leave-one-out value (loo) and the residual spread of the
        fit of all spots."""
        if self.passes <= 1 or loo is None:
            return None
        worst = max(range(len(spreads)),
                    key=lambda i: max(loo[i], spreads[i]))
        if max(loo[worst], spreads[worst]) <= self.max_pass_diff:
            return None
        return ("passes disagree at X%.0f: %.3fmm with that spot left out of"
                " the fit, %.3fmm in it (limit %.3f, drift taken out)"
                % (xs[worst], loo[worst], spreads[worst], self.max_pass_diff))

    def _lidar_result(self, gcmd, lidar, lmeas, lxs, y, dists):
        # same fit and pass check as the probe; saved on its own, whatever
        # the probe's result is
        try:
            means, offsets, drift, res = fit_twist(lmeas, len(lxs), self.passes)
            loo = (pass_disagreement(lmeas, len(lxs), self.passes)
                   if self.passes > 1 else None)
        except ValueError:
            gcmd.respond_info("LiDAR twist: could not separate the drift, not"
                              " saved")
            return
        spreads = [max(r) - min(r) for r in res]
        spread = max(spreads)
        avg = sum(means) / len(means)
        comp = [round(m - avg, 5) for m in means]
        gcmd.respond_info(
            "LiDAR twist (LiDAR - nozzle, um): %s; pass spread %.3fmm"
            % (", ".join("X%.0f %+.0f" % (x, c * 1000.0)
                         for x, c in zip(lxs, comp)), spread))
        bad = self._disagree(loo, spreads, lxs)
        if bad:
            gcmd.respond_info("LiDAR twist: %s, not saved" % (bad,))
            return
        lidar.twist_save(gcmd, lxs, comp, y, lidar.scan_z, spread, dists)


def load_config(config):
    return TwistTouch(config)
