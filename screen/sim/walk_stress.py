#!/usr/bin/env python3
"""Worst-case texts and numbers on the screens that show printer data:
walk_stress.py BINARY OUTDIR WORKDIR

The fake's stress scenarios: 300/120 degrees, a 90-character file name,
12345/23456 layers, 47 h times, 1234 mm/s, PA 0.1234, a long M117 message,
16 objects with long names, failed first-layer verdicts, a 40-character
filament name, every maintenance item due. Run with GS_LINT_DIR=<dir> to get
the layout lint (sim_driver.cpp) of every frame next to the screenshots."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from simlib import Sim  # noqa: E402

binary, out, work = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
P = lambda n: os.path.join(out, n + ".png")  # noqa: E731

RAIL = {"home": (43, 72), "printer": (43, 163), "console": (43, 254),
        "machine": (43, 345), "system": (43, 435)}
SUB5 = {"overview": (155, 70), "switches": (297, 70), "tools": (441, 70),
        "maint": (584, 70), "notify": (729, 70)}
BACK = (737, 417)

def dismiss(s, png):
    """OK of a notice (accent banner): the box is centred, so OK sits as far
    above the bottom as the banner's top is below the top, less 38 px."""
    from PIL import Image
    im = Image.open(png).convert("RGB")
    px = im.load()
    top = next(y for y in range(im.size[1])
               if sum(1 for x in range(200, 600, 2)
                      if abs(px[x, y][0] - 0xFF) < 40 and abs(px[x, y][1] - 0xB3) < 40
                      and px[x, y][2] < 60) > 100)
    s.click(400, 480 - top - 38, wait=600)


LONG_REPLY = ("// LiDAR: firmware 1.0.18, serial K1MAX-LIDAR-000123456789, module 41.3 C, "
              "exposure 4000, timings 12/34/56 ms, frames 10.7/s, errors 0")

with Sim(binary, work, scenario="stress_idle",
         extra_cfg={"k1max": {"start_report_path": "{work}/print_starts.jsonl"}}) as s:
    s.wait(3000)
    s.shot(P("s01_home_hot"))
    s.click(300, 20); s.wait(600); dismiss(s, s.shot(P("s01b_message_in_full")))
    s.click(531, 118); s.shot(P("s02_move_far")); s.click(*BACK)
    s.click(*RAIL["printer"]); s.click(*SUB5["overview"]); s.wait(1200)
    s.shot(P("s03_overview_all_due"))
    s.click(*SUB5["maint"]); s.wait(1200); s.shot(P("s04_maintenance_all_due"))
    s.click(*RAIL["console"]); s.console(LONG_REPLY); s.wait(800); s.shot(P("s05_console_long"))
    s.click(*RAIL["home"])
    s.scenario("stress", wait=2500)
    s.shot(P("s06_home_printing_stress"))
    s.click(400, 20); s.wait(800); s.shot(P("s07_print_status_stress"))
    s.click(70, 430); s.shot(P("s08_fine_tune_stress")); s.click(*BACK)
    s.click(200, 430); s.wait(800); s.shot(P("s09_exclude_stress")); s.click(*BACK)
    s.click(728, 430)
    s.click(*RAIL["printer"]); s.click(*SUB5["overview"]); s.wait(1200)
    s.shot(P("s10_overview_printing_stress"))
    s.click(*RAIL["home"])
