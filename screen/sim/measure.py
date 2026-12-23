#!/usr/bin/env python3
"""Memory and CPU of the stock screen vs the redesign in the simulator, over
the same states: measure.py ORIG_BINARY NEW_BINARY WORKDIR [REPEATS]

Per binary: start idle, visit every tab once (so every panel has been built
and drawn), then CPU over 30 s idle on Home, 30 s printing on the print
status page, and (redesign only) 30 s on the Printer tab's Overview, whose
refresh timer only runs while it is shown. VmRSS/VmHWM at the end. SDL x86
numbers: only the ratio new/old means anything for the K1's MIPS CPU."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from simlib import Sim  # noqa: E402

TCK = os.sysconf("SC_CLK_TCK")
SECS = int(os.environ.get("MEASURE_SECS", "30"))  # length of each CPU window


def cpu(pid):
    f = open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()
    return (int(f[11]) + int(f[12])) / TCK  # utime + stime


def anon_kb(pid):
    """Rss of the heap and anonymous mappings: what the program allocated
    (LVGL objects, JSON state), without the shared libraries SDL pulls in."""
    total, cur = 0, None
    for line in open("/proc/%d/smaps" % pid):
        f = line.split()
        if "-" in f[0] and len(f[0]) > 8 and ":" not in f[0]:
            cur = f[5] if len(f) > 5 else ""
        elif f[0] == "Rss:" and cur in ("", "[heap]"):
            total += int(f[1])
    return total


def mem(pid):
    out = {"heap+anon": "%d kB" % anon_kb(pid)}
    for line in open("/proc/%d/status" % pid):
        k, _, v = line.partition(":")
        if k in ("VmRSS", "VmHWM", "VmSize", "Threads"):
            out[k] = v.strip()
    return out


def window(s, secs):
    c0, t0 = cpu(s.app.pid), time.time()
    time.sleep(secs)  # the screen runs on by itself; no driver commands meanwhile
    return 100.0 * (cpu(s.app.pid) - c0) / (time.time() - t0)


def run(binary, work, new):
    # clock_after_sec: the printer default (the sim turns the clock off)
    cfg = {"k1max": {"start_report_path": "{work}/print_starts.jsonl", "clock_after_sec": "180"}}
    with Sim(binary, work, scenario="idle", extra_cfg=cfg) as s:
        s.wait(3000)
        if new:
            for xy in [(43, 254), (43, 345), (43, 435), (43, 163)]:
                s.click(*xy, wait=800)
            for x in (155, 297, 441, 584, 729):
                s.click(x, 70, wait=800)
            s.click(43, 72, wait=800)
        else:
            for xy in [(30, 180), (30, 300), (30, 420), (30, 57)]:
                s.click(*xy, wait=800)
        r = {"idle_home": window(s, SECS)}
        s.scenario("printing", wait=3000)
        if new:
            s.click(400, 20, wait=800)  # the status bar opens the print status
        r["printing_status"] = window(s, SECS)
        if new:
            s.click(728, 430, wait=800)  # Back
            s.click(43, 163, wait=500)
            s.click(155, 70, wait=800)
            r["printing_printer_tab"] = window(s, SECS)
        r.update(mem(s.app.pid))
        return r


def main():
    orig, new, work = sys.argv[1:4]
    reps = int(sys.argv[4]) if len(sys.argv) > 4 else 2
    for i in range(reps):
        for name, b, is_new in (("stock 12bbc11", orig, False), ("redesign", new, True)):
            r = run(b, os.path.join(work, "m-%s-%d" % ("new" if is_new else "orig", i)), is_new)
            print("%-14s run %d: " % (name, i + 1) + ", ".join(
                "%s %s" % (k, ("%.2f %%" % v) if isinstance(v, float) else v) for k, v in r.items()),
                flush=True)


if __name__ == "__main__":
    main()
