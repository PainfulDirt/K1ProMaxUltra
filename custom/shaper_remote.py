# SHAPER_CALIBRATE with the calculation on the Pi.
#
# Kalico keeps the whole test in klippy's memory (~400 000 samples per axis)
# and then forks to run numpy. On the K1 (~200 MB RAM) that froze Klipper for
# 16 s, and with the heaters on it ended in a shutdown (2026-12-23). Here the
# printer only shakes: every batch of accelerometer samples goes straight to
# lidar_service.py (helper/lidar_shaper.py), which runs Kalico's own shaper
# fit. Nothing is kept or calculated on the K1.
#
#   SHAPER_CALIBRATE [AXIS=X|Y|NONE] [BELTS=1] [ON_FAIL=report] [LOCAL=1]
#       [FREQ_START= FREQ_END= ACCEL_PER_HZ= HZ_PER_SEC= MAX_SMOOTHING=]
# BELTS=1 also shakes both belts and compares them (AXIS=NONE: only them). ON_FAIL=report: a failure
# is a console message, not an error (START_PRINT goes on). LOCAL=1: Kalico's
# own calculation on the K1 (heaters off!).
#
# printer.shaper_remote.applied: the last run measured and applied everything.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import array
import base64
import errno
import json
import logging
import os
import select
import socket
import sys

SHAPERS = ("zv", "mzv", "ei", "2hump_ei", "3hump_ei")
MAX_BACKLOG = 4 * 1024 * 1024   # bytes not sent yet (~45 s of samples)


class RemoteError(Exception):
    pass


class Channel:
    """JSON lines to the service on a non-blocking socket. Every request gets
    one reply, in order; feed() never waits."""

    def __init__(self, reactor, addr):
        self.reactor = reactor
        self.out = bytearray()
        self.buf = b""
        self.waiting = 0            # replies still to come for feed()
        self.sock = None
        host, port = addr.rsplit(":", 1)
        ai = socket.getaddrinfo(host, int(port), 0, socket.SOCK_STREAM)
        af, kind, proto, _cn, sa = ai[0]
        s = self.sock = socket.socket(af, kind, proto)
        s.setblocking(False)
        err = s.connect_ex(sa)
        end = reactor.monotonic() + 5.0
        poll = select.poll()
        poll.register(s.fileno(), select.POLLOUT)
        while err in (errno.EINPROGRESS, errno.EALREADY, errno.EWOULDBLOCK,
                      errno.EINTR):
            if poll.poll(0):
                err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                break
            now = reactor.monotonic()
            if now > end:
                err = errno.ETIMEDOUT
                break
            reactor.pause(now + 0.01)
        if err:
            self.close()
            raise OSError(err, os.strerror(err))

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def _push(self):
        while self.out:
            try:
                n = self.sock.send(self.out)
            except (BlockingIOError, InterruptedError):
                return
            del self.out[:n]

    def _pull(self):
        """The replies that are here, oldest first."""
        while True:
            try:
                d = self.sock.recv(65536)
            except (BlockingIOError, InterruptedError):
                break
            if not d:
                raise OSError("connection closed")
            self.buf += d
        lines = self.buf.split(b"\n")
        self.buf = lines.pop()
        reps = []
        for line in lines:
            rep = json.loads(line.decode(errors="replace"))
            if not isinstance(rep, dict) or not rep.get("ok"):
                raise RemoteError(str(rep.get("error") if isinstance(
                    rep, dict) else rep))
            reps.append(rep)
        return reps

    def feed(self, req):
        """Queue a request and send what fits now."""
        self.out += json.dumps(req).encode() + b"\n"
        self.waiting += 1
        self._push()
        self.waiting -= len(self._pull())
        if len(self.out) > MAX_BACKLOG:
            raise RemoteError("the link is too slow for the samples")

    def call(self, req, timeout=30.0):
        """A request and its reply; earlier feed() replies are read first."""
        self.out += json.dumps(req).encode() + b"\n"
        self.waiting += 1
        end = self.reactor.monotonic() + timeout
        while True:
            self._push()
            reps = self._pull()
            self.waiting -= len(reps)
            if self.waiting <= 0 and reps:
                return reps[-1]
            now = self.reactor.monotonic()
            if now > end:
                raise OSError("timeout")
            self.reactor.pause(now + 0.02)


