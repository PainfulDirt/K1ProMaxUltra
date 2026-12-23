#!/usr/bin/env python3
"""The init race (LVGL used from two threads during start-up): repro.
   crash_repro.py BINARY stock|new [ROUNDS] [WORKDIR]

Each round starts the screen and, five times: E-stop prompt, its safe button,
open Print, pick a file, Back. A corrupted LVGL event list then crashes on an
object deletion (SIGSEGV). Stock 12bbc11 and the redesign before the fix
crashed in round 2; with the fix all rounds pass. GS_GDB=1 gives a backtrace
in WORKDIR/app.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from simlib import Sim  # noqa: E402

binary, kind = sys.argv[1], sys.argv[2]
rounds = int(sys.argv[3]) if len(sys.argv) > 3 else 6
work = sys.argv[4] if len(sys.argv) > 4 else "/tmp/k1-screen-crash"
# (E-stop tile, its safe button, Print tile, a file, Back) per layout
XY = {"stock": [(700, 395), (330, 300), (520, 395), (200, 192), (715, 420)],
      "new": [(707, 403), (241, 301), (531, 403), (200, 192), (728, 410)]}[kind]
for r in range(rounds):
    with Sim(binary, work, scenario="idle",
             extra_cfg={"k1max": {"start_report_path": "{work}/print_starts.jsonl"}}) as s:
        s.wait(1500)
        try:
            for _ in range(5):
                s.click(*XY[0]); s.wait(300); s.click(*XY[1], wait=500)
                s.click(*XY[2]); s.wait(800); s.click(*XY[3]); s.wait(600); s.click(*XY[4])
        except RuntimeError as e:
            print("round %d: CRASH (%s)" % (r + 1, e))
            sys.exit(1)
        print("round %d: ok" % (r + 1), flush=True)
print("all %d rounds ok" % rounds)
