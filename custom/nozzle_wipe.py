# Nozzle cleaning on the rear edge of the bed, without wipe pads
#
# Creality's NOZZLE_CLEAR (prtouch_v2_wrapper.py, clear_nozzle(), K1 source
# on GitHub) plus what the old macro wipe did well:
#   1. a random start along the strip every time, so the residue of earlier
#      wipes isn't wiped into the nozzle again (stock). Everything, peel and
#      flick included, stays inside the strip: the probe 20.3mm behind the
#      nozzle and the keep-out zones leave no other room at the back
#   2. the bed height measured with the load cells at both ends of the wipe,
#      with the bed mesh off, so the press depth is relative to the real
#      surface (stock)
#   3. hover just above the start while heating to the filament's print
#      temperature: the ooze lands on the PEI and anchors there (stock)
#   4. hot drag down into the PEI, then scrub passes on fresh lines next to
#      it (the old macro)
#   5. lift 0.2mm and push out a small blob, then press back down into the
#      PEI: the blob bonds to the plate and wraps around the tip
#   6. short retract while still hot (no extruder moves below
#      min_extrude_temp): the melt inside lets go of the blob, and the nozzle
#      doesn't keep oozing afterwards
#   7. fan on, cool down pressed: the blob sets on the PEI around the tip,
#      with the residue in it (stock cools pressed, the old macro too)
#   8. slow drag rising 5 mm (1 mm/s), extra slow over the first 3 mm
#      (0.25 mm/s): the set blob peels everything off the tip (stock: 2 mm/s)
#   9. flick: dip over the last scrub line and move fast, a string still
#      hanging off the tip catches on the PEI and snaps
# As NOZZLE_SCRUB (Kalico's load cell nozzle_scrubber_gcode, run on bad taps)
# it skips the touches and presses relative to the strip height measured by
# the last full wipe: a touch inside a running probe would nest probe sessions.
# That height must be at most STRIP_MAX_AGE old and within max_surface of Z0,
# otherwise NOZZLE_SCRUB moves nothing and says so. The height belongs to
# the Z frame and the bed of that wipe: it is dropped when Z is homed
# (homing:home_rails_end with Z), after LOAD_CELL_PROBE HOME=Z and
# SET_KINEMATIC_POSITION (both wrapped at klippy:ready), when the bed screws
# are turned (bed_screw_watch calls invalidate_strip) and on a klippy
# restart (memory only). A scrub never presses without it: a touch inside
# the running probe would nest probe sessions, so it refuses instead.
# If the scrub fails it
# turns the fan off, lifts, and goes back to where it started (in front of
# the [keep_out] zones when the straight way crosses one; refused when that
# crosses one too) with the heater target it found.
#
# The strip heights are toolhead Z; every press relative to the strip is sent
# in G-code Z, so the G-code Z offset (homing_origin) is taken off it.
# Heater target 0 turns the heater off without waiting; cooling waits never
# go below 40C.
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging
import random

# NOZZLE_SCRUB uses the strip height of a full wipe for this long (s)
STRIP_MAX_AGE = 1800.0
# status "clean": a full wipe counts for this long (s)
CLEAN_MAX_AGE = 1800.0


def _load_cell_probe(printer):
    """The load cell's probe object (has last_z_result): Kalico aug2026 via
    get_printer_probe(), nov2026 via probe_list. LOAD_CELL_PROBE itself is
    registered by twist_touch.py on nov2026."""
    lcp = printer.lookup_object("load_cell_probe")
    get = getattr(lcp, "get_printer_probe", None)
    if get is not None:
        return get()
    pp = printer.lookup_object("probe_list").get_probe("load_cell_probe")
    if pp is None:
        raise printer.command_error("NOZZLE_WIPE: no load cell probe")
    return pp