def rest_extruder(printer):
    """Before a longer stream: the extruder's motor off, so Kalico stops asking
    its driver every second. The accelerometer fills ~90 % of the toolhead
    board's serial link (20 of 23 kB/s) and the board drops an answer that
    does not fit: 10 lost in a row and Kalico shuts down ("Timeout on wait for
    'tmcuart_response'", 2027-01-01 after 5 min). The next extrusion switches
    the motor on again. The pause lets Kalico's last message to it through."""
    printer.lookup_object("gcode").run_script_from_command(
        "SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0\nG4 P500\nM400")


class Stream:
    """The accelerometer client of one sweep: batches to the service."""

    def __init__(self, chan, name, cmd="shaper_data"):
        self.chan = chan
        self.name = name
        self.cmd = cmd
        self.done = False
        self.error = None
        self.count = 0
        self.lost = 0

    def handle_batch(self, msg):
        # called from the reactor timer of the accelerometer: never raises
        if self.done or self.error is not None:
            return False
        try:
            data = msg["data"]
            t = array.array("d", [s[0] for s in data])
            a = array.array("f", [v for s in data for v in s[1:4]])
            self.lost = msg.get("overflows", 0)
            self.count += len(data)
            self.chan.feed({
                "cmd": self.cmd, "axis": self.name,
                "t": base64.b64encode(t.tobytes()).decode(),
                "a": base64.b64encode(a.tobytes()).decode()})
        except Exception as e:
            logging.exception("shaper_remote: sending samples")
            self.error = str(e) or type(e).__name__
            return False
        return True


