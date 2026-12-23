#!/usr/bin/env python3
"""Screenshots of the 2026-12-23 features (simulator build, fake Moonraker):
   walk_features.py BINARY OUTDIR WORKDIR

50-  a live print start (start_report.py's new status) step by step on the
     print status page and Printer > Overview, and the old M117 fallback
55-  the idle clock, and that the touch which takes it away presses nothing
58-  the print-done page: with the camera picture, without (camera fails),
     while the picture is on its way, closed by the next print
Checks are printed as "ok"/"FAIL" lines; the exit status is 1 on a FAIL."""
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image, ImageStat  # noqa: E402
from simlib import Sim  # noqa: E402

binary, out, work = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
P = lambda n: os.path.join(out, n + ".png")  # noqa: E731
RAIL_PRINTER = (43, 163)
OVERVIEW = (155, 70)
ESTOP = (706, 400)       # the E-stop tile on Home
PRINT_TILE = (530, 400)  # the Print tile on Home
DONE_CLOSE = (650, 420)
BACK = (737, 417)        # Back on the print status page
CFG = {"k1max": {"start_report_path": "{work}/print_starts.jsonl"}}
fails = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        fails.append(what)


def get(s, path):
    return urllib.request.urlopen("http://127.0.0.1:%d%s" % (s.port, path), timeout=20).read()


def dark(path, box):
    """mean brightness of a box of a screenshot"""
    return ImageStat.Stat(Image.open(path).convert("L").crop(box)).mean[0]


def same_screen(a, b, box=(86, 40, 800, 480)):
    """two screenshots show the same page (the clock text and temps aside)"""
    from PIL import ImageChops
    d = ImageChops.difference(Image.open(a).convert("L").crop(box), Image.open(b).convert("L").crop(box))
    return ImageStat.Stat(d).mean[0] < 3


def danger_dialog(path):
    """the E-stop confirmation's red banner is on screen"""
    im = Image.open(path).convert("RGB")
    px = im.load()
    red = sum(1 for x in range(100, 700, 4) for y in range(60, 300, 4)
              if abs(px[x, y][0] - 0xE5) < 30 and abs(px[x, y][1] - 0x39) < 30 and abs(px[x, y][2] - 0x35) < 30)
    return red > 400


# -- the live start ------------------------------------------------------------
with Sim(binary, os.path.join(work, "start"), extra_cfg=CFG) as s:
    s.scenario("start_live", wait=1500)
    for k, into, name in ((0, 20, "50_start_homing"), (3, 95, "51_start_soak"),
                          (9, 40, "52_start_true_zero"), (12, 30, "53_start_purge")):
        get(s, "/sim/start?step=%d&into=%d" % (k, into))
        s.wait(1500)
        s.shot(P(name))
    s.click(*BACK); s.wait(600)
    s.click(*RAIL_PRINTER); s.click(*OVERVIEW); s.wait(1500)
    s.shot(P("54_overview_start"))
    get(s, "/sim/start?end=1"); s.wait(1500)
    s.shot(P("54b_overview_start_ended"))
with Sim(binary, os.path.join(work, "start-old"), extra_cfg=CFG) as s:
    # an old start_report.py (no progress fields): today's M117 line
    s.scenario("starting", wait=2500)
    s.click(400, 20); s.wait(1200)
    s.shot(P("50b_start_old_plugin"))

# -- the idle clock ------------------------------------------------------------
cfg = {"k1max": {"clock_after_sec": "4"}, "ui": {"display_sleep_sec": "12"}}
with Sim(binary, os.path.join(work, "clock"), extra_cfg=cfg) as s:
    s.wait(6500)
    s.shot(P("55_idle_clock"))
    check(dark(P("55_idle_clock"), (0, 0, 800, 480)) < 40, "the clock covers the screen, dimly")
    s.click(*ESTOP); s.wait(1200)
    s.shot(P("55b_after_wake_touch"))
    check(not danger_dialog(P("55b_after_wake_touch")), "the waking touch did not press E-stop")
    s.wait(5500)
    s.click(*PRINT_TILE); s.wait(1200)
    s.shot(P("55c_after_wake_touch_print"))
    check(same_screen(P("55b_after_wake_touch"), P("55c_after_wake_touch_print")),
          "the waking touch over Print did not open the file list (still Home)")
    s.wait(14000)  # past the display sleep: the clock stays, the sleep blanks
    s.shot(P("56_clock_display_asleep"))
    s.click(*ESTOP); s.wait(1200)
    s.shot(P("56b_after_sleep_wake"))
    check(not danger_dialog(P("56b_after_sleep_wake")), "the touch that wakes the display did not press E-stop")
    s.click(*ESTOP); s.wait(1200)
    s.shot(P("_estop_now"))
    check(danger_dialog(P("_estop_now")), "the next touch presses E-stop (the clock is gone)")
    s.click(250, 300); s.wait(600)  # Cancel
with Sim(binary, os.path.join(work, "clock-print"), scenario="printing",
         extra_cfg={"k1max": {"clock_after_sec": "3"}}) as s:
    s.wait(6000)
    s.shot(P("57_no_clock_printing"))
    check(dark(P("57_no_clock_printing"), (0, 40, 800, 480)) > 20, "no clock while printing")

# -- the print-done page --------------------------------------------------------
with Sim(binary, os.path.join(work, "done"), scenario="printing") as s:
    s.wait(1500)
    s.scenario("done", wait=3000)
    s.shot(P("58_print_done_photo"))
    s.click(*DONE_CLOSE); s.wait(800)
    get(s, "/sim/camera?mode=fail")
    s.scenario("printing", wait=1500); s.scenario("done", wait=3000)
    s.shot(P("58b_print_done_no_camera"))
    s.click(*DONE_CLOSE); s.wait(800)
    get(s, "/sim/camera?mode=garbage")
    s.scenario("printing", wait=1500); s.scenario("done", wait=3000)
    s.shot(P("58c_print_done_bad_picture"))
    s.click(*DONE_CLOSE); s.wait(800)
    get(s, "/sim/camera?mode=slow")
    s.scenario("printing", wait=1500); s.scenario("done", wait=1000)
    s.shot(P("58d_print_done_waiting"))
    s.scenario("printing", wait=1500)
    s.shot(P("_next_print"))
    check(dark(P("_next_print"), (0, 40, 800, 480)) > 20, "the next print closes the page")
    s.wait(13000)  # the slow picture comes for a closed page
    s.shot(P("_after_slow"))
    check(s.app.poll() is None, "alive after a picture for a closed page")
    log = open(os.path.join(work, "done", "app.log")).read()
    check(log.count("print done screen:") == 4, "four print-done pages")
    check("camera said HTTP 500" in log, "camera failure logged")

print("%d checks failed" % len(fails) if fails else "all checks passed")
sys.exit(1 if fails else 0)
