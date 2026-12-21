# Start report and bed/soak tracker (B1, B2)
#
# B1: START_PRINT calls START_REPORT at its steps. END prints one block (each
# step with its duration and result, then the mesh source/level, touch result,
# flow/PA/Z offset, first-layer check state and maintenance items due) and
# appends the same record as one JSON line to the log. A step without BEGIN
# (START_PRINT run from a command) opens a record by itself. Errors in the
# report never stop a print: they are logged and answered with a message.
#
# B2: every `interval` s the bed is looked at. bed_stable_since is the time the
# bed has continuously had the same target (> 0) and been close to it (enters
# the band at 0.5 C, stays in it up to 1 C). soak_set() remembers the last
# settled soak (time, target, spots, readings); the status says whether the
# bed has been stable since before that and the target is still the soak's.
# Nothing is kept across restarts: soak memory lasts one Klipper session.
# START_PRINT switches the bed heater off for each nozzle touch (M140 S0, some
# 20-40 s): a gap with target 0 of at most gap_max s that returns to the SAME
# target, with the bed never more than gap_drop C below it, counts as
# continuous (the bed_stable_since from before the gap comes back). A longer
# gap, another target on return or a deeper drop starts the stretch anew. The
# status shows no stable time while the target is 0.
#
#   [start_report]
#   path: /usr/data/printer_data/logs/print_starts.jsonl
#   interval: 5          # s between bed checks (minimum 5)
#   max_bytes: 1000000   # the log is renamed to path.1 above this
#   gap_max: 90          # s a target-0 gap may last and still count as continuous
#   gap_drop: 2.0        # C the bed may fall below the target during the gap
#
#   START_REPORT BEGIN=1 [KEY=value ...]
#   START_REPORT STEP=<id> [MSG="..."] [KEY=value ...]
#   START_REPORT END=1
#   SOAK_MEMORY TARGET=<C> POINTS=<list literal> READINGS=<list literal>
#
# Keys are stored lowercase. Python API (macros reach it through the
# commands, lidar.py directly): begin(**values), step(id, msg, **values),
# end() -> block lines, add_event(kind, data), soak_set(target, points,
# readings).
# Status: printer["start_report"]: open, bed_stable_since, soak_memory,
# today (the local date, "YYYY-MM-DD").
#
# FG7, countdown: at klippy:ready the last 30 complete start records of the
# log (and of path.1) are read once; for every step id the median time from
# that step to the end of the start is kept (an id needs 3 records). On a
# record opened by BEGIN, begin() shows "M117 Start: ~<n> min" and each known
# step "M117 Start: ~<n> min left" (or "<1 min left"); end() clears the line
# with a bare M117 and learns the new record. A step of a record nobody began
# (a manual LIDAR_BED_MESH) shows nothing. Without an M117 command ([display_
# status]) or when M117 fails once, the countdown is off for the session.
# The log is appended synchronously (at most 1 MB, two writes per print).
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import ast
import datetime
import json
import logging
import math
import os
import re

HISTORY_MAX = 30    # start records the countdown learns from
HISTORY_TAIL = 262144   # bytes read from the end of the log
MIN_RECORDS = 3     # a step id needs this many records for a countdown
ENTER_BAND = 0.5    # C from the target to count as stable
STAY_BAND = 1.0     # C from the target before stable is lost again
_NUM = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")


def rotate_if_big(path, limit):
    """Rename path to path + ".1" when it is larger than limit bytes."""
    try:
        if os.path.getsize(path) > limit:
            os.replace(path, path + ".1")
    except FileNotFoundError:
        pass


