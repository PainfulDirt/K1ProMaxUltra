#!/usr/bin/env python3
"""Screenshots of the ORIGINAL GrumpyScreen 12bbc11 (simulator build) in every
state, against the fake Moonraker: walk_before.py BINARY OUTDIR WORKDIR"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from simlib import Sim

binary, out, work = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
P = lambda n: os.path.join(out, n + ".png")
BACK = (715, 420)

with Sim(binary, work, scenario="idle") as s:
    s.wait(800)
    s.shot(P("01_home_idle"))
    s.click(375, 44); s.shot(P("02_temp_numpad")); s.click(732, 420)
    s.click(520, 80); s.shot(P("03_move_homing")); s.click(*BACK)
    s.click(700, 80); s.shot(P("04_extrude")); s.click(*BACK)
    s.click(520, 235); s.shot(P("05_fans")); s.click(*BACK)
    s.click(520, 395); s.wait(800); s.shot(P("06_files"))
    s.click(200, 140); s.wait(800); s.shot(P("07_file_selected")); s.click(*BACK)
    s.click(700, 395); s.shot(P("08_estop_confirm")); s.click(330, 300)
    s.click(30, 180); s.shot(P("09_console"))
    s.click(30, 300); s.shot(P("10_tools_machine"))
    s.click(560, 20); s.shot(P("11_tools_danger"))
    s.click(30, 420); s.wait(800); s.shot(P("12_system_wifi"))
    s.click(560, 20); s.wait(500); s.shot(P("13_system_info"))
    s.click(30, 57)
    s.scenario("heating"); s.shot(P("14_home_heating"))
    s.scenario("starting", wait=2000); s.shot(P("15_print_starting"))
    s.scenario("printing", wait=2000); s.shot(P("16_print_status"))
    s.click(70, 410); s.shot(P("17_fine_tune")); s.click(*BACK)
    s.click(200, 410); s.wait(600); s.shot(P("18_exclude_objects")); s.click(*BACK)
    s.click(464, 410); s.shot(P("19_cancel_confirm")); s.click(330, 300)
    s.click(728, 410); s.shot(P("20_home_printing"))
    s.scenario("paused", wait=1500); s.shot(P("21_home_paused"))
    s.click(220, 40); s.wait(600); s.shot(P("22_print_paused"))
    s.scenario("done", wait=1500); s.shot(P("23_print_done"))
    s.scenario("error", wait=1500); s.shot(P("24_error_shutdown"))
    s.scenario("maintenance", wait=3000); s.click(30, 57); s.shot(P("25_home_maintenance_due"))
    print("sent:", s.scripts())
