"""start_report: start countdown on the screen, status today (FG7).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_start_report.py
"""
import datetime
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.klippy_stub import FakeConfig, FakePrinter, command_error
from tests.test_plugins_fakes import ScriptedGCode, load

RUNS = [(60, 300, 600), (80, 320, 700), (70, 310, 650)]


def record(ts, ids=("heat", "mesh", "purge"), **extra):
    steps, last = [], 0
    for sid, t in zip(ids, ts):
        steps.append({"id": sid, "t": t, "dur": t - last, "msg": "",
                      "values": {}})
        last = t
    r = {"kind": "start", "time": "2026-12-20T10:00:00", "file": "a.gcode",
         "values": {}, "steps": steps}
    r.update(extra)
    return r


class Rig:
    def __init__(self, records=(), m117=True):
        self.mod = load("start_report")
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "print_starts.jsonl")
        if records:
            with open(self.path, "w") as f:
                for r in records:
                    f.write((r if isinstance(r, str) else json.dumps(r))
                            + "\n")
        self.gcode = ScriptedGCode()
        if m117:
            self.gcode.register_command("M117", lambda gcmd: None)
        self.printer = FakePrinter(gcode=self.gcode)
        self.reactor = self.printer.reactor
        self.sr = self.mod.load_config(
            FakeConfig({"path": self.path}, self.printer,
                       name="start_report"))
        self.printer.send_event("klippy:ready")

    def m117(self):
        return self.gcode.lines_starting("M117")

    def run(self, ts=(70, 310, 650), ids=("heat", "mesh", "purge")):
        self.sr.begin()
        last = 0
        for sid, t in zip(ids, ts):
            self.reactor.advance(t - last)
            last = t
            self.sr.step(sid)
        return self.sr.end()


class TestTables(unittest.TestCase):
    def setUp(self):
        self.mod = load("start_report")

    def test_remaining_table_medians(self):
        recs = [record(ts) for ts in RUNS]
        recs.append(record((10, 20), aborted=True))
        # Ruling (see the batch report): purge is the last step of every
        # record, so total - t is 0 there (the brief said 50)
        self.assertEqual(self.mod.remaining_table(recs),
                         {"_total": 650, "heat": 580, "mesh": 340,
                          "purge": 0})

    def test_remaining_table_first_occurrence(self):
        recs = [record((60, 100, 300, 600),
                       ids=("heat", "touch", "touch", "purge"))
                for _ in range(3)]
        self.assertEqual(self.mod.remaining_table(recs)["touch"], 500)

    def test_remaining_table_under_three(self):
        recs = [record(ts) for ts in RUNS[:2]]
        self.assertEqual(self.mod.remaining_table(recs), {})
        recs = [record(ts) for ts in RUNS] + [record((5, 8), ids=("x", "y"))]
        t = self.mod.remaining_table(recs)
        self.assertNotIn("x", t)
        # totals 8, 600, 650, 700
        self.assertEqual(t["_total"], (600 + 650) / 2.0)

    def test_remaining_table_bad_steps(self):
        recs = [record(ts) for ts in RUNS]
        recs[0]["steps"].append({"id": "junk", "t": "x"})
        recs.append({"kind": "start", "steps": "nope"})
        self.assertEqual(self.mod.remaining_table(recs)["heat"], 580)

    def test_load_history_tail(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "h.jsonl")
        with open(path, "w") as f:
            for i in range(40):
                f.write(json.dumps(record((i + 1, i + 2), file="f%d" % i))
                        + "\n")
                if i == 20:
                    f.write("garbage {\n")
                    f.write(json.dumps(record((1, 2), aborted=True)) + "\n")
                    f.write(json.dumps({"kind": "first_layer", "x": 1})
                            + "\n")
                    f.write(json.dumps(record(())) + "\n")   # no steps
        h = self.mod.load_history(path)
        self.assertEqual(len(h), 30)
        self.assertEqual(h[-1]["file"], "f39")
        self.assertEqual(h[0]["file"], "f10")
        self.assertFalse(any(r.get("aborted") for r in h))

    def test_load_history_small_tail(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "h.jsonl")
        with open(path, "w") as f:
            for i in range(40):
                f.write(json.dumps(record((1, 2), file="f%d" % i)) + "\n")
        h = self.mod.load_history(path, max_records=30, tail_bytes=1000)
        self.assertTrue(0 < len(h) < 30)
        self.assertEqual(h[-1]["file"], "f39")   # partial first line dropped

    def test_load_history_reads_rotated_file(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "h.jsonl")
        with open(path + ".1", "w") as f:
            for i in range(3):
                f.write(json.dumps(record((1, 2), file="old%d" % i)) + "\n")
        with open(path, "w") as f:
            f.write(json.dumps(record((1, 2), file="new")) + "\n")
        h = self.mod.load_history(path)
        self.assertEqual([r["file"] for r in h],
                         ["old0", "old1", "old2", "new"])

    def test_load_history_missing(self):
        self.assertEqual(self.mod.load_history("/nonexistent/x.jsonl"), [])


