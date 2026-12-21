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


if __name__ == "__main__":
    unittest.main()
