#!/usr/bin/env python3
"""CPU of the 2026-12-23 features against the states they replace, in the
simulator: measure_features.py BINARY WORKDIR [REPEATS]

Windows (MEASURE_SECS each, default 60): idle Home vs the idle clock on
screen; a print on the print status page vs a live print start there (its
1 s countdown) and on Printer > Overview; the print-done page with its
photo. Only ratios mean anything for the K1's MIPS CPU."""
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from measure import window  # noqa: E402
from simlib import Sim  # noqa: E402

SECS = int(os.environ.get("MEASURE_SECS", "60"))
CFG = {"k1max": {"start_report_path": "{work}/print_starts.jsonl"}}


def get(s, path):
    urllib.request.urlopen("http://127.0.0.1:%d%s" % (s.port, path), timeout=20).read()


def run(binary, work):
    r = {}
    with Sim(binary, work + "/a", scenario="idle", extra_cfg=CFG) as s:
        s.wait(3000)
        r["idle_home"] = window(s, SECS)
        s.scenario("printing", wait=3000)
        s.click(400, 20, wait=800)
        r["printing_status"] = window(s, SECS)
        s.scenario("start_live", wait=1500)
        get(s, "/sim/start?step=9&into=10")
        s.wait(1500)
        r["start_live_status"] = window(s, SECS)
        s.click(737, 417, wait=600)
        s.click(43, 163, wait=500)
        s.click(155, 70, wait=1500)
        r["start_live_overview"] = window(s, SECS)
        get(s, "/sim/start?end=1")
        s.scenario("printing", wait=1500)
        s.scenario("done", wait=4000)
        r["done_photo"] = window(s, SECS)
    cfg = dict(CFG)
    cfg["k1max"] = dict(CFG["k1max"], clock_after_sec="3")
    with Sim(binary, work + "/b", scenario="idle", extra_cfg=cfg) as s:
        s.wait(6000)
        r["idle_clock"] = window(s, SECS)
    return r


binary, work = sys.argv[1:3]
reps = int(sys.argv[3]) if len(sys.argv) > 3 else 1
runs = []
for i in range(reps):
    runs.append(run(binary, os.path.join(work, "r%d" % i)))
    print("run %d CPU %%: " % (i + 1) + ", ".join("%s %.2f" % kv for kv in runs[-1].items()), flush=True)
if reps > 1:
    med = {k: sorted(r[k] for r in runs)[reps // 2] for k in runs[0]}
    print("median CPU %: " + ", ".join("%s %.2f" % kv for kv in med.items()))
