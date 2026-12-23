"""Live heap of the screen running under gdb (heap_gdb.py / census_gdb.py):
SIGUSR2 makes it print glibc's malloc_stats to its log."""
import os
import re
import signal
import subprocess
import time


def in_use(s):
    """the smallest of three samples a second apart: a sample can catch a
    transient buffer (PNG decode, draw layer) in flight"""
    return min(in_use1(s) for _ in range(3))


def in_use1(s):
    log = os.path.join(s.work, "app.log")
    before = open(log, errors="replace").read()
    # the screen runs under gdb (heap_gdb.py): SIGUSR2 to the screen itself
    kid = subprocess.run(["pgrep", "-P", str(s.app.pid)], capture_output=True, text=True).stdout.split()
    os.kill(int(kid[0]), signal.SIGUSR2)
    time.sleep(1.5)
    new = open(log, errors="replace").read()[len(before):]
    c = re.search(r"CENSUS total (\d+)", new)
    if c:  # census_gdb.py: LVGL objects too
        s.census.append(new[c.start():new.find("Arena")].strip())
    m = re.findall(r"in use bytes\s*=\s*(\d+)", new)
    return int(m[-1]) // 1024 if m else -1  # the last one is the total
