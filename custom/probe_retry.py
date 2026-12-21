# PROBE that survives the Microprobe's rare deploy glitch
#
# The Microprobe reads "triggered" while its pin is stowed. About once in a
# few hundred samples a deploy isn't seen in time and PROBE fails with "Probe
# triggered prior to movement" (2026-11-17: it cancelled a print in the glass
# soak; 140 deploys in a row, hot and with only 60 ms to deploy, all worked).
# PROBE_RETRY takes PROBE's parameters; on exactly that error, or on the
# trsync "Communication timeout during homing" (a probe move whose trigger
# message got lost), it stows the pin, lifts, waits, goes back to where the
# probe started and tries again. Every other error stops as before. Retries
# are counted in variables.cfg (probe_glitches / probe_comm_timeouts); a
# counter that is not a number starts over, and a failing save is only logged
# (the retry goes on).
# Before every attempt (first try and retries) the move queue is drained
# (M400) and the printer waits 100 ms (G4 P100) so the probe starts settled.
#
#   [probe_retry]
#   retries: 2         # extra tries per PROBE_RETRY (RETRIES= overrides)
#   lift: 3.0          # mm up after a glitch
#   stow_gcode: PROBE_UP   # run first if that macro exists
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging

RETRIED = {"triggered prior to movement": "probe_glitches",
           "Communication timeout during homing": "probe_comm_timeouts"}
# console wording per error kind (the counter variable names the kind)
WHAT = {"probe_glitches": "probe triggered before moving",
        "probe_comm_timeouts": "communication timeout during homing"}
OWN = ("RETRIES",)


class ProbeRetry:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.retries = config.getint("retries", 2, minval=0, maxval=5)
        self.lift = config.getfloat("lift", 3.0, above=0.0, maxval=20.0)
        self.stow = config.get("stow_gcode", "PROBE_UP")
        gcode = self.printer.lookup_object("gcode")
        self.gcode = gcode
        gcode.register_command(
            "PROBE_RETRY", self.cmd_PROBE_RETRY,
            desc="PROBE (same parameters) that settles first (M400, G4 P100)"
                 " and retries the Microprobe's 'triggered prior to"
                 " movement' glitch and the trsync 'Communication timeout"
                 " during homing' (RETRIES=)")

    def _count(self, var):
        """Add one to the counter ``var`` in variables.cfg; returns the new
        count (None without [save_variables]). Never raises: a counter that
        is not a number starts over at 0, a failing save is logged."""
        sv = self.printer.lookup_object("save_variables", None)
        if sv is None:
            return None
        try:
            n = int(float((getattr(sv, "allVariables", None) or {}).get(
                var, 0)))
        except (TypeError, ValueError, OverflowError):
            n = 0
        n += 1
        try:
            self.gcode.run_script_from_command(
                "SAVE_VARIABLE VARIABLE=%s VALUE=%d" % (var, n))
        except Exception:
            logging.exception("probe_retry: saving %s failed", var)
        return n

    def cmd_PROBE_RETRY(self, gcmd):
        retries = gcmd.get_int("RETRIES", self.retries, minval=0, maxval=5)
        params = gcmd.get_command_parameters()
        probe = " ".join(["PROBE"] + ["%s=%s" % (k, v) for k, v in
                                      params.items() if k.upper() not in OWN])
        gm = self.printer.lookup_object("gcode_move")
        x, y, z = gm.get_status()["gcode_position"][:3]
        run = self.gcode.run_script_from_command
        for attempt in range(retries + 1):
            try:
                run("M400\nG4 P100")
                run(probe)
                return
            except self.printer.command_error as e:
                var = next((v for t, v in RETRIED.items() if t in str(e)),
                           None)
                if var is None or attempt == retries:
                    raise
                # Kalico ends the probe's multi-probe session only on the
                # gcode:command_error event, which a caught error never
                # sends: end it here, else the retry runs in a stale session
                pr = self.printer.lookup_object("probe", None)
                if getattr(pr, "multi_probe_pending", False):
                    pr.multi_probe_end()
                n = self._count(var)
                gcmd.respond_info(
                    "Microprobe: %s at X%.1f Y%.1f (%s), retry"
                    " %d/%d%s" % (WHAT.get(var, "probe error"), x, y, e,
                                  attempt + 1, retries,
                                  "" if n is None else
                                  ", %d so far (%s)" % (n, var)))
                stow = self.stow if self.printer.lookup_object(
                    "gcode_macro %s" % (self.stow,), None) is not None \
                    else None
                run("SAVE_GCODE_STATE NAME=_probe_retry\n%sG90\n"
                    "G0 Z%.3f F600\nG4 P500\nG0 X%.3f Y%.3f Z%.3f F600\n"
                    "RESTORE_GCODE_STATE NAME=_probe_retry" % (
                        stow + "\n" if stow else "", z + self.lift,
                        x, y, z))


def load_config(config):
    return ProbeRetry(config)