def _read_tail(path, tail_bytes):
    """The complete lines of the last tail_bytes of path ([] if missing)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - tail_bytes)
            f.seek(start)
            data = f.read()
    except (IOError, OSError):
        return []
    lines = data.decode("utf-8", "replace").split("\n")
    if start > 0:
        lines = lines[1:]          # the first line was cut
    return lines


def _complete(rec):
    return (isinstance(rec, dict) and rec.get("kind") == "start"
            and not rec.get("aborted")
            and isinstance(rec.get("steps"), list) and len(rec["steps"]) > 0)


def load_history(path, max_records=HISTORY_MAX, tail_bytes=HISTORY_TAIL):
    """The last max_records complete start records of the log (kind "start",
    not aborted, with steps), oldest first. Bad lines are skipped; when the
    log holds fewer, the rotated path.1 is read first. [] without a log."""
    out = []
    for p in (path, path + ".1"):
        recs = []
        for line in _read_tail(p, tail_bytes):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if _complete(rec):
                recs.append(rec)
        out = recs + out
        if len(out) >= max_records:
            break
    return out[-max_records:] if max_records > 0 else []


def _median(vals):
    vals = sorted(vals)
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0


def remaining_table(records):
    """{step id: median of (total - t) at the id's first step in each record,
    "_total": median total}; total is a record's largest step t. Ids seen in
    fewer than 3 records are left out (the whole table under 3 records)."""
    rems, totals = {}, []
    for rec in records:
        if not _complete(rec):
            continue
        firsts, total = {}, None
        for st in rec["steps"]:
            if not isinstance(st, dict):
                continue
            try:
                t = float(st.get("t"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(t):
                continue
            firsts.setdefault(str(st.get("id")), t)
            total = t if total is None else max(total, t)
        if total is None:
            continue
        totals.append(total)
        for sid, t in firsts.items():
            rems.setdefault(sid, []).append(total - t)
    if len(totals) < MIN_RECORDS:
        return {}
    table = {"_total": _median(totals)}
    for sid, v in rems.items():
        if len(v) >= MIN_RECORDS:
            table[sid] = _median(v)
    return table


def _truthy(v):
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "no", "none")
    return bool(v)


def _num_or_str(v):
    if isinstance(v, str) and _NUM.match(v.strip()):
        f = v.strip()
        try:
            return int(f)
        except ValueError:
            return float(f)
    return v


def _fmt_dur(d):
    return "%.0f s" % d if d >= 10 else "%.1f s" % d


def format_block(record):
    """The printed block (list of lines) for one start record."""
    steps = record.get("steps") or []
    total = sum(s.get("dur", 0) for s in steps)
    lines = ["Start report: %s, %s" % (record.get("file") or "no file",
                                       _fmt_dur(total))]
    for s in steps:
        line = "  %-12s %7s" % (s.get("id", "?"), _fmt_dur(s.get("dur", 0)))
        if s.get("msg"):
            line += "  " + str(s["msg"])
        lines.append(line)
    last = {}
    for s in steps:
        last[s.get("id")] = s

    def vals(sid):
        s = last.get(sid)
        return (s.get("values") or {}) if s else {}

    def join(parts):
        return ", ".join(p for p in parts if p)

    v = vals("mesh")
    if "mesh" in last:
        lines.append("  Mesh: " + " ".join(filter(None, [
            str(v["source"]) if "source" in v else "",
            "level %s" % v["level"] if "level" in v else ""])))
    v = vals("touch")
    if "touch" in last:
        lines.append("  Touch: " + join([
            "diff %s" % v["diff"] if "diff" in v else "",
            str(v["result"]) if "result" in v else ""]))
    v = vals("filament")
    if "filament" in last:
        pa = ""
        if "pa" in v:
            pa = "PA %s" % v["pa"]
            if v.get("pa_src"):
                pa += " (%s)" % v["pa_src"]
        lines.append("  Filament: " + join([
            "flow %s" % v["flow"] if "flow" in v else "", pa,
            "Z offset %s" % v["z_offset"] if "z_offset" in v else ""]))
    if "fl_check" in last:
        v = vals("fl_check")
        msg = last["fl_check"].get("msg") or ""
        if "armed" in v:
            head = "armed" if _truthy(v["armed"]) else "not armed"
            msg = head + (": " + msg if msg and head not in msg else "")
        lines.append("  First-layer check: " + (msg or "no information"))
    if "maintenance" in last:
        due = vals("maintenance").get("due")
        lines.append("  Maintenance due: %s" % (due if due else "none"))
    return lines


class StartReport:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.path = config.get(
            "path", "/usr/data/printer_data/logs/print_starts.jsonl")
        self.interval = config.getfloat("interval", 5.0, minval=5.0)
        self.max_bytes = config.getint("max_bytes", 1000000, minval=1000)
        self.gap_max = config.getfloat("gap_max", 90.0, minval=0.0)
        self.gap_drop = config.getfloat("gap_drop", 2.0, minval=0.0)
        self.record = None
        self.record_t0 = None
        self.last_t = None
        self.bed_stable_since = None
        self._stable_target = None
        # a target-0 gap in progress: stable_since/target before it, when it
        # began, the lowest bed temperature in it; _recover = the bed returned
        # from a gap and may still sit below the stay band while heating up
        self._gap = None
        self._recover = None
        self.soak = None
        # FG7 countdown
        self.history = []
        self.table = {}
        self._begun = False        # the open record was opened by begin()
        self._shown = False        # a countdown line is on the screen
        self._countdown_on = True
        self.printer.register_event_handler("klippy:ready", self._ready)
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command(
            "START_REPORT", self.cmd_START_REPORT,
            desc="Start report: BEGIN=1 | STEP=<id> [MSG=] [KEY=value] | END=1")
        gcode.register_command(
            "SOAK_MEMORY", self.cmd_SOAK_MEMORY,
            desc="Remember a settled glass soak: TARGET= POINTS= READINGS=")

    # helpers ---------------------------------------------------------------
    def _say(self, msg):
        logging.info(msg)
        try:
            self.printer.lookup_object("gcode").respond_info(msg)
        except Exception:
            logging.exception("start_report: respond failed")

    def _filename(self):
        try:
            ps = self.printer.lookup_object("print_stats", None)
            if ps is None:
                return None
            return ps.get_status(self.reactor.monotonic()).get("filename")
        except Exception:
            logging.exception("start_report: no file name")
            return None

    @staticmethod
    def _now_iso():
        return datetime.datetime.now().isoformat(timespec="seconds")

    def _append(self, row):
        try:
            rotate_if_big(self.path, self.max_bytes)
            with open(self.path, "a") as f:
                f.write(json.dumps(row, default=str) + "\n")
        except Exception as e:
            logging.exception("start_report: write failed")
            self._say("start report: could not write %s: %s" % (self.path, e))

    def _open(self, now, values):
        self.record = {"kind": "start", "time": self._now_iso(),
                       "file": self._filename(),
                       "values": {str(k).lower(): v
                                  for k, v in values.items()},
                       "steps": []}
        self.record_t0 = now
        self.last_t = now

    # B1 --------------------------------------------------------------------
    def begin(self, **values):
        try:
            if self.record is not None:
                # a START_PRINT that never reached its end (it failed) or a
                # stray STEP: written out, marked, not dropped
                logging.info("start_report: BEGIN with a record open, "
                             "the old one is written as aborted")
                rec, self.record = self.record, None
                rec["aborted"] = True
                self._append(rec)
            self._open(self.reactor.monotonic(), values)
            self._begun = True
        except Exception:
            logging.exception("start_report: begin failed")
        total = self.table.get("_total")
        if total is not None:
            self._m117("Start: ~%d min" % max(1, math.ceil(total / 60.0)))

    def step(self, step_id, msg="", **values):
        try:
            now = self.reactor.monotonic()
            if self.record is None:
                self._begun = False
                self._open(now, {})
            self.record["steps"].append({
                "id": str(step_id),
                "t": round(now - self.record_t0, 1),
                "dur": round(now - self.last_t, 1),
                "msg": msg or "",
                "values": {str(k).lower(): v for k, v in values.items()}})
            self.last_t = now
        except Exception:
            logging.exception("start_report: step failed")
            return
        if self._begun:
            rem = self.table.get(str(step_id))
            if rem is not None:
                self._m117("Start: <1 min left" if rem < 60.0 else
                           "Start: ~%d min left" % math.ceil(rem / 60.0))

    def end(self):
        if self._shown:
            self._m117("")
        self._shown = self._begun = False
        try:
            rec, self.record = self.record, None
            if rec is None:
                return []
            block = format_block(rec)
            self._append(rec)
        except Exception:
            logging.exception("start_report: end failed")
            self.record = None
            return []
        self._learn(rec)
        return block

    # FG7 countdown -----------------------------------------------------------
    def _learn(self, rec):
        try:
            if _complete(rec):
                self.history = (self.history + [rec])[-HISTORY_MAX:]
                self.table = remaining_table(self.history)
        except Exception:
            logging.exception("start_report: countdown table failed")

    def _m117(self, text):
        """Show text on the screen (a bare M117 for ""); the first failure
        switches the countdown off for the session."""
        if not self._countdown_on:
            return
        try:
            self.printer.lookup_object("gcode").run_script_from_command(
                ("M117 " + text) if text else "M117")
            self._shown = bool(text)
        except Exception:
            self._countdown_on = False
            self._shown = False
            logging.exception("start_report: M117 failed, countdown off")

    def _has_m117(self):
        try:
            gcode = self.printer.lookup_object("gcode")
            return "M117" in gcode.get_status(
                self.reactor.monotonic())["commands"]
        except Exception:
            logging.exception("start_report: command list unavailable")
            return True

    def add_event(self, kind, data):
        try:
            row = {"kind": kind, "time": self._now_iso(),
                   "file": self._filename()}
            row.update(data or {})
            self._append(row)
        except Exception:
            logging.exception("start_report: add_event failed")

    # B2 --------------------------------------------------------------------
    def _ready(self):
        self.reactor.register_timer(
            self._bed_timer, self.reactor.monotonic() + self.interval)
        try:
            if not self._has_m117():
                self._countdown_on = False
                logging.info("start_report: no M117 ([display_status]), "
                             "start countdown off")
            self.history = load_history(self.path)
            self.table = remaining_table(self.history)
        except Exception:
            logging.exception("start_report: start history not loaded")

    def _bed_timer(self, eventtime):
        try:
            bed = self.printer.lookup_object("heater_bed", None)
            st = bed.get_status(eventtime) if bed is not None else {}
            target = float(st.get("target") or 0.0)
            temp = float(st.get("temperature") or 0.0)
            if target <= 0.0:
                self._recover = None
                if self._gap is not None:
                    self._gap["low"] = min(self._gap["low"], temp)
                    if (eventtime - self._gap["t0"] > self.gap_max
                            or self._gap["low"]
                            < self._gap["target"] - self.gap_drop):
                        self._gap = None
                elif self.bed_stable_since is not None:
                    self._gap = {"since": self.bed_stable_since,
                                 "target": self._stable_target,
                                 "t0": eventtime, "low": temp}
                self.bed_stable_since = self._stable_target = None
            else:
                gap, self._gap = self._gap, None
                if gap is not None:
                    low = min(gap["low"], temp)
                    if (target == gap["target"]
                            and eventtime - gap["t0"] <= self.gap_max
                            and low >= target - self.gap_drop):
                        # the same stretch: only the heater was off
                        self.bed_stable_since = gap["since"]
                        self._stable_target = gap["target"]
                        self._recover = (eventtime, target)
                diff = abs(temp - target)
                if (self.bed_stable_since is not None
                        and target != self._stable_target):
                    self.bed_stable_since = None
                band = (STAY_BAND if self.bed_stable_since is not None
                        else ENTER_BAND)
                rec = self._recover
                if rec is not None:
                    if diff <= STAY_BAND:
                        self._recover = None
                    elif (eventtime - rec[0] <= self.gap_max
                            and target == rec[1]
                            and temp >= target - self.gap_drop):
                        # heating up again after the gap: not a loss yet
                        band = self.gap_drop
                if diff <= band:
                    if self.bed_stable_since is None:
                        self.bed_stable_since = eventtime
                        self._stable_target = target
                else:
                    self.bed_stable_since = self._stable_target = None
                    self._recover = None
        except Exception:
            logging.exception("start_report: bed check failed")
        return eventtime + self.interval

    def soak_set(self, target, points, readings):
        self.soak = {"time": self.reactor.monotonic(),
                     "target": float(target), "points": list(points),
                     "readings": list(readings)}

    def get_status(self, eventtime):
        mem = None
        s = self.soak
        if s is not None:
            since = self.bed_stable_since
            stable = (since is not None and since <= s["time"]
                      and self._stable_target == s["target"])
            mem = {"age_min": (eventtime - s["time"]) / 60.0,
                   "target": s["target"], "points": s["points"],
                   "readings": s["readings"], "stable": stable}
        return {"open": self.record is not None,
                "bed_stable_since": self.bed_stable_since,
                "soak_memory": mem,
                "today": datetime.date.today().isoformat()}

    # commands --------------------------------------------------------------
    def cmd_START_REPORT(self, gcmd):
        try:
            p = dict(gcmd.get_command_parameters())
            if "BEGIN" in p and _truthy(p["BEGIN"]):
                vals = {k.lower(): _num_or_str(v) for k, v in p.items()
                        if k not in ("BEGIN", "MSG")}
                self.begin(**vals)
            elif "STEP" in p:
                msg = p.get("MSG", "")
                vals = {k.lower(): _num_or_str(v) for k, v in p.items()
                        if k not in ("STEP", "MSG")}
                self.step(p["STEP"], msg, **vals)
            elif "END" in p and _truthy(p["END"]):
                block = self.end()
                if block:
                    gcmd.respond_info("\n".join(block))
            else:
                gcmd.respond_info("start report: use BEGIN=1, STEP=<id> "
                                  "or END=1")
        except Exception as e:
            logging.exception("start_report: command failed")
            gcmd.respond_info("start report: %s" % (e,))

    def cmd_SOAK_MEMORY(self, gcmd):
        try:
            p = gcmd.get_command_parameters()
            target = float(p["TARGET"])
            points = ast.literal_eval(p["POINTS"])
            readings = ast.literal_eval(p["READINGS"])
            self.soak_set(target, points, readings)
            gcmd.respond_info("soak memory: target %.1f, %d spots"
                              % (target, len(points)))
        except Exception as e:
            logging.exception("start_report: SOAK_MEMORY failed")
            gcmd.respond_info("start report: SOAK_MEMORY not stored: %s"
                              % (e,))


def load_config(config):
    return StartReport(config)
