# klipper-phase-correction with its number crunching on the Pi.
#
# The plugin (github.com/tetsu97/klipper-phase-correction) stays as released;
# this one hooks into it: after every measuring stroke the samples go to
# lidar_service.py (helper/lidar_phase.py), which runs the plugin's OWN lock-in
# and spectrum code (a copy of the same files, checked by their hash) and sends
# the few resulting numbers back. The PNG graphs are drawn there too (the K1's
# matplotlib is too old for them). Moves, step positions and the small fits
# between strokes stay in Klipper.
#
# Without the Pi, or with another plugin version there, a stroke is calculated
# on the K1 as before (one console note).
#
# A finished PHASE_CORRECTION_CALIBRATE marks its maintenance item done.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import base64
import hashlib
import importlib
import json
import logging
import os
import socket
import sys
import threading

from . import shaper_remote

LINE_MAX = 4000000        # the service refuses lines over 4 MB
FILES = ("measure.py", "verify.py", "report.py", "metrics.py")
PLOT_TIMEOUT = 180.0


def plugin_id(folder):
    """The hash of the plugin files that run on the Pi."""
    h = hashlib.sha256()
    for n in FILES:
        with open(os.path.join(folder, n), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def pack(a, kind):
    return base64.b64encode(a.astype(kind).tobytes()).decode()


class PhaseRemote:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.service = config.get("service")
        self.item = config.get("maintenance_item", "phase")
        self.chan = None
        self.local = None          # why this run calculates on the K1
        self.strokes = [0, 0]      # calculated on the Pi, on the K1
        self.patched = False
        self.inner = False
        self.pc = self.printer.load_object(config, "phase_correction")
        self.pkg = type(self.pc).__module__
        self.id = plugin_id(os.path.dirname(os.path.realpath(
            sys.modules[self.pkg].__file__)))
        self.measure_orig = self.pc._measure
        self.pc._measure = self._measure
        self._patch_plots(importlib.import_module(self.pkg + ".plots"))

    def get_status(self, eventtime):
        return {"on_pi": self.strokes[0], "on_k1": self.strokes[1],
                "local_reason": self.local}

    # ------------------------------------------------------- measurements
    def _measure(self, gcmd, module, cls):
        self._patch_measure()
        self.local = None
        self.strokes = [0, 0]
        try:
            self.chan = shaper_remote.Channel(self.reactor, self.service)
            self.chan.call({"cmd": "phase_begin", "id": self.id}, 15.0)
        except Exception as e:
            self._go_local(gcmd, e)
        try:
            self.measure_orig(gcmd, module, cls)
        finally:
            if self.chan is not None:
                self.chan.close()
                self.chan = None
        gcmd.respond_info("Phase correction: %d strokes calculated on the Pi,"
                          " %d on the K1" % tuple(self.strokes))
        if cls in ("Calibration", "JointCalibration") and \
                not gcmd.get("STEPPER", None):
            self._done()

    def _done(self):
        try:
            self.printer.lookup_object("gcode").run_script_from_command(
                "MAINTENANCE_DONE ITEM=%s" % (self.item,))
        except Exception:
            logging.exception("phase_remote: maintenance")

    def _go_local(self, gcmd, why):
        if self.chan is not None:
            self.chan.close()
            self.chan = None
        self.local = str(why) or type(why).__name__
        logging.info("phase_remote: calculating on the K1: %s", self.local)
        if gcmd is not None:
            gcmd.respond_info("Phase correction: the Pi can't calculate (%s),"
                              " the K1 does it itself" % (self.local,))

    def _patch_measure(self):
        """The heavy methods of the measuring classes (loaded on demand by
        the plugin, so they are patched at the first measurement)."""
        if self.patched:
            return
        me = importlib.import_module(self.pkg + ".measure")
        ve = importlib.import_module(self.pkg + ".verify")
        R, V, my = me.Runner, ve.Verification, self
        lockin, lockin3, log_run = R.lockin, R.lockin3, R.log_run
        spectrum = V.disp_spectrum

        def remote_lockin(run, m, cap, v, hs, axes=False):
            r = None if my.inner else my._stroke(run, m, cap, v, hs, axes,
                                                 None)
            return r if r is not None else lockin(run, m, cap, v, hs,
                                                  axes=axes)

        def remote_lockin3(run, m, cap, v, hs, axes=False, per_axis=False):
            r = my._stroke(run, m, cap, v, hs, axes, bool(per_axis))
            if r is not None:
                return r
            my.inner = True        # its own call of lockin stays here too
            try:
                return lockin3(run, m, cap, v, hs, axes=axes,
                               per_axis=per_axis)
            finally:
                my.inner = False

        def remote_log_run(run, m, v, sgn, cap, idx, cs, nz, kind=None,
                           **extra):
            rep = getattr(cap, "on_pi", None)
            if rep is None:
                return log_run(run, m, v, sgn, cap, idx, cs, nz, kind=kind,
                               **extra)
            # the plugin's own entry from a 4-sample stand-in, then the
            # numbers of the whole stroke
            np = me.np
            t = cap.t
            small = me.CaptureData(
                np.array([t[0], t[idx[0]], t[idx[-1]], t[-1]]), np.zeros(4),
                np.zeros(4), np.zeros(4))
            small.fs, small.xyz = cap.fs, np.zeros((4, 3))
            log_run(run, m, v, sgn, small, np.array([1, 2]), cs, nz,
                    kind=kind, **extra)
            run.run_log[-1].update(z3=rep["z3"], samples=int(len(idx)))

        def remote_spectrum(cap, idx):
            rep = getattr(cap, "on_pi", None)
            if rep is None or "f" not in rep:
                return spectrum(cap, idx)
            np = me.np
            return tuple(np.frombuffer(base64.b64decode(rep[k]), "<f8")
                         for k in ("f", "disp"))

        R.lockin, R.lockin3, R.log_run = (
            remote_lockin, remote_lockin3, remote_log_run)
        V.disp_spectrum = staticmethod(remote_spectrum)
        self.me = me
        self.patched = True

    def _stroke(self, run, m, cap, v, hs, axes, per_axis):
        """One stroke on the Pi -> what lockin (per_axis None) or lockin3
        returns; None: calculate it here."""
        cap.on_pi = None
        if self.chan is None:
            self.strokes[1] += 1
            return None
        np = self.me.np
        try:
            req = {"cmd": "phase_stroke", "v": v, "hs": list(hs),
                   "axes": bool(axes), "per_axis": per_axis,
                   "all_hs": list(run.pc.harmonics),
                   "spectrum": hasattr(run, "disp_spectrum"),
                   "u": [float(x) for x in m.u], "period": m.period,
                   "fs": m.fs, "n": len(cap.t),
                   "t": pack(cap.t, "<f8"), "theta": pack(cap.theta, "<f8"),
                   "pos": pack(cap.pos, "<f8"), "xyz": pack(cap.xyz, "<f4")}
            if len(req["t"]) * 4.6 > LINE_MAX:
                raise ValueError("stroke too long")
            rep = self.chan.call(req, 30.0)
            idx = np.concatenate([np.arange(a, b) for a, b in rep["idx"]])
            zs = {}
            for h, z in zip(hs, rep["z"]):
                c = np.array([complex(*p) for p in z])
                zs[h] = c[0] if per_axis is None else c
            nz = np.array(rep["noise"]) if per_axis else float(rep["noise"])
        except shaper_remote.RemoteError as e:
            # e.g. "cruise too short": the plugin's own code decides here
            logging.info("phase_remote: stroke on the K1: %s", e)
            self.chan.waiting = 0
            self.strokes[1] += 1
            return None
        except Exception as e:
            if not isinstance(e, OSError):
                logging.exception("phase_remote")
            self._go_local(run.gcmd, e)
            self.strokes[1] += 1
            return None
        # what lockin() does besides the numbers
        gap = rep.get("gap")
        warned = run.__dict__.setdefault("_gap_warned", set())
        if gap and m.name not in warned:
            warned.add(m.name)
            run.info(run._warn(
                "%s: accelerometer [%s] dropped data during a stroke (first"
                " at %g mm/s: %.1f ms gap) - check its wiring / bus load" % (
                    m.label, m.chip_name, v, 1000.0 * gap)))
        cap.cs_scale = run.current_scale(m, v, cap, idx)
        if axes and rep.get("axes_pt"):
            run.axes.setdefault(m.name, []).append(rep["axes_pt"])
        cap.on_pi = rep
        self.strokes[0] += 1
        return zs, nz, idx

    # -------------------------------------------------------------- graphs
    def _patch_plots(self, plots):
        state = {"drawing": set()}
        spawn_status = plots.status

        def spawn(paths, theme=None):
            todo = [p for p in paths
                    if os.path.basename(p) not in state["drawing"]]
            if todo:
                state["drawing"].update(os.path.basename(p) for p in todo)
                threading.Thread(
                    target=self._draw, name="phase_plot", daemon=True,
                    args=(plots, state, todo, theme or plots.THEME)).start()
            return True

        def status():
            return dict(spawn_status(), matplotlib=True, why=None,
                        drawing=sorted(state["drawing"]))
        plots._spawn = spawn
        plots.matplotlib_status = lambda refresh=False: (True, None)
        plots.status = status

    def _draw(self, plots, state, paths, theme):
        """In a thread that only waits for the Pi: JSON there, PNG back."""
        host, port = self.service.rsplit(":", 1)
        for p in paths:
            try:
                with open(p, "rb") as f:
                    data = f.read()
                req = json.dumps({
                    "cmd": "phase_plot", "id": self.id, "theme": theme,
                    "report": os.path.basename(p),
                    "data": base64.b64encode(data).decode()}).encode()
                s = socket.create_connection((host, int(port)), 10.0)
                try:
                    s.settimeout(PLOT_TIMEOUT)
                    s.sendall(req + b"\n")
                    with s.makefile("rb") as r:
                        rep = json.loads(r.readline().decode())
                finally:
                    s.close()
                if not rep.get("ok"):
                    raise ValueError(rep.get("error"))
                out = os.path.splitext(p)[0] + ".png"
                with open(out + ".tmp", "wb") as f:
                    f.write(base64.b64decode(rep["png"]))
                os.replace(out + ".tmp", out)
                plots._last["error"] = None
            except Exception as e:
                logging.info("phase_remote: no graph of %s: %s", p, e)
                plots._last["error"] = "the Pi drew no graph: %s" % (e,)
            finally:
                state["drawing"].discard(os.path.basename(p))


def load_config(config):
    return PhaseRemote(config)