class NozzleWipe:
    def __init__(self, config):
        self.printer = config.get_printer()
        # the strip (nozzle coordinates): the whole wipe stays inside it
        self.x_min = config.getfloat("x_min", 40.0)
        self.x_max = config.getfloat("x_max", 100.0)
        self.y_min = config.getfloat("y_min", 297.4)
        self.y_max = config.getfloat("y_max", 298.6)
        self.wipe_len = config.getfloat("wipe_len", 25.0, above=5.0)
        # the peel runs on from the end of the drag, towards +X
        self.peel_len = config.getfloat("peel_len", 25.0, above=5.0)
        self.peel_rise = config.getfloat("peel_rise", 5.0, above=0.0)
        # mm/s: slow, extra slow over the first break_len while the set
        # plastic lets go of the tip
        self.peel_speed = config.getfloat("peel_speed", 1.0, above=0.0)
        self.break_speed = config.getfloat("break_speed", 0.25, above=0.0)
        self.break_len = config.getfloat("break_len", 3.0, above=0.0)
        # stock pa_clr_down_mm: hover this far above the start, press this far
        # into the PEI at the end
        self.down = config.getfloat("down", 0.15, minval=0.0, maxval=0.3)
        # mm/s for the drags (stock clr_xy_spd 2)
        self.speed = config.getfloat("speed", 2.0, above=0.0)
        self.scrub_passes = config.getint("scrub_passes", 2, minval=0)
        self.scrub_speed = config.getfloat("scrub_speed", 15.0, above=0.0)
        self.y_step = config.getfloat("y_step", 0.6, above=0.0)
        self.retract = config.getfloat("retract", 1.0, minval=0.0, maxval=3.0)
        # mm of filament pushed out before cooling, this far above the strip
        # (0: cool pressed into the PEI instead)
        self.blob = config.getfloat("blob", 1.0, minval=0.0, maxval=5.0)
        self.blob_z = config.getfloat("blob_z", 0.2, minval=0.05, maxval=1.0)
        # without a print temperature (manual run) wipe at this
        self.wipe_temp = config.getfloat("wipe_temp", 200.0, minval=150.0)
        self.max_wipe_temp = config.getfloat("max_wipe_temp", 260.0)
        # touch the strip at this, cool down to cool_temp while pressed
        self.touch_temp = config.getfloat("touch_temp", 150.0)
        self.cool_temp = config.getfloat("cool_temp", 160.0)
        self.flick = config.getboolean("flick", True)
        # above the strip: a hanging string reaches down further, set
        # residue on the scrub lines doesn't
        self.flick_z = config.getfloat("flick_z", 1.0, above=0.2)
        # what measures the strip: "nozzle" (load cells, like stock: reads
        # early by whatever sticks to the tip) or "probe" (Microprobe on the
        # same spots, 20.3mm behind: blind to the tip, needs the axis twist
        # compensation to match the nozzle)
        self.strip_sensor = config.getchoice(
            "strip_sensor", {"nozzle": "nozzle", "probe": "probe"}, "nozzle"
        )
        # a strip touch further than this from Z0 is not the strip
        self.max_surface = config.getfloat("max_surface", 0.5, above=0.0)
        # after a full wipe, leave the strip towards the front to this Y: a
        # later G28 homes X first at the current Y, and homing moves bypass
        # [keep_out] (the probe would sweep through the rear housings)
        self.park_y = config.getfloat("park_y", 250.0, maxval=285.0)
        room = self.x_max - self.x_min - self.wipe_len - self.peel_len
        if room < 0.0:
            raise config.error(
                "nozzle_wipe: wipe_len + peel_len don't fit between x_min and"
                " x_max"
            )
        self.active = False
        # strip height of the last full wipe, toolhead coordinates:
        # (x at the strip start, z there, slope/mm, reactor time measured)
        self.strip = None
        # why the last strip height was dropped (for the scrub's message)
        self.strip_gone = None
        # the last full wipe that went through: (reactor time, extruder
        # position), None after one that failed
        self.wiped = None
        self.gcode = self.printer.lookup_object("gcode")
        self.printer.register_event_handler("homing:home_rails_end",
                                            self._home_rails_end)
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.gcode.register_command(
            "NOZZLE_WIPE", self.cmd_NOZZLE_WIPE, desc=self.cmd_NOZZLE_WIPE_help
        )
        self.gcode.register_command(
            "NOZZLE_SCRUB", self.cmd_NOZZLE_SCRUB, desc=self.cmd_NOZZLE_SCRUB_help
        )
        self.gcode.register_command(
            "NOZZLE_PREWIPE_DATA",
            self.cmd_NOZZLE_PREWIPE_DATA,
            desc=self.cmd_NOZZLE_PREWIPE_DATA_help,
        )

    def get_status(self, eventtime):
        return {"active": self.active, "clean": self._clean(eventtime)}

    def _clean(self, eventtime):
        """Is the nozzle as the last full wipe left it: nothing pushed out
        since, the heater not set above the temperature it was peeled at (it
        would ooze) and not long ago. START_PRINT wipes during the glass soak
        and skips the wipe before the True Zero touch then."""
        if self.wiped is None or eventtime - self.wiped[0] > CLEAN_MAX_AGE:
            return False
        toolhead = self.printer.lookup_object("toolhead")
        if toolhead.get_position()[3] > self.wiped[1] + 0.01:
            return False
        heater = self.printer.lookup_object("extruder").get_heater()
        return heater.get_temp(eventtime)[1] <= self.cool_temp

    # the strip height is only valid in the Z frame it was measured in ------
    def invalidate_strip(self, why):
        """Drop the strip height of the last full wipe: the Z frame or the
        bed under the strip has changed (why: for the scrub's message)."""
        if self.strip is not None:
            logging.info("nozzle_wipe: strip height dropped: %s", why)
        self.strip = None
        self.strip_gone = why

    def _home_rails_end(self, homing_state, rails):
        try:
            z = 2 in homing_state.get_axes()
        except Exception:
            z = True
        if z:
            self.invalidate_strip("Z homed")

    def _ready(self):
        # LOAD_CELL_PROBE is registered at klippy:connect on nov2026
        # (twist_touch), so the commands are wrapped here, after that
        self._wrap("SET_KINEMATIC_POSITION", lambda gcmd: True,
                   "SET_KINEMATIC_POSITION")
        self._wrap("LOAD_CELL_PROBE",
                   lambda gcmd: bool(str(gcmd.get("HOME", "") or "").strip()),
                   "LOAD_CELL_PROBE HOME=Z")

    def _wrap(self, cmd, changes_frame, why):
        # klippy keeps the help text of a command registered again with
        # desc=None; the handler it returns re-parses the command line
        desc = getattr(self.gcode, "gcode_help", {}).get(cmd)
        old = self.gcode.register_command(cmd, None)
        if old is None:
            return

        def wrapped(gcmd):
            # dropped afterwards: a bad tap inside it still runs in the
            # frame the strip was measured in
            try:
                old(gcmd)
            finally:
                if changes_frame(gcmd):
                    self.invalidate_strip(why)
        self.gcode.register_command(cmd, wrapped, desc=desc)

    def _run(self, script):
        self.gcode.run_script_from_command(script)

    def _temp(self, temp):
        # target 0: heater off, nothing to wait for (a wait for MAXIMUM=5
        # never ends)
        if temp <= 0.0:
            self._run("M104 S0")
            return
        # M109 only waits while heating up (MPC), cooling needs its own wait
        heater = self.printer.lookup_object("extruder").get_heater()
        now = self.printer.get_reactor().monotonic()
        # within 5C like stock: the heater holding the target makes the
        # last degrees slow; never wait for less than 40C (room temperature
        # in a warm chamber may never get there)
        if heater.get_temp(now)[0] > temp + 5.0:
            self._run(
                "M104 S%.0f\nTEMPERATURE_WAIT SENSOR=extruder MAXIMUM=%.0f"
                % (temp, max(temp + 5.0, 40.0))
            )
        else:
            self._run("M109 S%.0f" % (temp,))

    def _touch(self, x, y, sensor):
        if sensor == "probe":
            # the pin lands where the nozzle would; the result minus
            # z_offset is the surface (twist compensation already added)
            probe = self.printer.lookup_object("probe")
            x_off, y_off, z_off = probe.get_offsets()[:3]
            self._run(
                "G0 Z5 F900\nG0 X%.2f Y%.2f F6000\n"
                "PROBE SAMPLES=3 SAMPLES_RESULT=median\nG0 Z5 F900"
                % (x - x_off, y - y_off)
            )
            z = probe.last_z_result - z_off
        else:
            lc = _load_cell_probe(self.printer)
            self._run(
                "G0 Z5 F900\nG0 X%.2f Y%.2f F6000\nG0 Z1 F900\n"
                "LOAD_CELL_PROBE SAMPLES=1\nG0 Z5 F900" % (x, y)
            )
            z = lc.last_z_result
        if abs(z) > self.max_surface:
            raise self.printer.command_error(
                "NOZZLE_WIPE: strip touched at Z%.3f at X%.1f Y%.1f, expected"
                " ~0: not wiping there" % (z, x, y)
            )
        return z

    cmd_NOZZLE_WIPE_help = (
        "Clean the nozzle on the rear edge of the bed (TEMP=print temperature)"
    )

    def cmd_NOZZLE_WIPE(self, gcmd):
        # a failed wipe doesn't stop the print: the True Zero touch checks
        # the nozzle against the Microprobe afterwards anyway
        self.wiped = None
        try:
            self._wipe(gcmd, touch=True)
            self.wiped = (
                self.printer.get_reactor().monotonic(),
                self.printer.lookup_object("toolhead").get_position()[3])
        except self.printer.command_error as e:
            gcmd.respond_info("Nozzle wipe skipped: %s" % (e,))
            self._run("G90\nG0 Z5 F900\nM106 S0")
            # it may have failed hot (wipe or cool temperature): the next
            # step (the True Zero touch) expects AFTER_TEMP
            try:
                self._temp(gcmd.get_float("AFTER_TEMP", self.touch_temp))
            except self.printer.command_error as e2:
                gcmd.respond_info("Nozzle wipe: AFTER_TEMP not reached: %s"
                                  % (e2,))

    cmd_NOZZLE_PREWIPE_DATA_help = (
        "Data only: touch X Y with the load cells (not homing), then the"
        " Microprobe on the same spot, and report the difference"
    )

    def cmd_NOZZLE_PREWIPE_DATA(self, gcmd):
        # Called before the wipe, on the dirty nozzle, only to see how far off
        # that touch is (START_REPORT STEP=prewipe). A failing touch must not
        # stop the print start: whatever goes wrong is a message, never an
        # error, and the nozzle is lifted again.
        x = gcmd.get_float("X")
        y = gcmd.get_float("Y")
        try:
            lc = _load_cell_probe(self.printer)
            probe = self.printer.lookup_object("probe")
            x_off, y_off, z_off = probe.get_offsets()[:3]
            retry = self.printer.lookup_object("probe_retry", None)
            self._run("G90\nG0 Z5 F900\nG0 X%.2f Y%.2f F6000" % (x, y))
            # ONE tap, no retry, no scrub: BAD_PROBE_STRATEGY=IGNORE makes
            # Kalico accept the tap whatever it classifies as (nov2026
            # probe.py RetryPolicyFactory.customize / RetryState.
            # evaluate_probe), so scrub_nozzle (the load cell's
            # nozzle_scrubber_gcode = NOZZLE_SCRUB) is never reached. active
            # also turns a NOZZLE_SCRUB call into a no-op, as a second guard
            self.active = True
            try:
                self._run("LOAD_CELL_PROBE SAMPLES=1 BAD_PROBE_STRATEGY=IGNORE")
            finally:
                self.active = False
            z_lc = lc.last_z_result
            # the pin lands where the nozzle just touched
            self._run(
                "G0 Z5 F900\nG0 X%.2f Y%.2f F6000\n%s SAMPLES=3"
                " SAMPLES_RESULT=median\nG0 Z5 F900"
                % (x - x_off, y - y_off, "PROBE_RETRY" if retry else "PROBE")
            )
            # the formula of _LOAD_CELL_TOUCH_CHECK after LOAD_CELL_PROBE
            # HOME=Z (Kalico makes the contact Z = the load cell's z_offset)
            diff = probe.last_z_result - z_lc - z_off
        except Exception as e:
            gcmd.respond_info("pre-wipe data: not available: %s" % (e,))
            try:
                self._run("G90\nG0 Z5 F900")
            except Exception:
                pass
            return
        gcmd.respond_info(
            "True Zero pre-wipe data: the dirty nozzle touches %+.3fmm off"
            " the Microprobe" % (diff,)
        )
        report = self.printer.lookup_object("start_report", None)
        if report is not None:
            try:
                report.step("prewipe", diff=round(diff, 4))
            except Exception:
                pass

    cmd_NOZZLE_SCRUB_help = (
        "Nozzle wipe without the strip touches, back to where it started"
        " (for the load cell's nozzle_scrubber_gcode)"
    )

    def _fresh_strip(self):
        """The strip height of the last full wipe, if NOZZLE_SCRUB may use it:
        at most STRIP_MAX_AGE old and within max_surface of Z0 over the whole
        range a scrub can use (x_min to x_max - peel_len; the strip is a
        line, so its ends bound every wipe on it)."""
        if self.strip is None:
            return None
        sx, sz, k, t = self.strip
        now = self.printer.get_reactor().monotonic()
        if now - t > STRIP_MAX_AGE:
            return None
        for x in (self.x_min, self.x_max - self.peel_len):
            if abs(sz + k * (x - sx)) > self.max_surface:
                return None
        return self.strip

    def cmd_NOZZLE_SCRUB(self, gcmd):
        if self.active:
            # a bad tap during the wipe's own touches: just retry the tap
            return
        if self._fresh_strip() is None:
            why = "run NOZZLE_WIPE"
            if self.strip is None and self.strip_gone:
                why = "%s since the last NOZZLE_WIPE" % (self.strip_gone,)
            gcmd.respond_info(
                "Nozzle scrub skipped: no fresh strip height (%s)" % (why,))
            return
        toolhead = self.printer.lookup_object("toolhead")
        pos = toolhead.get_position()
        temp = self.printer.lookup_object("extruder").get_heater().target_temp
        try:
            self._wipe(gcmd, touch=False)
        except self.printer.command_error as e:
            # the probe retries the tap: recover and let it
            gcmd.respond_info("Nozzle scrub failed: %s" % (e,))
            self._scrub_return(gcmd, toolhead, pos, temp, failed=True)
            return
        except Exception as e:
            logging.exception("NOZZLE_SCRUB")
            gcmd.respond_info("Nozzle scrub failed: %s" % (e,))
            self._scrub_return(gcmd, toolhead, pos, temp, failed=True)
            raise gcmd.error("Nozzle scrub: internal error: %s" % (e,))
        self._scrub_return(gcmd, toolhead, pos, temp, failed=False)

    def _scrub_return(self, gcmd, toolhead, pos, temp, failed):
        # back to the exact toolhead position the probe left (manual moves:
        # G-code moves would add the bed mesh a second time), with the
        # heater target it had. After a failure the fan goes off first and
        # the heater target comes back last.
        if failed:
            self._run("M106 S0")
        else:
            self._temp(temp)
        try:
            z = toolhead.get_position()[2]
            toolhead.manual_move([None, None, max(z, pos[2], 5.0)], 15.0)
            cur = toolhead.get_position()
            try:
                path = self._return_path(cur[:2], pos[:2])
            except self.printer.command_error as e:
                if failed:
                    # no wait here: the nozzle stays up where it is
                    self._run("M104 S%.0f" % (max(temp, 0.0),))
                raise gcmd.error(
                    "Nozzle scrub: can't go back to X%.1f Y%.1f: %s"
                    % (pos[0], pos[1], e))
            for x, y in path:
                toolhead.manual_move([x, y, None], 100.0)
            toolhead.manual_move([None, None, pos[2]], 15.0)
        finally:
            self.printer.lookup_object("gcode_move").reset_last_position()
        if failed:
            self._temp(temp)

    def _return_path(self, cur, dest):
        """XY points from cur to dest clear of the [keep_out] zones: straight,
        else in front of the zones like keep_out's travel detour (to Y =
        the lowest zone y_min - 1, along X, then back). Raises the
        check_segment error of the straight way when neither is clear."""
        keep_out = self.printer.lookup_object("keep_out", None)
        dest = (dest[0], dest[1])
        if keep_out is None:
            return [dest]
        try:
            keep_out.check_segment(cur, dest)
            return [dest]
        except self.printer.command_error as e:
            err = e
        zones = getattr(keep_out, "zones", None)
        if zones:
            safe_y = min(z[1] for z in zones) - 1.0
            path = [(cur[0], cur[1])]
            for p in ((cur[0], min(cur[1], safe_y)),
                      (dest[0], min(dest[1], safe_y)), dest):
                if p != path[-1]:
                    path.append(p)
            try:
                for a, b in zip(path, path[1:]):
                    keep_out.check_segment(a, b)
                return path[1:]
            except self.printer.command_error:
                pass
        raise err

    def _wipe(self, gcmd, touch):
        sensor = gcmd.get("SENSOR", self.strip_sensor).lower()
        if sensor not in ("nozzle", "probe"):
            raise gcmd.error("NOZZLE_WIPE: SENSOR=nozzle or SENSOR=probe")
        temp = gcmd.get_float("TEMP", 0.0)
        temp = min(temp if temp >= 150.0 else self.wipe_temp, self.max_wipe_temp)
        after = gcmd.get_float("AFTER_TEMP", self.touch_temp)
        bed_mesh = self.printer.lookup_object("bed_mesh", None)
        mesh = bed_mesh.get_mesh() if bed_mesh is not None else None
        random.seed()
        x0 = random.uniform(
            self.x_min, self.x_max - self.wipe_len - self.peel_len
        )
        x1 = x0 + self.wipe_len
        # the scrub lines step towards the bed's edge, inside the strip
        y_room = self.y_max - self.y_min - self.scrub_passes * self.y_step
        y0 = self.y_min + random.uniform(0.0, max(y_room, 0.0))
        ys = 1.0
        # the strip heights are toolhead Z, the moves below G-code Z: take
        # the G-code Z offset off every Z relative to the strip
        now = self.printer.get_reactor().monotonic()
        z_off = self.printer.lookup_object("gcode_move").get_status(
            now)["homing_origin"][2]
        self.active = True
        self._run("SAVE_GCODE_STATE NAME=_nozzle_wipe\nG90\nM83\nM106 S0")
        try:
            if bed_mesh is not None:
                bed_mesh.set_mesh(None)
            if touch:
                self._temp(self.touch_temp)
                z0 = self._touch(x0, y0, sensor)
                z1 = self._touch(x1, y0, sensor)
                self.strip = (x0, z0, (z1 - z0) / self.wipe_len,
                              self.printer.get_reactor().monotonic())
                self.strip_gone = None
            else:
                strip = self._fresh_strip()
                if strip is None:
                    raise self.printer.command_error(
                        "no fresh strip height (run NOZZLE_WIPE)")
                sx, sz, k = strip[:3]
                z0, z1 = sz + k * (x0 - sx), sz + k * (x1 - sx)
            gcmd.respond_info(
                "Nozzle wipe at X%.1f-%.1f Y%.1f, strip Z%+.3f/%+.3f (%s), %.0fC"
                % (x0, x1, y0, z0, z1, sensor if touch else "last wipe", temp)
            )
            # hover over the start while heating: the ooze anchors on the PEI
            self._run(
                "G0 Z5 F900\nG0 X%.3f Y%.3f F6000\nG1 Z%.3f F300"
                % (x0, y0, z0 + self.down - z_off)
            )
            self._temp(temp)
            # hot drag down into the PEI, then scrub on fresh lines
            f = self.speed * 60.0
            self._run("G1 X%.3f Z%.3f F%.0f" % (x1, z1 - self.down - z_off, f))
            x, y = x1, y0
            for i in range(self.scrub_passes):
                y += ys * self.y_step
                x = x0 if x == x1 else x1
                z = (z0 if x == x0 else z1) - self.down - z_off
                self._run(
                    "G1 Y%.3f F600\nG1 X%.3f Z%.3f F%.0f"
                    % (y, x, z, self.scrub_speed * 60.0)
                )
            # to the end of the drag: the peel runs from there towards +X,
            # into the room left for it on the strip
            if x != x1:
                self._run("G1 Z%.3f F300\nG1 X%.3f F%.0f"
                          % (z1 + 0.3 - z_off, x1, f * 5))
            if self.blob:
                # fresh plastic, pressed back down so it bonds to the plate
                # and wraps around the tip
                self._run(
                    "G1 Z%.3f F300\nG1 E%.2f F60"
                    % (z1 + self.blob_z - z_off, self.blob)
                )
            # G-code Z of the press
            zc = z1 - self.down - z_off
            self._run("G1 Z%.3f F120" % (zc,))
            # while still hot: the melt inside lets go of what sets outside
            if self.retract:
                self._run("G1 E-%.2f F1800" % (self.retract,))
            # cool down pressed: the blob (or the residue) sets on the PEI
            self._run("M104 S%.0f\nM106 S255" % (self.cool_temp,))
            self._temp(self.cool_temp)
            # slow rising drag, extra slow while it breaks free: the set
            # plastic peels everything off the tip
            self._run(
                "G1 X%.3f Z%.3f F%.0f\nG1 X%.3f Z%.3f F%.0f"
                % (x1 + self.break_len, zc + 0.3, self.break_speed * 60.0,
                   x1 + self.peel_len, z1 + self.peel_rise - z_off,
                   self.peel_speed * 60.0)
            )
            if self.flick:
                # a string still on the tip: dip over the last scrub line and
                # move fast, it catches on the PEI and snaps off
                fy = y
                self._run(
                    "G0 X%.3f Y%.3f F6000\nG1 Z%.3f F600\nG1 X%.3f F12000\n"
                    "G0 Z5 F900"
                    % (x1, fy, z1 + self.flick_z - z_off, x0)
                )
            self._run("G0 Z5 F900\nM106 S0")
            self._temp(after)
        finally:
            if touch:
                self._leave_strip(gcmd)
            if bed_mesh is not None:
                bed_mesh.set_mesh(mesh)
            self.active = False
            self._run("RESTORE_GCODE_STATE NAME=_nozzle_wipe")

    def _leave_strip(self, gcmd):
        # off the strip towards the front, on the error path too (NOZZLE_SCRUB
        # goes back where it started instead)
        try:
            pos = self.printer.lookup_object("toolhead").get_position()
            if pos[1] > self.park_y:
                self._run("G90\nG0 Z%.2f F900\nG0 Y%.1f F6000"
                          % (max(pos[2], 5.0), self.park_y))
        except self.printer.command_error as e:
            gcmd.respond_info("Nozzle wipe: could not leave the strip: %s" % (e,))


def load_config(config):
    return NozzleWipe(config)
