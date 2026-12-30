#!/usr/bin/env python3
"""Fake Moonraker for the GrumpyScreen simulator (stdlib only).

Serves the state captured from the real K1 (snapshot/, made by capture.py with
HTTP GETs only) over Moonraker's websocket JSON-RPC, and lets a test script
switch between scenarios. It never talks to the real printer.

    python3 fake_moonraker.py --port 7199 --scenario idle --work /tmp/x

HTTP endpoints for the test driver (local only):
    GET /sim/scenario?name=<idle|heating|starting|start_live|printing|paused|
                            error|done|maintenance|stress_idle|stress>
    GET /sim/log        every G-code script / RPC the screen sent, as JSON
    GET /sim/console?msg=...   push one console line (notify_gcode_response)
    GET /sim/fail?prefix=..&msg=..  the next script with that prefix gets a Klipper error
    GET /sim/start?step=K[&into=S]  a running start (scenario start_live) after
                        K steps, the current one S s old; ?end=1 ends it (the
                        record goes to print_starts.jsonl, the print begins);
                        ?play=P walks through the whole start, P s per step
    GET /sim/camera?mode=ok|fail|slow|garbage   how the camera answers
    GET /webcam/?action=snapshot   the camera (snapshot/camera.jpg, 1280x720),
                        the screen's [k1max] snapshot_url in the simulator

The live start status comes from custom/start_report.py's own step_plan()
and remaining_table() over snapshot/print_starts.jsonl (the real starts).
"""
import argparse
import asyncio
import base64
import copy
import hashlib
import json
import os
import struct
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(HERE, "snapshot")
PLUGIN = os.path.normpath(os.path.join(HERE, "..", "..", "custom", "start_report.py"))
PROGRESS_KEYS = ("started", "step", "step_started", "steps", "plan", "expected_total", "remaining")