class ShaperRemote:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.service = config.get("service")
        self.applied = False
        self.result = {}
        self.busy = False
        self.rt = self.printer.load_object(config, "resonance_tester")
        # Kalico's module, not importable from here: the plugins are a package
        # of their own (klippy.plugins, not klippy.extras)
        self.parse_axis = sys.modules[type(self.rt).__module__]._parse_axis
        self.gcode = self.printer.lookup_object("gcode")
        # in place of Kalico's command (LOCAL=1 still runs that one)
        self.gcode.register_command("SHAPER_CALIBRATE", None)
        self.gcode.register_command(
            "SHAPER_CALIBRATE", self.cmd_SHAPER_CALIBRATE,
            desc=self.cmd_SHAPER_CALIBRATE_help)

    def get_status(self, eventtime):
        return {"applied": self.applied, "result": dict(self.result)}

    cmd_SHAPER_CALIBRATE_help = (
        "Measure the input shaper, calculated on the Pi (BELTS=1: compare"
        " the belts too, LOCAL=1: calculate on the K1)")

    def cmd_SHAPER_CALIBRATE(self, gcmd):
        if self.busy:
            raise gcmd.error("SHAPER_CALIBRATE is already running")
        self.applied = False
        self.result = {}
        if gcmd.get_int("LOCAL", 0):
            self.rt.cmd_SHAPER_CALIBRATE(gcmd)
            self.applied = True
            return
        axis = gcmd.get("AXIS", "xy").lower()
        belts = gcmd.get_int("BELTS", 0)
        if axis == "none" and belts:
            axis = ""
        elif axis not in ("x", "y", "xy"):
            raise gcmd.error("Unsupported axis '%s'" % (axis,))
        report = gcmd.get("ON_FAIL", "").lower() == "report"
        self.busy = True
        try:
            self._calibrate(gcmd, list(axis), belts)
            self.applied = bool(axis)
        except Exception as e:
            # everything: an uncaught exception would shut Klipper down
            if not isinstance(e, (RemoteError, OSError,
                                  self.printer.command_error)):
                logging.exception("shaper_remote")
            msg = "SHAPER_CALIBRATE (calculated on the Pi, %s) failed: %s" % (
                self.service, e or type(e).__name__)
            if not report:
                raise gcmd.error(msg)
            gcmd.respond_info(msg + ". Nothing changed")
        finally:
            self.busy = False

    def _calibrate(self, gcmd, axes, belts):
        max_smoothing = gcmd.get_float(
            "MAX_SMOOTHING", self.rt.max_smoothing, minval=0.05)
        toolhead = self.printer.lookup_object("toolhead")
        self.rt._check_active_fans(gcmd)
        chan = Channel(self.reactor, self.service)
        try:
            # the Pi answers before anything moves
            chan.call({"cmd": "shaper_begin"}, 10.0)
            rest_extruder(self.printer)
            for name in axes:
                self._sweep(gcmd, chan, name, name)
            if belts:
                self._sweep(gcmd, chan, "belt_a", "1,-1")
                self._sweep(gcmd, chan, "belt_b", "1,1")
            gcmd.respond_info("Calculating on the Pi..")
            # every fit first: a failure changes nothing
            fits = {}
            for name in axes:
                scv = toolhead.get_status(
                    self.reactor.monotonic())["square_corner_velocity"]
                rep = chan.call({
                    "cmd": "shaper_fit", "axis": name, "scv": scv,
                    "max_smoothing": max_smoothing,
                    "max_freq": self.rt._get_max_calibration_freq(),
                    "accel_per_hz": self.rt.generator.get_accel_per_hz()},
                    120.0)
                if (rep["best"] not in SHAPERS
                        or not 5.0 <= float(rep["freq"]) <= 200.0):
                    raise RemoteError("odd result %s %s" % (
                        rep["best"], rep["freq"]))
                fits[name] = rep
            comp = chan.call({"cmd": "shaper_belts"}, 60.0) if belts else None
        finally:
            chan.close()
        for name in axes:
            self._apply(gcmd, name, fits[name])
        if comp is not None:
            self.result["belts"] = comp["similarity"]
            gcmd.respond_info(
                "Belts %.0f %% alike. Peaks A (1,-1): %s; B (1,1): %s" % (
                    comp["similarity"], comp["a"], comp["b"]))
        if not axes:
            return
        gcmd.respond_info(
            "The SAVE_CONFIG command will update the printer config file\n"
            "with these parameters and restart the printer.")

    def _sweep(self, gcmd, chan, name, direction):
        """One sweep like ResonanceTester._run_test, samples to the Pi."""
        rt = self.rt
        toolhead = self.printer.lookup_object("toolhead")
        axis = self.parse_axis(gcmd, direction)
        chips = [c for m, c in rt.accel_chips if axis.matches(m)]
        if not chips:
            raise RemoteError("no accelerometer for %s" % (name,))
        rt.generator.prepare_test(gcmd)
        toolhead.manual_move(rt.probe_points[0], rt.move_speed)
        toolhead.wait_moves()
        toolhead.dwell(0.500)
        gcmd.respond_info("Testing axis %s" % (name,))
        stream = Stream(chan, name)
        t0 = toolhead.get_last_move_time()
        chips[0].batch_bulk.add_client(stream.handle_batch)
        try:
            rt.executor.run_test(rt.generator.gen_test(), axis, gcmd)
            t1 = toolhead.get_last_move_time()
            toolhead.wait_moves()
            # the last batches are still on their way
            self.reactor.pause(self.reactor.monotonic() + 0.4)
        finally:
            stream.done = True
        if stream.error is not None:
            raise RemoteError(stream.error)
        rep = chan.call({"cmd": "shaper_sweep_end", "axis": name,
                         "t0": t0, "t1": t1}, 30.0)
        logging.info("shaper_remote: %s: %d samples sent, %d used, %d"
                     " overflows", name, stream.count, rep["samples"],
                     stream.lost)

    def _apply(self, gcmd, name, rep):
        for s in rep["shapers"]:
            gcmd.respond_info(
                "Fitted shaper '%s' frequency = %.1f Hz (vibrations = %.1f%%,"
                " smoothing ~= %.3f), max_accel <= %.0f mm/sec^2" % (
                    s["name"], s["freq"], s["vibrs"] * 100.0, s["smoothing"],
                    round(s["max_accel"] / 100.0) * 100.0))
        best, freq = str(rep["best"]), float(rep["freq"])
        gcmd.respond_info(
            "Recommended shaper_type_%s = %s, shaper_freq_%s = %.1f Hz" % (
                name, best, name, freq))
        if self.printer.lookup_object("input_shaper", None) is not None:
            up = name.upper()
            self.gcode.run_script_from_command(
                "SET_INPUT_SHAPER SHAPER_TYPE_%s=%s SHAPER_FREQ_%s=%.3f" % (
                    up, best, up, freq))
        cf = self.printer.lookup_object("configfile")
        cf.set("input_shaper", "shaper_type_" + name, best)
        cf.set("input_shaper", "shaper_freq_" + name, "%.1f" % (freq,))
        self.result[name] = [best, round(freq, 1)]


def load_config(config):
    return ShaperRemote(config)
