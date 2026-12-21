# Hotend guard: hotend fan rpm and MCU temperatures (FG1)
#
# Every poll_interval s this reads:
#   rpm               the tachometer of [heater_fan hotend], only while the fan
#                     is commanded on at this poll and was at the one before
#                     (one grace poll to spin up); bad below min_rpm. A fan
#                     commanded off resets the count; an rpm of None is not a
#                     reading.
#   nozzle_mcu_temp   [temperature_sensor nozzle_mcu_temp] (toolhead MCU); bad
#                     above nozzle_mcu_temp_max
#   mcu_temp          [temperature_sensor mcu_temp] (main MCU); bad above
#                     mcu_temp_max
# A good reading resets that check's count; bad_readings bad readings in a row
# trip the guard: the extruder heater is switched off at once, the console
# gets a "!!" line, and when a print is running it is paused (pause_resume,
# PAUSE, heater off again, _NOTIFY LEVEL=error when that macro exists). The
# count then starts again, but one incident trips once: a check that tripped
# trips again only after a good reading, or after the extruder was heated
# again once the print has paused and resumed (RESUME) or outside a print.
# Heated again while the print still runs (START_PRINT holds the G-code mutex
# the PAUSE waits for): the heater is switched off again at every poll. The
# sensor names are fixed; a missing fan or sensor switches its
# check off with one console line. A fan whose rpm is None at ready (no
# tachometer) starts with the fan check off (one line) and switches it on
# (one line) when it reports an rpm.
#
#   [hotend_guard]
#   min_rpm: 1000              # bad below this while the fan is on
#   bad_readings: 3            # bad readings in a row that trip
#   poll_interval: 5.0         # s between readings
#   nozzle_mcu_temp_max: 80    # C, toolhead MCU
#   mcu_temp_max: 80           # C, main MCU
#
#   HOTEND_GUARD_STATUS        readings, peaks, limits and counts
#   HOTEND_GUARD_TEST [MIN_RPM=] [NOZZLE_MCU_TEMP_MAX=] [MCU_TEMP_MAX=]
#                     [ACT=0|1] [CLEAR=1]
#       session-only limits to provoke a trip; ACT=0 only answers "Hotend
#       guard (test): would ..." instead of acting; CLEAR=1 drops them.
# Status: printer["hotend_guard"]: rpm, fan_speed, nozzle_mcu_temp, mcu_temp,
# nozzle_mcu_temp_peak, mcu_temp_peak, bad {check: count}, checks (the checks
# that are on), tripped (the last trip's text, "" when none).
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging

FAN = "heater_fan hotend"
SENSORS = (("nozzle_mcu_temp", "temperature_sensor nozzle_mcu_temp",
            "toolhead MCU"),
           ("mcu_temp", "temperature_sensor mcu_temp", "main MCU"))
CHECKS = ("rpm", "nozzle_mcu_temp", "mcu_temp")


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


