#!/usr/bin/env python3
"""Does the redesign's live heap grow when panels are built and deleted over
and over? leakcheck.py NEW_BINARY WORKDIR [ROUNDS]

One round, idle: Printer tab -> its five sub-tabs -> Home -> Fans -> Back
-> Light -> Back; printing: print status -> Tune -> Back -> Objects -> Back.
Live heap (as heapcheck.py: under gdb, tcache and fastbins off) after
round 1 and then every few rounds; a leak shows as a steady climb."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["GS_GDB"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heap_gdb.py")
os.environ.setdefault("GS_TIMEOUT", "120")
os.environ["GLIBC_TUNABLES"] = "glibc.malloc.tcache_count=0:glibc.malloc.mxfast=0"
from simlib import Sim  # noqa: E402
import heapcheck_lib as hl  # noqa: E402


def idle_round(s):
    s.click(43, 163, wait=700)              # rail: Printer
    for x in (155, 297, 441, 584, 729):     # its sub-tabs
        s.click(x, 70, wait=600)
    s.click(43, 72, wait=700)               # rail: Home
    s.click(530, 260, wait=700)             # Fans
    s.click(720, 400, wait=700)             # Back
    s.click(706, 260, wait=700)             # Light
    s.click(720, 400, wait=700)             # Back


def print_round(s):
    s.click(70, 430, wait=700)              # Tune
    s.click(726, 400, wait=700)             # Back
    s.click(200, 430, wait=700)             # Objects
    s.click(726, 410, wait=700)             # Back


binary, work = sys.argv[1:3]
rounds = int(sys.argv[3]) if len(sys.argv) > 3 else 20
marks = sorted({1, 2, 5, 10, rounds} | set(range(10, rounds + 1, 10)))
cfg = {"k1max": {"start_report_path": "{work}/print_starts.jsonl"},
       'led "output_pin Chamber_Heat_Soak"': {"display_name": "Soak test", "pwm": "true"}}
with Sim(binary, work, scenario="idle", extra_cfg=cfg) as s:
    s.census = []
    s.wait(4000)
    idle = ["start %d" % hl.in_use(s)]
    for r in range(1, rounds + 1):
        idle_round(s)
        if r in marks:
            s.wait(1500)
            idle.append("%d: %d" % (r, hl.in_use(s)))
    print("idle, live heap KB after round   " + ", ".join(idle), flush=True)
    s.scenario("printing", wait=3000)
    s.click(400, 20, wait=1500)             # status bar -> print status
    pr = ["start %d" % hl.in_use(s)]
    for r in range(1, rounds + 1):
        print_round(s)
        if r in marks:
            s.wait(1500)
            pr.append("%d: %d" % (r, hl.in_use(s)))
    print("printing, live heap KB after round " + ", ".join(pr), flush=True)
    s.shot(os.path.join(work, "end.png"))
    print("alive" if s.app.poll() is None else "DEAD")
