#!/usr/bin/env python3
"""CPU of two redesign builds, interleaved, over measure.py's states (idle
Home, printing on the print status page, printing on Printer > Overview):
   measure_ab.py A_BINARY B_BINARY WORKDIR [REPEATS]
e.g. the build before a change (A) against the build after it (B). Medians
at the end; MEASURE_SECS = window length."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from measure import run  # noqa: E402

a, b, work = sys.argv[1:4]
reps = int(sys.argv[4]) if len(sys.argv) > 4 else 3
res = {"A": [], "B": []}
for i in range(reps):
    for name, binary in (("A", a), ("B", b)):
        r = run(binary, os.path.join(work, "%s-%d" % (name, i)), True)
        r = {k: v for k, v in r.items() if isinstance(v, float)}
        res[name].append(r)
        print("%s run %d CPU %%: " % (name, i + 1) + ", ".join("%s %.2f" % kv for kv in r.items()), flush=True)
for name, rs in res.items():
    med = {k: sorted(r[k] for r in rs)[len(rs) // 2] for k in rs[0]}
    print("%s median CPU %%: " % name + ", ".join("%s %.2f" % kv for kv in med.items()))