class HotendGuard:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.min_rpm = config.getfloat("min_rpm", 1000.0, above=0.0)
        self.bad_readings = config.getint("bad_readings", 3, minval=1)
        self.poll_interval = config.getfloat("poll_interval", 5.0,
                                             minval=1.0)
        self.limits = {
            "nozzle_mcu_temp": config.getfloat("nozzle_mcu_temp_max", 80.0),
            "mcu_temp": config.getfloat("mcu_temp_max", 80.0)}
        self.overrides = {}      # HOTEND_GUARD_TEST, this session only
        self.act = True
        self.active = dict((c, False) for c in CHECKS)
        self.bad = dict((c, 0) for c in CHECKS)
        # a check that tripped: "off" (heater switched off) or "dry" (test
        # run); it trips again only after a good reading, or ("off") once the
        # extruder is heated again
        self.latched = dict((c, None) for c in CHECKS)
        # an "off" latch saw the print paused (its RESUME may clear it)
        self.saw_pause = dict((c, False) for c in CHECKS)
        self.readings = {"rpm": None, "fan_speed": None,
                         "nozzle_mcu_temp": None, "mcu_temp": None}
        self.peaks = {"nozzle_mcu_temp": None, "mcu_temp": None}
        self.prev_speed = 0.0
        self.tripped = ""
        self._rpm_none_logged = False
        self._rpm_pending = False    # fan without rpm at ready: maybe later
        self.printer.register_event_handler("klippy:ready", self._ready)
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command(
            "HOTEND_GUARD_STATUS", self.cmd_HOTEND_GUARD_STATUS,
            desc="Hotend guard: fan rpm, MCU temperatures, peaks and limits")
        gcode.register_command(
            "HOTEND_GUARD_TEST", self.cmd_HOTEND_GUARD_TEST,
            desc="Hotend guard limits for this session: MIN_RPM= "
                 "NOZZLE_MCU_TEMP_MAX= MCU_TEMP_MAX= ACT=0|1, CLEAR=1")

    # setup -----------------------------------------------------------------
    def _say(self, msg):
        logging.info(msg)
        try:
            self.printer.lookup_object("gcode").respond_info(msg)
        except Exception:
            logging.exception("hotend_guard: respond failed")

    def _ready(self):
        try:
            fan = self.printer.lookup_object(FAN, None)
            if fan is None:
                self._say("Hotend guard: no [%s], fan check off" % (FAN,))
            elif fan.get_status(self.reactor.monotonic()).get("rpm") is None:
                self._say("Hotend guard: [%s] reports no rpm (no "
                          "tachometer), fan check off" % (FAN,))
                self._rpm_pending = True
            else:
                self.active["rpm"] = True
            for check, name, label in SENSORS:
                if self.printer.lookup_object(name, None) is None:
                    self._say("Hotend guard: no [%s], %s check off"
                              % (name, check))
                else:
                    self.active[check] = True
        except Exception:
            logging.exception("hotend_guard: setup failed")
        self.reactor.register_timer(
            self._poll, self.reactor.monotonic() + self.poll_interval)

    # limits ----------------------------------------------------------------
    def _min_rpm(self):
        return self.overrides.get("rpm", self.min_rpm)

    def _limit(self, check):
        return self.overrides.get(check, self.limits[check])

    # polling ---------------------------------------------------------------
    def _poll(self, eventtime):
        try:
            self._check_all(eventtime)
        except Exception:
            logging.exception("hotend_guard: poll failed")
        return eventtime + self.poll_interval

    def _heater_target(self, eventtime):
        try:
            ext = self.printer.lookup_object("extruder", None)
            if ext is None:
                return None
            return ext.get_heater().get_temp(eventtime)[1]
        except Exception:
            logging.exception("hotend_guard: no extruder target")
            return None

    def _print_state(self, eventtime):
        """(print_stats state or None, paused)."""
        state = None
        try:
            ps = self.printer.lookup_object("print_stats", None)
            if ps is not None:
                state = ps.get_status(eventtime).get("state")
        except Exception:
            logging.exception("hotend_guard: no print state")
        paused = state == "paused"
        try:
            pr = self.printer.lookup_object("pause_resume", None)
            if pr is not None and pr.get_status(eventtime).get("is_paused"):
                paused = True
        except Exception:
            logging.exception("hotend_guard: no pause state")
        return state, paused

    def _unlatch(self, check):
        self.latched[check] = None
        self.saw_pause[check] = False

    def _check_all(self, eventtime):
        target = self._heater_target(eventtime)
        if any(self.latched[c] == "off" for c in CHECKS):
            state, paused = self._print_state(eventtime)
            reoff = False
            for c in CHECKS:
                if self.latched[c] != "off":
                    continue
                if paused:
                    self.saw_pause[c] = True
                    continue
                if target is None or target <= 0:
                    continue
                if state == "printing" and not self.saw_pause[c]:
                    # heated again before the pause ran: still the same
                    # incident, the heater stays off
                    reoff = True
                    continue
                # heated again after RESUME or outside a print: a new
                # incident may trip
                self._unlatch(c)
                self.bad[c] = 0
            if reoff:
                logging.warning("hotend_guard: extruder heated again before"
                                " the pause, switched off again")
                self._heater_off()
        if self._rpm_pending:
            self._rpm_appeared(eventtime)
        if self.active["rpm"]:
            self._check_fan(eventtime)
        for check, name, label in SENSORS:
            if self.active[check]:
                self._check_sensor(eventtime, check, name, label)

    def _rpm_appeared(self, eventtime):
        """A fan whose rpm was None at ready: switch the check on once it
        reports one."""
        fan = self.printer.lookup_object(FAN, None)
        if fan is not None and fan.get_status(eventtime).get("rpm") is not None:
            self._rpm_pending = False
            self.active["rpm"] = True
            self.prev_speed = 0.0
            self._say("Hotend guard: [%s] reports rpm now, fan check on"
                      % (FAN,))

    def _check_fan(self, eventtime):
        fan = self.printer.lookup_object(FAN, None)
        st = fan.get_status(eventtime) if fan is not None else {}
        speed = _num(st.get("speed")) or 0.0
        rpm = _num(st.get("rpm"))
        self.readings["fan_speed"] = speed
        self.readings["rpm"] = rpm
        prev, self.prev_speed = self.prev_speed, speed
        if speed <= 0.0:
            self.bad["rpm"] = 0
            return
        if prev <= 0.0:
            return                  # spin-up grace poll
        if rpm is None:
            if not self._rpm_none_logged:
                self._rpm_none_logged = True
                logging.info("hotend_guard: fan rpm None, not counted")
            self.bad["rpm"] = 0
            return
        limit = self._min_rpm()
        self._count(eventtime, "rpm", rpm < limit,
                    "hotend fan below %.0f rpm" % limit, "%.0f rpm" % rpm)

    def _check_sensor(self, eventtime, check, name, label):
        obj = self.printer.lookup_object(name, None)
        temp = _num(obj.get_status(eventtime).get("temperature")) \
            if obj is not None else None
        self.readings[check] = temp
        if temp is None:
            return
        peak = self.peaks[check]
        if peak is None or temp > peak:
            self.peaks[check] = temp
        limit = self._limit(check)
        self._count(eventtime, check, temp > limit,
                    "%s above %.0f C" % (label, limit), "%.1f C" % temp)

    def _count(self, eventtime, check, is_bad, what, value):
        if not is_bad:
            self.bad[check] = 0
            self._unlatch(check)
            return
        self.bad[check] += 1
        if self.bad[check] < self.bad_readings:
            return
        n, self.bad[check] = self.bad[check], 0
        if self.latched[check] is not None:
            return                  # the same incident
        self._trip(eventtime, check, what, value, n)

    # trip ------------------------------------------------------------------
    def _printing(self, eventtime):
        try:
            ps = self.printer.lookup_object("print_stats", None)
            return ps is not None and \
                ps.get_status(eventtime).get("state") == "printing"
        except Exception:
            logging.exception("hotend_guard: no print state")
            return False

    def _heater_off(self):
        try:
            ext = self.printer.lookup_object("extruder")
            ext.get_heater().set_temp(0.0)
            return True
        except Exception:
            logging.exception("hotend_guard: heater off failed")
            return False

    def _trip(self, eventtime, check, what, value, n):
        printing = self._printing(eventtime)
        gcode = self.printer.lookup_object("gcode")
        if not self.act:
            self.latched[check] = "dry"
            gcode.respond_info(
                "Hotend guard (test): would switch the extruder heater off%s:"
                " %s (%s) for %d readings" % (
                    ", pause the print" if printing else "", what, value, n))
            return
        self.latched[check] = "off"
        off = self._heater_off()
        msg = "Hotend guard: %s (%s) for %d readings: extruder heater off%s%s" \
            % (what, value, n, "" if off else " FAILED",
               ", print paused" if printing else "")
        self.tripped = msg
        logging.error(msg)
        gcode.respond_raw("!! " + msg)
        if printing:
            self.reactor.register_callback(lambda e: self._pause(msg))

    def _pause(self, msg):
        try:
            if not self._printing(self.reactor.monotonic()):
                return
            gcode = self.printer.lookup_object("gcode")
            pr = self.printer.lookup_object("pause_resume", None)
            if pr is not None:
                pr.send_pause_command()
            gcode.run_script("PAUSE")
            self._heater_off()
            if self.printer.lookup_object("gcode_macro _NOTIFY",
                                          None) is not None:
                gcode.run_script('_NOTIFY MSG="%s" LEVEL=error'
                                 % (msg.replace('"', "'"),))
        except Exception:
            logging.exception("hotend_guard: pause failed")

    # commands --------------------------------------------------------------
    def cmd_HOTEND_GUARD_STATUS(self, gcmd):
        def f(v, fmt):
            return "-" if v is None else fmt % v
        r, p = self.readings, self.peaks
        parts = []
        if self.active["rpm"]:
            parts.append("fan %s rpm (speed %s, min %.0f, bad %d)" % (
                f(r["rpm"], "%.0f"), f(r["fan_speed"], "%.2f"),
                self._min_rpm(), self.bad["rpm"]))
        else:
            parts.append("fan check off")
        for check, name, label in SENSORS:
            if self.active[check]:
                parts.append("%s %s C (peak %s, max %.0f, bad %d)" % (
                    label, f(r[check], "%.1f"), f(p[check], "%.1f"),
                    self._limit(check), self.bad[check]))
            else:
                parts.append("%s check off" % (label,))
        if self.overrides or not self.act:
            parts.append("test limits%s" % ("" if self.act else ", ACT=0"))
        if self.tripped:
            parts.append("last trip: " + self.tripped)
        gcmd.respond_info("Hotend guard: " + "; ".join(parts))

    def cmd_HOTEND_GUARD_TEST(self, gcmd):
        try:
            if gcmd.get_int("CLEAR", 0):
                self.overrides = {}
                self.act = True
                self.latched = dict((c, None) for c in CHECKS)
                self.saw_pause = dict((c, False) for c in CHECKS)
                gcmd.respond_info("Hotend guard: test limits cleared")
                return
            ov = dict(self.overrides)
            v = gcmd.get_float("MIN_RPM", None, above=0.0)
            if v is not None:
                ov["rpm"] = v
            for check in ("nozzle_mcu_temp", "mcu_temp"):
                v = gcmd.get_float(check.upper() + "_MAX", None)
                if v is not None:
                    ov[check] = v
            act = gcmd.get_int("ACT", 1 if self.act else 0, minval=0,
                               maxval=1)
        except self.printer.command_error:
            raise
        except Exception as e:
            logging.exception("hotend_guard: HOTEND_GUARD_TEST failed")
            raise gcmd.error("HOTEND_GUARD_TEST: %s" % (e,))
        self.overrides = ov
        self.act = bool(act)
        self.bad = dict((c, 0) for c in CHECKS)
        self.latched = dict((c, None) for c in CHECKS)
        self.saw_pause = dict((c, False) for c in CHECKS)
        gcmd.respond_info(
            "Hotend guard (test): min %.0f rpm, toolhead MCU max %.0f C, main"
            " MCU max %.0f C, %s, until CLEAR=1 or a restart" % (
                self._min_rpm(), self._limit("nozzle_mcu_temp"),
                self._limit("mcu_temp"),
                "acting" if self.act else "dry run (ACT=0)"))

    # status ----------------------------------------------------------------
    def get_status(self, eventtime):
        return {"rpm": self.readings["rpm"],
                "fan_speed": self.readings["fan_speed"],
                "nozzle_mcu_temp": self.readings["nozzle_mcu_temp"],
                "mcu_temp": self.readings["mcu_temp"],
                "nozzle_mcu_temp_peak": self.peaks["nozzle_mcu_temp"],
                "mcu_temp_peak": self.peaks["mcu_temp"],
                "bad": dict(self.bad),
                "checks": [c for c in CHECKS if self.active[c]],
                "tripped": self.tripped}


def load_config(config):
    return HotendGuard(config)