def load_plugin():
    """custom/start_report.py of the repo, for its pure functions (stdlib
    only; never its Klipper parts). None when the clone is not there."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("start_report", PLUGIN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod if hasattr(mod, "step_plan") else None
    except Exception as e:  # noqa: BLE001
        print("fake moonraker: no start_report.py (%s), live start off" % e, flush=True)
        return None
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def load(name):
    with open(os.path.join(SNAP, name)) as f:
        return json.load(f)


def diff(old, new):
    """The parts of new that differ from old (a Moonraker-style patch)."""
    out = {}
    for k, v in new.items():
        o = old.get(k) if isinstance(old, dict) else None
        if isinstance(v, dict) and isinstance(o, dict):
            d = diff(o, v)
            if d:
                out[k] = d
        elif o != v:
            out[k] = v
    return out


class World:
    """The printer state the screen sees, per scenario."""

    PRINT_FILE = "strata_0.4n_0.12mm_PLA_5h26m.gcode"
    STRESS_FILE = ("Benchy_x16_plate_PETG-CF_0.16mm_Optimal_Fast_with_supports_"
                   "and_brim_47h59m.gcode")

    def __init__(self, work):
        self.work = work
        self.objects = load("objects_list.json")
        self.base = load("objects_query.json")["result"]["status"]
        self.macros = load("macros_query.json")["result"]["status"]
        self.files = load("server_files_list.json")["result"]
        self.meta = load("files_metadata.json")
        self.printer_info = load("printer_info.json")["result"]
        self.server_info = load("server_info.json")["result"]
        self.history = []          # what the screen sent
        self.jobs = load("server_history_list.json")["result"]["jobs"]
        self.camera = "ok"
        self.plugin = load_plugin()
        self._start_setup()
        self.scenario = "idle"
        self.status = {}
        self.klippy = "ready"
        self.klippy_msg = "Printer is ready"
        self.set_scenario("idle")

    # -- scenarios ------------------------------------------------------------
    def _common_idle(self, s):
        s["print_stats"].update({"state": "standby", "filename": "", "print_duration": 0.0,
                                 "total_duration": 0.0, "filament_used": 0.0, "message": "",
                                 "info": {"current_layer": None, "total_layer": None}})
        s["virtual_sdcard"].update({"is_active": False, "progress": 0.0, "file_path": None,
                                    "file_position": 0})
        s["idle_timeout"].update({"state": "Idle", "printing_time": 0.0})
        s["pause_resume"]["is_paused"] = False
        s["display_status"].update({"message": "", "progress": 0.0})
        s["start_report"]["open"] = False
        s["start_report"].update(self._no_progress())
        s["extruder"].update({"target": 0.0, "temperature": 31.4, "power": 0.0})
        s["heater_bed"].update({"target": 0.0, "temperature": 27.9, "power": 0.0})
        s["fan"].update({"speed": 0.0, "value": 0.0})
        s["exclude_object"].update({"objects": [], "current_object": None, "excluded_objects": []})
        s["toolhead"]["homed_axes"] = ""
        s["motion_report"] = dict(s.get("motion_report", {}), live_velocity=0.0,
                                  live_extruder_velocity=0.0)

    def _common_printing(self, s, progress):
        meta = self.meta[self.PRINT_FILE]
        total_layer = meta.get("layer_count") or 1666
        est = meta.get("estimated_time") or 19534
        dur = est * progress
        s["start_report"]["slicer_prep"] = float(os.environ.get("FAKE_PREP", 0))
        s["print_stats"].update({"state": "printing", "filename": self.PRINT_FILE,
                                 "print_duration": dur, "total_duration": dur + 905,
                                 "filament_used": 9100.0 * progress, "message": "",
                                 "info": {"current_layer": int(total_layer * progress),
                                          "total_layer": total_layer}})
        s["virtual_sdcard"].update({"is_active": True, "progress": progress,
                                    "file_path": "/usr/data/printer_data/gcodes/" + self.PRINT_FILE})
        s["idle_timeout"].update({"state": "Printing"})
        s["pause_resume"]["is_paused"] = False
        s["display_status"].update({"message": "", "progress": progress})
        s["start_report"]["open"] = False
        s["start_report"].update(self._no_progress())
        s["extruder"].update({"target": 220.0, "temperature": 219.8, "power": 0.42})
        s["heater_bed"].update({"target": 60.0, "temperature": 60.1, "power": 0.18})
        s["fan"].update({"speed": 1.0, "value": 1.0})
        s["toolhead"]["homed_axes"] = "xyz"
        s["gcode_move"]["homing_origin"] = [0.0, 0.0, 0.0, 0.0]
        s["motion_report"] = dict(s.get("motion_report", {}), live_velocity=187.4,
                                  live_extruder_velocity=1.82)
        s["exclude_object"].update({
            "objects": [{"name": "STRATA.STL_ID_0_COPY_0", "center": [150, 150],
                         "polygon": [[110, 110], [190, 110], [190, 190], [110, 190]]}],
            "current_object": "STRATA.STL_ID_0_COPY_0", "excluded_objects": []})

    def set_scenario(self, name):
        self.prev_status = self.status
        s = copy.deepcopy(self.base)
        self.klippy, self.klippy_msg = "ready", "Printer is ready"
        if name == "idle":
            self._common_idle(s)
        elif name == "heating":
            self._common_idle(s)
            s["extruder"].update({"target": 220.0, "temperature": 143.6, "power": 1.0})
            s["heater_bed"].update({"target": 60.0, "temperature": 48.2, "power": 1.0})
            s["toolhead"]["homed_axes"] = "xyz"
        elif name == "starting":
            # the real snapshot: START_PRINT running, its countdown on M117
            self._common_printing(s, 0.0)
            s["print_stats"].update({"print_duration": 0.0, "total_duration": 145.3,
                                     "info": {"current_layer": 0, "total_layer": 1666}})
            s["start_report"]["open"] = True
            for k in PROGRESS_KEYS:  # the deployed (old) plugin has no live status
                s["start_report"].pop(k, None)
            s["display_status"].update({"message": "Start: ~14 min left", "progress": 0.0})
            s["extruder"].update({"target": 150.0, "temperature": 150.0})
            s["fan"].update({"speed": 0.0, "value": 0.0})
            s["motion_report"].update({"live_velocity": 0.0, "live_extruder_velocity": 0.0})
        elif name == "start_live":
            # START_PRINT with the live status of the new start_report.py
            self._common_printing(s, 0.0)
            s["print_stats"].update({"print_duration": 0.0, "total_duration": 0.0,
                                     "filament_used": 0.0,
                                     "info": {"current_layer": 0, "total_layer": 1666}})
            s["extruder"].update({"target": 150.0, "temperature": 150.0})
            s["heater_bed"].update({"target": 60.0, "temperature": 60.0})
            s["fan"].update({"speed": 0.0, "value": 0.0})
            s["motion_report"].update({"live_velocity": 0.0, "live_extruder_velocity": 0.0})
            s["start_report"]["open"] = True
            s["start_report"].update(self._progress(0, 3.0))
            s["display_status"]["message"] = self._m117(0)
        elif name == "printing":
            self._common_printing(s, 0.40)
        elif name == "paused":
            self._common_printing(s, 0.40)
            s["print_stats"]["state"] = "paused"
            s["pause_resume"]["is_paused"] = True
            s["idle_timeout"]["state"] = "Ready"
            s["extruder"].update({"target": 220.0, "temperature": 219.0})
            s["motion_report"].update({"live_velocity": 0.0, "live_extruder_velocity": 0.0})
        elif name == "done":
            self._common_printing(s, 1.0)
            s["print_stats"]["state"] = "complete"
            s["virtual_sdcard"]["is_active"] = False
            s["idle_timeout"]["state"] = "Ready"  # END_PRINT has finished
            s["extruder"].update({"target": 0.0, "temperature": 96.0})
            s["heater_bed"].update({"target": 0.0, "temperature": 52.0})
        elif name == "error":
            self._common_idle(s)
            self.klippy = "shutdown"
            self.klippy_msg = ("MCU 'nozzle_mcu' shutdown: Timer too close\n"
                               "This often indicates the host computer is overloaded. Check\n"
                               "for other processes consuming excessive CPU time, high swap\n"
                               "usage, disk errors, overheating, unstable voltage, or\n"
                               "similar system problems on the host computer.")
            s["webhooks"] = {"state": "shutdown", "state_message": self.klippy_msg}
            s["print_stats"].update({"state": "error", "message": "MCU 'nozzle_mcu' shutdown"})
        elif name == "maintenance":
            # idle, with maintenance due and a bed screw warning
            self._common_idle(s)
            s["save_variables"]["variables"]["print_hours"] = 412.6
            s["save_variables"]["variables"]["maint_hours"] = {"belts": 200.1, "rods": 250.0, "pei": 300.0}
        elif name == "stress_idle":
            # worst case for the layout: hottest values, a long M117 message,
            # every maintenance item due
            self._common_idle(s)
            s["extruder"].update({"target": 300.0, "temperature": 299.6, "power": 1.0})
            s["heater_bed"].update({"target": 120.0, "temperature": 119.8, "power": 1.0})
            s["temperature_sensor chamber_temp"]["temperature"] = 65.4
            s["temperature_fan chamber_fan"]["temperature"] = 65.4  # the same thermistor
            s["display_status"]["message"] = ("Waiting for the chamber to reach 45 C "
                                              "(about 12 min) before the print starts")
            s["toolhead"]["homed_axes"] = "xyz"
            s["toolhead"]["position"] = [299.875, 299.875, 299.875, 12345.678]
            s["gcode_move"]["gcode_position"] = [299.875, 299.875, 299.875, 12345.678]
            s["save_variables"]["variables"]["print_hours"] = 9999.9
            s["save_variables"]["variables"]["maint_hours"] = {}
        elif name == "stress":
            # worst case while printing: long names, big numbers, failed checks
            self._common_printing(s, 0.999)
            f = self.STRESS_FILE
            s["print_stats"].update({"filename": f, "print_duration": 172799.0,
                                     "total_duration": 180000.0, "filament_used": 123456.7,
                                     "info": {"current_layer": 12345, "total_layer": 23456}})
            s["virtual_sdcard"]["file_path"] = "/usr/data/printer_data/gcodes/" + f
            s["display_status"]["message"] = ("First-layer check: 3 objects failed and were "
                                              "excluded, printing the rest")
            s["extruder"].update({"target": 300.0, "temperature": 299.6, "pressure_advance": 0.1234})
            s["heater_bed"].update({"target": 120.0, "temperature": 119.8})
            s["temperature_sensor chamber_temp"]["temperature"] = 65.4
            s["temperature_fan chamber_fan"]["temperature"] = 65.4
            s["gcode_move"].update({"speed_factor": 2.5, "extrude_factor": 1.25,
                                    "homing_origin": [0.0, 0.0, -0.125, 0.0]})
            s["motion_report"].update({"live_velocity": 1234.5, "live_extruder_velocity": 33.3})
            for k in ("fan_generic auxiliary", "fan_generic chamber"):
                s[k].update({"speed": 1.0})
            objs = [{"name": "BENCHY_WITH_A_VERY_LONG_NAME.STL_ID_%d_COPY_%d" % (i, i),
                     "center": [30 + 30 * (i % 8), 60 + 120 * (i // 8)],
                     "polygon": [[20 + 30 * (i % 8), 50 + 120 * (i // 8)],
                                 [40 + 30 * (i % 8), 50 + 120 * (i // 8)],
                                 [40 + 30 * (i % 8), 70 + 120 * (i // 8)],
                                 [20 + 30 * (i % 8), 70 + 120 * (i // 8)]]} for i in range(16)]
            s["exclude_object"].update({"objects": objs, "current_object": objs[5]["name"],
                                        "excluded_objects": [objs[0]["name"], objs[3]["name"]]})
        else:
            raise ValueError(name)
        self.scenario = name
        self.status = s
        self.write_start_report()

    # -- the live start (start_report.py's status while START_PRINT runs) --------
    def _start_setup(self):
        """The plan and medians from the real starts, and the steps of the
        sim's own start: the newest real record (home, soak, mesh, wipe,
        True Zero, filament, purge ...), with values that show every kind."""
        recs = []
        for line in open(os.path.join(SNAP, "print_starts.jsonl")):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("kind") == "start" and not r.get("aborted") and r.get("steps"):
                recs.append(r)
        self.start_record = copy.deepcopy(recs[-1]) if recs else {"steps": []}
        for st in self.start_record["steps"]:
            if st["id"] == "filament":
                st["values"] = {"flow": 1.04, "pa": 0.0404, "pa_src": "filament", "z_offset": -0.012}
            if st["id"] == "fl_check":
                st["msg"], st["values"] = "bare plate scanned, 1 strips", {"armed": 1}
        p = self.plugin
        self.table = p.remaining_table(recs[-30:]) if p else {}
        self.plan = p.step_plan(recs[-30:]) if p else []

    @staticmethod
    def _no_progress():
        return {"started": None, "step": None, "step_started": None, "steps": [], "plan": [],
                "expected_total": None, "remaining": None}

    def _progress(self, k, into):
        """The status after k steps of the sim's start, the running one into s old."""
        if self.plugin is None:
            return {}
        steps = self.start_record["steps"][:k]
        now = time.time()
        done_s = sum(float(st.get("dur") or 0) for st in steps)
        plan_ids = [x["id"] for x in self.plan]
        reported = [st["id"] for st in steps]
        cur = None
        if plan_ids:
            if not reported:
                cur = plan_ids[0]
            else:
                pos = -1
                for sid in reversed(reported):
                    if sid in plan_ids:
                        pos = plan_ids.index(sid)
                        break
                cur = next((sid for sid in plan_ids[pos + 1:] if sid not in reported), None)
        # remaining as the plugin keeps it: the table's value after an id's
        # first report, else the previous estimate minus the time since
        started = now - done_s - into
        rem, t_prev, seen = self.table.get("_total"), started, set()
        for st in steps:
            t = t_prev + float(st.get("dur") or 0)
            r = self.table.get(st["id"]) if st["id"] not in seen else None
            if r is None and rem is not None:
                r = max(0.0, rem - (t - t_prev))
            seen.add(st["id"])
            rem, t_prev = r, t
        return {"started": started, "step": cur, "step_started": now - into,
                "steps": [{"id": st["id"], "msg": st.get("msg") or "", "dur": float(st.get("dur") or 0),
                           "values": dict(st.get("values") or {})} for st in steps],
                "plan": [dict(x) for x in self.plan],
                "expected_total": self.table.get("_total"), "remaining": rem}

    def _m117(self, k):
        """start_report's own countdown line (what the old screen shows)."""
        steps = self.start_record["steps"][:k]
        rem = self.table.get("_total") if k == 0 else self.table.get(steps[-1]["id"])
        if rem is None:
            return ""
        if k == 0:
            return "Start: ~%d min" % max(1, -(-rem // 60))
        return "Start: <1 min left" if rem < 60 else "Start: ~%d min left" % -(-rem // 60)

    def start_step(self, k, into):
        """Patch: the live start after k steps."""
        k = max(0, min(k, len(self.start_record["steps"])))
        sr = self.status["start_report"]
        before = copy.deepcopy(sr)
        sr.update(self._progress(k, into))
        sr["open"] = True
        msg = self._m117(k)
        patch = {"start_report": diff(before, sr)}
        if self.status["display_status"].get("message") != msg:
            self.status["display_status"]["message"] = msg
            patch["display_status"] = {"message": msg}
        return patch

    def start_end(self):
        """Patch: START_PRINT ends; its record is in the log, the print runs."""
        rec = copy.deepcopy(self.start_record)
        rec["file"] = self.PRINT_FILE
        rec["time"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        with open(os.path.join(self.work, "print_starts.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")
        before = copy.deepcopy(self.status)
        sr = self.status["start_report"]
        sr["open"] = False
        sr.update(self._no_progress())
        self.status["display_status"]["message"] = ""
        self.status["print_stats"].update({"print_duration": 1.0, "info": {"current_layer": 1,
                                                                            "total_layer": 1666}})
        self.status["virtual_sdcard"]["progress"] = 0.001
        return diff(before, self.status)

    def write_start_report(self):
        """print_starts.jsonl as the start_report plugin writes it: the real
        log, plus a record (and first-layer verdicts) for the scenario print."""
        lines = open(os.path.join(SNAP, "print_starts.jsonl")).read().splitlines()
        if self.scenario == "stress":
            rec = json.loads(lines[-1])
            rec["file"] = self.STRESS_FILE
            rec["time"] = "2026-12-22T19:05:12"
            rec.setdefault("values", {})["filament"] = "PETG_Rapid_Carbon_Fibre_@K1_Max_Tuned_v2"
            for st in rec["steps"]:
                if st["id"] == "filament":
                    st["values"] = {"flow": 1.125, "pa": 0.1234, "pa_src": "filament",
                                    "z_offset": -0.125}
                if st["id"] == "touch":
                    st["values"] = dict(st.get("values", {}), result="microprobe", diff=-0.123)
                    st["msg"] = "nozzle touch rejected 3 times (spread 0.087 mm), used the Microprobe"
            lines.append(json.dumps(rec))
            lines.append(json.dumps({
                "kind": "first_layer", "time": "2026-12-22T19:21:40", "file": self.STRESS_FILE,
                "verdicts": dict({"OBJ_%d" % i: "ok" for i in range(11)},
                                 OBJ_11="borderline", OBJ_12="borderline", OBJ_13="failed",
                                 OBJ_14="failed", OBJ_15="failed"),
                "excluded": ["OBJ_13", "OBJ_14", "OBJ_15"], "paused": False,
                "nothing_stuck": False}))
        elif self.scenario in ("printing", "paused", "done"):
            rec = json.loads(lines[-1])
            rec["file"] = self.PRINT_FILE
            rec["time"] = "2026-12-22T19:05:12"
            for st in rec["steps"]:
                if st["id"] == "fl_check":
                    st["msg"], st["values"] = "", {"armed": 1}
                if st["id"] == "filament":
                    st["values"] = {"flow": 1.04, "pa": 0.0404, "pa_src": "filament",
                                    "z_offset": -0.012}
            lines.append(json.dumps(rec))
            lines.append(json.dumps({
                "kind": "first_layer", "time": "2026-12-22T19:21:40", "file": self.PRINT_FILE,
                "verdicts": {"STRATA.STL_ID_0_COPY_0": "ok"}, "excluded": [], "paused": False,
                "nothing_stuck": False}))
        with open(os.path.join(self.work, "print_starts.jsonl"), "w") as f:
            f.write("\n".join(lines) + "\n")

    # -- RPC --------------------------------------------------------------------
    def query(self, objs):
        out = {}
        for name in objs:
            if name in self.status:
                out[name] = self.status[name]
            elif name in self.macros:
                out[name] = self.macros[name]
            else:
                out[name] = {}
        return out

    def rpc(self, method, params):
        self.history.append({"t": time.time(), "method": method, "params": params})
        if method == "printer.objects.list":
            return {"objects": self.objects}
        if method == "printer.info":
            info = dict(self.printer_info)
            info.update({"state": self.klippy, "state_message": self.klippy_msg})
            return info
        if method == "server.info":
            info = dict(self.server_info)
            info["klippy_state"] = self.klippy
            return info
        if method == "server.files.roots":
            return [{"name": "gcodes", "path": os.path.join(SNAP, "thumbs"), "permissions": "rw"},
                    {"name": "config", "path": self.work, "permissions": "rw"},
                    {"name": "logs", "path": self.work, "permissions": "r"}]
        if method == "printer.objects.subscribe":
            return {"eventtime": time.monotonic(), "status": self.query((params or {}).get("objects", {}))}
        if method == "printer.objects.query":
            return {"eventtime": time.monotonic(), "status": self.query((params or {}).get("objects", {}))}
        if method == "server.files.list":
            return self.files
        if method == "server.files.metadata":
            fn = (params or {}).get("filename")
            m = self.meta.get(fn)
            if m is None:
                m = {"filename": fn, "size": 1000, "modified": time.time(), "estimated_time": 3600,
                     "thumbnails": []}
            return m
        if method == "server.history.list":
            jobs = self.jobs
            if self.scenario in ("done", "idle", "maintenance", "stress_idle"):
                # the scenario print as the newest finished job
                meta = self.meta.get(self.PRINT_FILE, {})
                jobs = [{"job_id": "0000F3", "filename": self.PRINT_FILE, "status": "completed",
                         "start_time": time.time() - 20000, "end_time": time.time() - 1800,
                         "print_duration": 19534.0, "total_duration": 20440.0,
                         "filament_used": 9100.0, "metadata": meta, "exists": True}] + \
                    [j for j in jobs if j.get("status") != "in_progress"]
            limit = int((params or {}).get("limit", 50))
            return {"count": len(jobs), "jobs": jobs[:limit]}
        if method == "server.gcode_store":
            return {"gcode_store": []}
        if method in ("printer.gcode.script", "printer.print.start", "printer.print.pause",
                      "printer.print.resume", "printer.print.cancel", "printer.emergency_stop",
                      "printer.firmware_restart", "printer.restart"):
            return "ok"
        return "ok"

    def apply_script(self, script):
        """Echo a few effects so toggles look alive. Returns status patch."""
        patch = {}
        for line in script.splitlines():
            parts = line.strip().split()
            if not parts:
                continue
            cmd = parts[0].upper()
            kv = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
            if cmd == "G28":
                self.status["toolhead"]["homed_axes"] = "xyz"
                patch["toolhead"] = {"homed_axes": "xyz"}
            elif cmd == "SET_PIN" and "PIN" in kv:
                name = "output_pin " + kv["PIN"]
                if name in self.status:
                    v = float(kv.get("VALUE", 0))
                    self.status[name]["value"] = v
                    patch[name] = {"value": v}
            elif cmd == "NOTIFY_ENABLE":
                v = int(kv.get("ENABLE", "1"))
                self.status["save_variables"]["variables"]["notify_enabled"] = v
                patch["save_variables"] = {"variables": self.status["save_variables"]["variables"]}
            elif cmd == "MAINTENANCE_DONE":
                v = self.status["save_variables"]["variables"]
                done = dict(v.get("maint_hours") or {})
                for k in ("belts", "rods", "pei"):
                    if kv.get("ITEM", "").lower() in (k, "all"):
                        done[k] = v.get("print_hours", 0)
                v["maint_hours"] = done
                patch["save_variables"] = {"variables": v}
        return patch


class Server:
    def __init__(self, world, port):
        self.world = world
        self.port = port
        self.clients = set()

    async def handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except Exception:
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        method, path, _ = lines[0].split(" ", 2)
        headers = {}
        for l in lines[1:]:
            if ":" in l:
                k, v = l.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if headers.get("upgrade", "").lower() == "websocket":
            await self.websocket(reader, writer, headers)
            return
        await self.http(writer, method, path)

    async def http(self, writer, method, path):
        url = urllib.parse.urlparse(path)
        q = dict(urllib.parse.parse_qsl(url.query))
        body, ctype, code = b"", "application/json", 200
        if url.path == "/sim/scenario":
            self.world.set_scenario(q.get("name", "idle"))
            await self.push_scenario()
            body = json.dumps({"scenario": self.world.scenario}).encode()
        elif url.path == "/sim/fail":
            # the next script starting with prefix gets a Klipper error reply
            if not hasattr(self.world, "fail"):
                self.world.fail = {}
            self.world.fail[q.get("prefix", "")] = q.get("msg", "error")
            body = b"{}"
        elif url.path == "/sim/start":
            w = self.world
            if q.get("play"):
                asyncio.ensure_future(self.play_start(float(q["play"])))
            elif q.get("end"):
                await self.patch(w.start_end())
            else:
                await self.patch(w.start_step(int(q.get("step", 0)), float(q.get("into", 0))))
            body = b"{}"
        elif url.path == "/sim/camera":
            self.world.camera = q.get("mode", "ok")
            body = b"{}"
        elif url.path in ("/webcam/", "/webcam") and q.get("action") == "snapshot":
            mode = self.world.camera
            self.world.history.append({"t": time.time(), "method": "camera", "params": {"mode": mode}})
            if mode == "slow":
                await asyncio.sleep(12)
            if mode == "fail":
                code, body = 500, b"camera error"
                ctype = "text/plain"
            elif mode == "garbage":
                body, ctype = b"\xff\xd8\xff\xe0not a jpeg at all" * 64, "image/jpeg"
            else:
                body, ctype = open(os.path.join(SNAP, "camera.jpg"), "rb").read(), "image/jpeg"
        elif url.path == "/sim/log":
            body = json.dumps(self.world.history, indent=1).encode()
        elif url.path == "/sim/console":
            await self.broadcast({"jsonrpc": "2.0", "method": "notify_gcode_response",
                                  "params": [q.get("msg", "")]})
            body = b"{}"
        elif url.path.startswith("/server/files/gcodes/"):
            rel = urllib.parse.unquote(url.path[len("/server/files/gcodes/"):])
            p = os.path.normpath(os.path.join(SNAP, "thumbs", rel))
            if p.startswith(os.path.join(SNAP, "thumbs")) and os.path.isfile(p):
                body, ctype = open(p, "rb").read(), "image/png"
            else:
                code, body = 404, b"{}"
        else:
            code, body = 404, b"{}"
        writer.write(("HTTP/1.1 %d X\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
                      "Connection: close\r\n\r\n" % (code, ctype, len(body))).encode() + body)
        await writer.drain()
        writer.close()

    async def patch(self, patch):
        if patch:
            await self.broadcast({"jsonrpc": "2.0", "method": "notify_status_update",
                                  "params": [patch, time.monotonic()]})

    async def play_start(self, per_step):
        """The whole start, one step every per_step s, then the print."""
        w = self.world
        if w.scenario != "start_live":
            w.set_scenario("start_live")
            await self.push_scenario()
        for k in range(len(w.start_record["steps"]) + 1):
            await self.patch(w.start_step(k, 0.0))
            await asyncio.sleep(per_step)
        await self.patch(w.start_end())

    async def push_scenario(self):
        w = self.world
        if w.klippy != "ready":
            self.was_down = True
            await self.broadcast({"jsonrpc": "2.0", "method": "notify_klippy_shutdown"})
            return
        # like Moonraker: only what changed since the last scenario
        if getattr(self, "was_down", False):
            self.was_down = False
            await self.broadcast({"jsonrpc": "2.0", "method": "notify_klippy_ready"})
            return
        patch = diff(w.prev_status, w.status)
        if patch:
            await self.broadcast({"jsonrpc": "2.0", "method": "notify_status_update",
                                  "params": [patch, time.monotonic()]})

    async def broadcast(self, msg):
        data = json.dumps(msg).encode()
        for c in list(self.clients):
            try:
                self.send_frame(c, data)
                await c.drain()
            except Exception:
                self.clients.discard(c)

    @staticmethod
    def send_frame(writer, data, opcode=1):
        n = len(data)
        if n < 126:
            hdr = struct.pack("!BB", 0x80 | opcode, n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x80 | opcode, 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x80 | opcode, 127, n)
        writer.write(hdr + data)

    async def websocket(self, reader, writer, headers):
        key = headers.get("sec-websocket-key", "")
        acc = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
        await writer.drain()
        self.clients.add(writer)
        try:
            while True:
                b1, b2 = await reader.readexactly(2)
                opcode = b1 & 0x0F
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", await reader.readexactly(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", await reader.readexactly(8))[0]
                mask = await reader.readexactly(4) if b2 & 0x80 else b"\0\0\0\0"
                payload = bytearray(await reader.readexactly(n))
                for i in range(n):
                    payload[i] ^= mask[i % 4]
                if opcode == 8:
                    break
                if opcode == 9:
                    self.send_frame(writer, bytes(payload), 10)
                    await writer.drain()
                    continue
                if opcode != 1:
                    continue
                await self.on_message(writer, json.loads(payload.decode()))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    # console replies of the read-only commands (made up for the screenshots;
    # the real macros word them differently)
    REPLIES = {
        "LIDAR_STATUS": ["LiDAR: driver direct, firmware 1.0.18, module 44.0 C",
                         "LiDAR: exposure 4000, stream mode 0, timing direct (saved)"],
        "CALIBRATION_STATUS": ["Forced calibration: on", "  shaper: every 200 h, due in 95 h",
                               "  twist: every 300 h, due in 195 h", "  heaters: never counted, due"],
        "FILAMENT_STATUS": ["Filament PLA_Silk_Shine_@K1_Max_Tuned|0.4: flow 1.04, PA 0.0404 (LiDAR)",
                            "  Z offset -0.012 (learned), line ramp none"],
        "NOTIFY_TEST": ["Test notification sent (info); nothing arrived: see moonraker.log"],
    }
    # long commands: busy for this long, with console lines on the way
    SLOW = {"LIDAR_MESH": 6.0, "TRUE_ZERO_TOUCH": 5.0, "NOZZLE_DEEP_CLEAN": 4.0,
            "ADAPTIVE_GLASS_SOAK": 4.0, "SCREWS_TILT_TOUCH": 4.0, "LIDAR_MESH_CALIBRATION": 8.0,
            "LIDAR_PA_CALIBRATION": 6.0}

    async def slow_script(self, writer, mid, script, cmd):
        w = self.world
        w.status["idle_timeout"]["state"] = "Printing"
        await self.broadcast({"jsonrpc": "2.0", "method": "notify_status_update",
                              "params": [{"idle_timeout": {"state": "Printing"}}, time.monotonic()]})
        steps = ["Homing", "LiDAR: scanning row 12/51", "LiDAR: scanning row 38/51", "Fitting"]
        n = len(steps)
        for i, line in enumerate(steps):
            await asyncio.sleep(self.SLOW[cmd] / n)
            await self.broadcast({"jsonrpc": "2.0", "method": "notify_gcode_response",
                                  "params": ["// " + cmd + ": " + line]})
        w.status["idle_timeout"]["state"] = "Ready"
        await self.broadcast({"jsonrpc": "2.0", "method": "notify_status_update",
                              "params": [{"idle_timeout": {"state": "Ready"}}, time.monotonic()]})
        self.send_frame(writer, json.dumps({"jsonrpc": "2.0", "result": "ok", "id": mid}).encode())
        await writer.drain()

    async def on_message(self, writer, msg):
        w = self.world
        method, params, mid = msg.get("method"), msg.get("params"), msg.get("id")
        if method == "printer.gcode.script":
            script = (params or {}).get("script", "")
            words = [ln.strip().split(" ")[0].upper() for ln in script.splitlines() if ln.strip()]
            cmd = next((c for c in words if c in self.SLOW), words[0] if words else "")
            w.history.append({"t": time.time(), "method": method, "params": params})
            # Moonraker does not echo a script back into notify_gcode_response
            # (Fluidd prints the command itself), so neither does the fake
            for prefix, err in list(getattr(w, "fail", {}).items()):
                if script.startswith(prefix):
                    del w.fail[prefix]
                    self.send_frame(writer, json.dumps({"jsonrpc": "2.0", "id": mid,
                                    "error": {"code": 400, "message": err}}).encode())
                    await writer.drain()
                    return
            for line in self.REPLIES.get(cmd, []):
                await self.broadcast({"jsonrpc": "2.0", "method": "notify_gcode_response",
                                      "params": ["// " + line]})
            patch = w.apply_script(script)
            if patch:
                await self.broadcast({"jsonrpc": "2.0", "method": "notify_status_update",
                                      "params": [patch, time.monotonic()]})
            if cmd in self.SLOW and mid is not None:
                asyncio.ensure_future(self.slow_script(writer, mid, script, cmd))
                return
            if mid is not None:
                self.send_frame(writer, json.dumps({"jsonrpc": "2.0", "result": "ok", "id": mid}).encode())
                await writer.drain()
            return
        result = w.rpc(method, params)
        if mid is not None:
            self.send_frame(writer, json.dumps({"jsonrpc": "2.0", "result": result, "id": mid}).encode())
            await writer.drain()
        if method == "printer.gcode.script":
            script = (params or {}).get("script", "")
            await self.broadcast({"jsonrpc": "2.0", "method": "notify_gcode_response",
                                  "params": ["// fake moonraker: " + script.replace("\n", " | ")]})
            patch = w.apply_script(script)
            if patch:
                await self.broadcast({"jsonrpc": "2.0", "method": "notify_status_update",
                                      "params": [patch, time.monotonic()]})

    async def main(self):
        srv = await asyncio.start_server(self.handle, "127.0.0.1", self.port)
        print("fake moonraker on 127.0.0.1:%d scenario %s" % (self.port, self.world.scenario),
              flush=True)
        async with srv:
            await srv.serve_forever()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7199)
    ap.add_argument("--scenario", default="idle")
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    w = World(a.work)
    w.set_scenario(a.scenario)
    asyncio.run(Server(w, a.port).main())


if __name__ == "__main__":
    main()
