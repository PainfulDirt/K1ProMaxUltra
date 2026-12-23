#!/usr/bin/env python3
"""Live heap around the 2026-12-23 features (heap_gdb.py, as heapcheck.py):
   features_heap.py BINARY WORKDIR
1. printing on the print status page -> the print completes (page + camera
   picture) -> Close -> 5 more complete/close rounds
2. idle Home -> the idle clock (after 25 s) -> a touch takes it away
KB in use per phase. The picture's peak inside the worker thread is
measured natively by tests/photo/run.sh (decode) instead."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["GS_GDB"] = os.path.join(HERE, "heap_gdb.py")
os.environ.setdefault("GS_TIMEOUT", "120")
os.environ["GLIBC_TUNABLES"] = "glibc.malloc.tcache_count=0:glibc.malloc.mxfast=0"
from simlib import Sim  # noqa: E402
from heapcheck_lib import in_use  # noqa: E402
out = sys.argv[2]

with Sim(sys.argv[1], out + "/done", scenario="printing") as s:
    s.census = []
    s.wait(4000)
    r = {"printing": in_use(s)}
    s.scenario("done", wait=4000)
    r["shown"] = in_use(s)
    s.click(650, 420, wait=1500)
    s.wait(1500)
    r["closed"] = in_use(s)
    for i in range(5):
        s.scenario("printing", wait=1500); s.scenario("done", wait=3000)
        s.click(650, 420, wait=1500)
    s.wait(1500)
    r["closed_x6"] = in_use(s)
    print("print done, heap in use (KB): " + ", ".join("%s %d" % kv for kv in r.items()), flush=True)
with Sim(sys.argv[1], out + "/clock", extra_cfg={"k1max": {"clock_after_sec": "25"}}) as s:
    s.census = []
    s.wait(4000)
    r = {"idle_home": in_use(s)}
    s.wait(25000)
    r["clock_shown"] = in_use(s)
    s.click(400, 300, wait=1500)
    r["after_touch"] = in_use(s)
    for i in range(3):  # three more showings
        s.wait(27000)
        s.click(400, 300, wait=1500)
    r["after_4_showings"] = in_use(s)
    print("idle clock, heap in use (KB): " + ", ".join("%s %d" % kv for kv in r.items()), flush=True)