class TestCountdown(unittest.TestCase):
    def rig(self, *a, **kw):
        r = Rig(*a, **kw)
        self.addCleanup(shutil.rmtree, r.tmp)
        return r

    def test_step_sends_m117(self):
        r = self.rig([record(ts) for ts in RUNS])
        r.sr.begin()
        self.assertEqual(r.m117(), ["M117 Start: ~11 min"])
        r.reactor.advance(60)
        r.sr.step("heat")
        self.assertEqual(r.m117()[-1], "M117 Start: ~10 min left")
        r.reactor.advance(300)
        r.sr.step("purge")
        self.assertEqual(r.m117()[-1], "M117 Start: <1 min left")
        # an unknown step sends nothing
        r.sr.step("other")
        self.assertEqual(len(r.m117()), 3)
        # the steps were recorded as before
        self.assertEqual([s["id"] for s in r.sr.record["steps"]],
                         ["heat", "purge", "other"])

    def test_no_m117_without_begin(self):
        r = self.rig([record(ts) for ts in RUNS])
        r.sr.step("heat")       # a manual LIDAR_BED_MESH opens a record
        self.assertEqual(r.m117(), [])
        self.assertEqual(len(r.sr.record["steps"]), 1)
        r.sr.end()
        self.assertEqual(r.m117(), [])

    def test_no_m117_under_three_records(self):
        r = self.rig([record(ts) for ts in RUNS[:2]])
        r.sr.begin()
        r.sr.step("heat")
        r.sr.end()
        self.assertEqual(r.m117(), [])

    def test_no_m117_command(self):
        r = self.rig([record(ts) for ts in RUNS], m117=False)
        r.sr.begin()
        r.sr.step("heat")
        r.sr.end()
        self.assertEqual(r.m117(), [])
        self.assertEqual(len(r.sr.history), 4)

    def test_m117_failure_disables_countdown(self):
        r = self.rig([record(ts) for ts in RUNS])

        def fail(line):
            raise command_error("display gone")
        r.gcode.on("M117", fail)
        with mock.patch.object(r.mod.logging, "exception") as lex:
            r.sr.begin()
            r.reactor.advance(60)
            r.sr.step("heat")
            r.sr.end()
            r.sr.begin()
            r.sr.step("heat")
        self.assertEqual(r.m117(), ["M117 Start: ~11 min"])
        self.assertEqual(lex.call_count, 1)
        # the steps are still recorded
        self.assertEqual([s["id"] for s in r.sr.record["steps"]], ["heat"])

    def test_end_clears_and_learns(self):
        r = self.rig([record(ts) for ts in RUNS[:2]])
        r.run()                              # the third record
        self.assertEqual(r.m117(), [])
        self.assertEqual(len(r.sr.history), 3)
        self.assertEqual(r.sr.table["heat"], 580)
        r.sr.begin()
        self.assertEqual(r.m117(), ["M117 Start: ~11 min"])
        r.reactor.advance(60)
        r.sr.step("heat")
        r.sr.end()
        self.assertEqual(r.m117()[-1], "M117")
        self.assertEqual(len(r.sr.history), 4)
        # written to the file as well
        with open(r.path) as f:
            self.assertEqual(len(f.read().splitlines()), 4)

    def test_aborted_not_learned(self):
        r = self.rig([record(ts) for ts in RUNS])
        r.sr.begin()
        r.sr.step("heat")
        r.sr.begin()            # the first one is written as aborted
        self.assertEqual(len(r.sr.history), 3)

    def test_history_kept_at_30(self):
        r = self.rig([record(ts) for ts in RUNS * 10])
        self.assertEqual(len(r.sr.history), 30)
        r.run()
        self.assertEqual(len(r.sr.history), 30)

    def test_status_today(self):
        r = self.rig()
        st = r.sr.get_status(r.reactor.monotonic())
        self.assertRegex(st["today"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(st["today"], datetime.date.today().isoformat())


# FG7b: the live start progress in the status (fields the screen counts down
# from). History: heat, touch (twice: a retry), purge; "tilt" in 2 records only
PLAN_RUNS = [(60, 300, 400, 600), (80, 320, 430, 700), (70, 310, 420, 650)]
PLAN_IDS = ("heat", "touch", "touch", "purge")
PROGRESS_KEYS = ("started", "step", "step_started", "steps", "plan",
                 "expected_total", "remaining")


def plan_history():
    recs = [record(ts, ids=PLAN_IDS) for ts in PLAN_RUNS]
    for r in recs[:2]:      # an optional step, seen in fewer than 3 records
        r["steps"].insert(1, {"id": "tilt", "t": r["steps"][0]["t"],
                              "dur": 0.2, "msg": "", "values": {}})
    return recs


class TestProgressStatus(unittest.TestCase):
    def rig(self, *a, **kw):
        r = Rig(*a, **kw)
        self.addCleanup(shutil.rmtree, r.tmp)
        self.wall = [5000.0]
        p = mock.patch.object(r.mod, "_wall", lambda: self.wall[0])
        p.start()
        self.addCleanup(p.stop)
        return r

    def status(self, r):
        return r.sr.get_status(r.reactor.monotonic())

    def advance(self, r, secs):
        r.reactor.advance(secs)
        self.wall[0] += secs

    def test_slicer_prep_stays_through_the_print(self):
        r = self.rig()
        self.assertEqual(self.status(r)["slicer_prep"], 0.0)
        r.sr.begin(prep=600.0)
        self.assertEqual(self.status(r)["slicer_prep"], 600.0)
        r.sr.step("purge")
        r.sr.end()
        self.assertEqual(self.status(r)["slicer_prep"], 600.0)
        for bad in ("", "x", -5, 1e9, float("nan")):
            r.sr.begin(prep=bad)
            self.assertEqual(self.status(r)["slicer_prep"], 0.0, bad)
        r.sr.begin()        # a file without PREP=
        self.assertEqual(self.status(r)["slicer_prep"], 0.0)

    def test_step_plan_order_and_dur(self):
        mod = load("start_report")
        plan = mod.step_plan(plan_history())
        # tilt is in 2 records only; touch's dur is the sum of both touches
        self.assertEqual(plan, [{"id": "heat", "dur": 70.0},
                                {"id": "touch", "dur": 350.0},
                                {"id": "purge", "dur": 230.0}])

    def test_step_plan_ties_and_under_three(self):
        mod = load("start_report")
        self.assertEqual(mod.step_plan(plan_history()[:2]), [])
        self.assertEqual(mod.step_plan([]), [])
        # same median index (0.5): the one with more time left comes first
        # (z 89.5 s, b 50 s), not the id order
        recs = [record((10, 90, 100), ids=("z", "b", "end")),
                record((10, 90, 100), ids=("z", "b", "end")),
                record((10, 11, 100), ids=("b", "z", "end")),
                record((10, 11, 100), ids=("b", "z", "end"))]
        self.assertEqual([p["id"] for p in mod.step_plan(recs)],
                         ["z", "b", "end"])
        recs = [record((10, 20, 30), ids=("x", "b", "y")),
                record((10, 20, 30), ids=("x", "b", "y")),
                record((10, 20, 30), ids=("x", "y", "b")),
                record((10, 20, 30), ids=("x", "y", "b"))]
        # b and y: median index 1.5 both; remaining b 5.0 vs y 5.0 -> id
        self.assertEqual([p["id"] for p in mod.step_plan(recs)],
                         ["x", "b", "y"])

    def test_step_gone_from_the_start_leaves_the_plan(self):
        # a step no recent start had is not expected any more (the pre-wipe
        # touch, dropped 2026-12-23): the screen would wait for it
        mod = load("start_report")
        old = [record((10, 20, 30), ids=("mesh", "prewipe", "touch"))
               for _ in range(5)]
        new = [record((10, 20), ids=("mesh", "touch")) for _ in range(3)]
        self.assertEqual([p["id"] for p in mod.step_plan(old + new[:2])],
                         ["mesh", "prewipe", "touch"])
        self.assertEqual([p["id"] for p in mod.step_plan(old + new)],
                         ["mesh", "touch"])

    def test_times_from_the_last_10_starts(self):
        # a start that got shorter shows after 6 prints, not after 16
        mod = load("start_report")
        recs = [record((60, 600), ids=("heat", "end"))] * 20 + \
            [record((60, 400), ids=("heat", "end"))] * 6
        self.assertEqual(mod.remaining_table(recs),
                         {"_total": 400, "heat": 340, "end": 0})
        self.assertEqual(mod.step_plan(recs)[1], {"id": "end", "dur": 340.0})

    def test_no_record_no_progress(self):
        r = self.rig(plan_history())
        st = self.status(r)
        self.assertEqual([st[k] for k in PROGRESS_KEYS],
                         [None, None, None, [], [], None, None])
        self.assertEqual([p["id"] for p in r.sr.plan],
                         ["heat", "touch", "purge"])

    def test_fields_through_a_start(self):
        r = self.rig(plan_history())
        r.sr.begin(profile="P")
        st = self.status(r)
        self.assertTrue(st["open"])
        self.assertEqual(st["started"], 5000.0)
        self.assertEqual(st["step_started"], 5000.0)
        self.assertEqual(st["step"], "heat")
        self.assertEqual(st["steps"], [])
        self.assertEqual([p["id"] for p in st["plan"]],
                         ["heat", "touch", "purge"])
        self.assertEqual(st["expected_total"], 650)
        self.assertEqual(st["remaining"], 650)

        self.advance(r, 60)
        r.sr.step("heat", "warm", target=60)
        st = self.status(r)
        self.assertEqual(st["started"], 5000.0)
        self.assertEqual(st["step_started"], 5060.0)
        self.assertEqual(st["step"], "touch")
        self.assertEqual(st["steps"], [{"id": "heat", "msg": "warm",
                                        "dur": 60.0,
                                        "values": {"target": 60}}])
        self.assertEqual(st["remaining"], 580)          # 640 650 590 -> 580
        self.assertEqual(st["expected_total"], 650)

        self.advance(r, 240)
        r.sr.step("touch", result="retry")
        st = self.status(r)
        # the second touch is no new plan step: purge is next
        self.assertEqual(st["step"], "purge")
        self.advance(r, 100)
        r.sr.step("touch", result="nozzle", diff=0.007)
        st = self.status(r)
        self.assertEqual([s["id"] for s in st["steps"]],
                         ["heat", "touch", "touch"])
        self.assertEqual(st["steps"][2]["values"],
                         {"result": "nozzle", "diff": 0.007})
        self.assertEqual(st["step"], "purge")
        self.assertEqual(st["step_started"], 5400.0)
        # a repeated touch: the estimate from the first one runs on
        self.assertEqual(st["remaining"], 240)

        self.advance(r, 250)
        r.sr.step("purge")
        st = self.status(r)
        self.assertIsNone(st["step"])          # nothing left
        self.assertEqual(st["remaining"], 0)
        self.advance(r, 30)
        r.sr.step("maintenance")               # unknown to the table
        st = self.status(r)
        self.assertEqual(st["remaining"], 0)   # 0 - 30 s, never below 0
        self.assertIsNone(st["step"])
        self.assertEqual(st["started"], 5000.0)

        r.sr.end()
        st = self.status(r)
        self.assertFalse(st["open"])
        self.assertEqual([st[k] for k in PROGRESS_KEYS],
                         [None, None, None, [], [], None, None])

    def test_planned_step_that_never_comes_is_skipped(self):
        r = self.rig(plan_history())
        r.sr.begin()
        r.sr.step("other")                  # not in the plan
        self.assertEqual(self.status(r)["step"], "heat")
        r.sr.step("touch")                  # heat never came
        st = self.status(r)
        self.assertEqual(st["step"], "purge")
        self.assertEqual(st["remaining"], 340)

    def test_unknown_id_keeps_the_countdown(self):
        r = self.rig(plan_history())
        r.sr.begin()                        # remaining 650 (the total)
        self.advance(r, 50)
        r.sr.step("tilt")                   # no table entry
        st = self.status(r)
        self.assertEqual(st["remaining"], 600)
        self.assertEqual(st["step_started"], 5050.0)
        self.advance(r, 20)
        r.sr.step("heat")                   # known again: the table's value
        self.assertEqual(self.status(r)["remaining"], 580)

    def test_stray_step_record(self):
        r = self.rig(plan_history())
        r.sr.step("mesh", source="lidar")   # a manual LIDAR_BED_MESH
        st = self.status(r)
        self.assertTrue(st["open"])
        self.assertEqual(st["steps"], [{"id": "mesh", "msg": "", "dur": 0.0,
                                        "values": {"source": "lidar"}}])
        for k in ("started", "step", "step_started", "expected_total",
                  "remaining"):
            self.assertIsNone(st[k], k)
        r.sr.end()
        self.assertEqual(self.status(r)["steps"], [])

    def test_no_history(self):
        r = self.rig()
        r.sr.begin()
        st = self.status(r)
        self.assertEqual(st["started"], 5000.0)
        self.assertEqual(st["plan"], [])
        self.assertIsNone(st["step"])
        self.assertIsNone(st["expected_total"])
        self.assertIsNone(st["remaining"])
        self.advance(r, 12)
        r.sr.step("heat")
        st = self.status(r)
        self.assertEqual(st["step_started"], 5012.0)
        self.assertEqual([s["id"] for s in st["steps"]], ["heat"])
        self.assertIsNone(st["step"])

    def test_published_values_never_change_in_place(self):
        r = self.rig(plan_history())
        r.sr.begin()
        r.sr.step("heat")
        st1 = self.status(r)
        st1b = self.status(r)
        # no change: the same objects (nothing rebuilt per query)
        self.assertIs(st1["steps"], st1b["steps"])
        self.assertIs(st1["plan"], st1b["plan"])
        old = json.loads(json.dumps(st1["steps"]))
        r.sr.step("touch", result="nozzle")
        st2 = self.status(r)
        self.assertIsNot(st1["steps"], st2["steps"])
        self.assertEqual(st1["steps"], old)             # the old one intact
        self.assertEqual(st1["step"], "touch")
        self.assertEqual(len(st2["steps"]), 2)
        r.sr.end()
        self.assertEqual(st2["steps"][1]["id"], "touch")
        self.assertEqual(len(st2["steps"]), 2)

    def test_values_are_json_safe(self):
        r = self.rig()
        r.sr.begin()
        r.sr.step("x", "m", Big=[1, 2], obj={"a": 1}, nan=float("nan"),
                  inf=float("inf"), ok=1.5, flag=True, none=None, s="t")
        v = self.status(r)["steps"][0]["values"]
        self.assertEqual(v, {"big": "[1, 2]", "obj": "{'a': 1}",
                             "nan": "nan", "inf": "inf", "ok": 1.5,
                             "flag": True, "none": None, "s": "t"})
        json.loads(json.dumps(self.status(r), allow_nan=False))
        # the record keeps the raw values (the log and the block as before)
        self.assertEqual(r.sr.record["steps"][0]["values"]["big"], [1, 2])

    def test_learns_plan_at_end(self):
        r = self.rig(plan_history()[:2])
        self.assertEqual(r.sr.plan, [])
        r.sr.begin()
        self.assertIsNone(self.status(r)["step"])
        for sid, t in zip(PLAN_IDS, (70, 310, 420, 650)):
            r.sr.step(sid)
        r.sr.end()
        self.assertEqual([p["id"] for p in r.sr.plan],
                         ["heat", "touch", "purge"])
        r.sr.begin()
        st = self.status(r)
        self.assertEqual(st["step"], "heat")
        self.assertEqual(st["plan"], r.sr.plan)
        self.assertIsNot(st["plan"], r.sr.plan)

    def test_begin_over_open_record(self):
        r = self.rig(plan_history())
        r.sr.begin()
        r.sr.step("heat")
        self.advance(r, 30)
        r.sr.begin()            # the old one is written as aborted
        st = self.status(r)
        self.assertEqual(st["steps"], [])
        self.assertEqual(st["started"], 5030.0)
        self.assertEqual(st["step"], "heat")
        self.assertEqual(st["remaining"], 650)

    def test_m117_countdown_unchanged(self):
        r = self.rig([record(ts) for ts in RUNS])
        r.sr.begin()
        self.advance(r, 60)
        r.sr.step("heat")
        self.assertEqual(r.m117(), ["M117 Start: ~11 min",
                                    "M117 Start: ~10 min left"])
        self.assertEqual(self.status(r)["remaining"], 580)


if __name__ == "__main__":
    unittest.main()
