#!/usr/bin/env python3
"""Live heap of the screen (bytes malloc'd and not freed, glibc malloc_stats
with the screen running under gdb, heap_gdb.py), stock vs redesign, after the same steps:
   heapcheck.py ORIG_BINARY NEW_BINARY WORKDIR [REPEATS]

Phases: after start-up (idle Home), after visiting every tab, while printing
on the print status page. Unlike RSS this ignores the SDL/GL libraries and
allocator slack (glibc's tcache and fastbins are switched off), so the
difference is what the redesign itself holds."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from simlib import Sim  # noqa: E402
from heapcheck_lib import in_use  # noqa: E402


def run(binary, work, new):
    # clock_after_sec: the printer default (the sim turns the clock off)
    cfg = {"k1max": {"start_report_path": "{work}/print_starts.jsonl", "clock_after_sec": "180"}}
    out = {}
    with Sim(binary, work, scenario="idle", extra_cfg=cfg) as s:
        s.census = []
        s.wait(4000)
        out["start"] = in_use(s)
        if new:
            for xy in [(43, 254), (43, 345), (43, 435), (43, 163)]:
                s.click(*xy, wait=800)
            for x in (155, 297, 441, 584, 729):
                s.click(x, 70, wait=800)
            s.click(43, 72, wait=800)
        else:
            for xy in [(30, 180), (30, 300), (30, 420), (30, 57)]:
                s.click(*xy, wait=800)
        s.wait(2000)
        out["all_tabs"] = in_use(s)
        s.scenario("printing", wait=3000)
        if new:
            s.click(400, 20, wait=800)
        s.wait(3000)
        out["printing"] = in_use(s)
        for c in s.census:
            print(c)
    return out


os.environ["GS_GDB"] = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    os.environ.get("HEAP_GDB", "heap_gdb.py"))
os.environ.setdefault("GS_TIMEOUT", "120")
# glibc keeps freed small chunks in per-thread caches (tcache) and fastbins,
# and malloc_stats counts those as "in use": the number then grows with how
# much was built and torn down, not with what is alive. Both off = live bytes.
os.environ["GLIBC_TUNABLES"] = "glibc.malloc.tcache_count=0:glibc.malloc.mxfast=0"
orig, new, work = sys.argv[1:4]
reps = int(sys.argv[4]) if len(sys.argv) > 4 else 1
res = {}
for i in range(reps):
    for name, b, is_new in (("stock 12bbc11", orig, False), ("redesign", new, True)):
        r = run(b, os.path.join(work, "h-" + ("new" if is_new else "orig")), is_new)
        res.setdefault(name, []).append(r)
        print("%-14s run %d heap in use (KB): " % (name, i + 1) + ", ".join("%s %d" % kv for kv in r.items()),
              flush=True)
if reps > 1:
    for name, rs in res.items():
        med = {k: sorted(r[k] for r in rs)[len(rs) // 2] for k in rs[0]}
        print("%-14s median   heap in use (KB): " % name + ", ".join("%s %d" % kv for kv in med.items()))
