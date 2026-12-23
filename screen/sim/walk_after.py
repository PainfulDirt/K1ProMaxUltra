#!/usr/bin/env python3
"""Screenshots of the K1 Max redesign (simulator build) in every state, against
the fake Moonraker: walk_after.py BINARY OUTDIR WORKDIR

Same states as walk_before.py (01-25) plus the new screens (26-). Dialog
buttons are found by colour (the accent or the danger fill), so the walk does
not depend on how tall a message makes a dialog. At the end it prints every
G-code script the screen sent, which is checked against tuning.cfg's macros."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image  # noqa: E402
from simlib import Sim  # noqa: E402

binary, out, work = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
P = lambda n: os.path.join(out, n + ".png")  # noqa: E731
TMP = os.path.join(work, "_probe.png")

RAIL = {"home": (43, 72), "printer": (43, 163), "console": (43, 254),
        "machine": (43, 345), "system": (43, 435)}
SUB5 = {"overview": (155, 70), "switches": (297, 70), "tools": (441, 70),
        "maint": (584, 70), "notify": (729, 70)}
SUB2 = {"left": (264, 73), "right": (621, 73)}
BACK = (737, 417)
DONE_CLOSE = (650, 420)  # Close on the print-done page
ACCENT = (0xFF, 0xB3, 0x00)
DANGER = (0xE5, 0x39, 0x35)


def find_button(s, rgb, tol=40):
    """Centre of the lowest band of rows that holds a wide run of this colour
    (a dialog's action button; the title banner is the band above it)."""
    s.shot(TMP)
    im = Image.open(TMP).convert("RGB")
    w, h = im.size
    px = im.load()
    rows = []
    for y in range(h):
        xs = [x for x in range(0, w, 2)
              if all(abs(px[x, y][i] - rgb[i]) <= tol for i in range(3))]
        if len(xs) > 40:
            rows.append((y, min(xs), max(xs)))
    if not rows:
        raise SystemExit("no button of colour %r on screen" % (rgb,))
    bands, cur = [], [rows[0]]
    for r in rows[1:]:
        if r[0] - cur[-1][0] <= 2:
            cur.append(r)
        else:
            bands.append(cur)
            cur = [r]
    bands.append(cur)
    b = bands[-1]
    y = (b[0][0] + b[-1][0]) // 2
    x = (min(r[1] for r in b) + max(r[2] for r in b)) // 2
    return x, y


def bands(s, rgb, tol=40):
    s.shot(TMP)
    im = Image.open(TMP).convert("RGB")
    w, h = im.size
    px = im.load()
    rows = []
    for y in range(h):
        xs = [x for x in range(0, w, 2)
              if all(abs(px[x, y][i] - rgb[i]) <= tol for i in range(3))]
        if len(xs) > 40:
            rows.append(y)
    out, cur = [], []
    for y in rows:
        if cur and y - cur[-1] > 2:
            out.append((cur[0], cur[-1]))
            cur = []
        cur.append(y)
    if cur:
        out.append((cur[0], cur[-1]))
    return out


def dismiss(s, rgb):
    """An OK-only dialog (error: red banner, notice: accent banner): the box is
    centred on the screen, so its bottom mirrors the banner's top; OK sits a
    gap and half a button above that."""
    top = bands(s, rgb)[-1][0]
    s.click(400, 480 - top - 38, wait=600)


def action(s, rgb=ACCENT):
    x, y = find_button(s, rgb)
    s.click(x, y, wait=700)


def cancel(s, rgb=ACCENT):
    """The safe button sits left of the action button, mirrored about the
    dialog's centre (the screen's centre)."""
    x, y = find_button(s, rgb)
    s.click(800 - x, y, wait=500)


with Sim(binary, work, scenario="idle",
         extra_cfg={"k1max": {"start_report_path": "{work}/print_starts.jsonl"}}) as s:
    s.wait(1500)
    s.shot(P("01_home_idle"))
    s.click(396, 85); s.shot(P("02_temp_numpad")); s.click(753, 80)
    s.click(531, 118); s.shot(P("03_move_homing")); s.click(*BACK)
    s.click(707, 118); s.shot(P("04_extrude")); s.click(*BACK)
    s.click(531, 260); s.shot(P("05_fans")); s.click(720, 400)
    s.click(531, 403); s.wait(800); s.shot(P("06_files"))
    s.click(200, 192); s.wait(800); s.shot(P("07_file_selected")); s.click(728, 410)
    s.click(707, 403); s.shot(P("08_estop_confirm")); cancel(s, DANGER)
    s.click(*RAIL["console"]); s.shot(P("09_console"))
    s.click(*RAIL["machine"]); s.shot(P("10_tools_machine"))
    s.click(*SUB2["right"]); s.shot(P("11_tools_danger")); s.click(*SUB2["left"])
    s.click(*RAIL["system"]); s.wait(800); s.shot(P("12_system_wifi"))
    s.click(*SUB2["right"]); s.wait(500); s.shot(P("13_system_info")); s.click(*SUB2["left"])

    # --- the Printer tab, idle -------------------------------------------
    s.click(*RAIL["printer"]); s.click(*SUB5["overview"]); s.wait(1200)
    s.shot(P("26_printer_overview_idle"))
    s.click(*SUB5["switches"]); s.wait(1200); s.shot(P("28_start_switches"))
    s.click(400, 328)  # the Chamber heat soak row: toggles it (SET_PIN)
    s.wait(1200); s.shot(P("28b_start_switch_toggled"))
    s.click(*SUB5["tools"]); s.wait(1200); s.shot(P("30_tools"))
    s.click(721, 223); s.shot(P("31_tools_confirm_mesh"))
    action(s); s.wait(2600); s.shot(P("32_tools_running"))
    s.wait(5000); s.shot(P("33_tools_done"))
    s.fail("TRUE_ZERO_TOUCH", "LiDAR: home first (G28)")
    s.click(721, 307); action(s); s.wait(800); s.shot(P("34_tools_error")); dismiss(s, DANGER)
    s.drag(400, 420, 400, 120); s.drag(400, 420, 400, 120); s.wait(500)
    s.shot(P("35a_tools_scrolled"))
    s.click(721, 263); s.wait(1200); s.shot(P("35_tools_status_reply")); dismiss(s, ACCENT)
    s.click(*SUB5["maint"]); s.wait(1200); s.shot(P("37_maintenance"))
    s.click(*SUB5["notify"]); s.wait(1200); s.shot(P("39_notifications"))
    s.click(208, 270); s.wait(1200); s.shot(P("40_notify_test_reply")); dismiss(s, ACCENT)
    s.click(*RAIL["home"])

    # --- states ----------------------------------------------------------
    s.scenario("heating"); s.shot(P("14_home_heating"))
    s.scenario("starting", wait=2000); s.shot(P("15_print_starting"))
    s.click(728, 430)  # Back: the print status opened itself
    s.click(*RAIL["printer"]); s.click(*SUB5["overview"]); s.wait(1200)
    s.shot(P("42_printer_overview_start_running")); s.click(*RAIL["home"])
    s.scenario("printing", wait=2000)
    s.click(400, 20); s.wait(600)  # the status bar opens the print status
    s.shot(P("16_print_status"))
    s.click(70, 430); s.shot(P("17_fine_tune")); s.click(*BACK)
    s.click(200, 430); s.wait(600); s.shot(P("18_exclude_objects")); s.click(*BACK)
    s.click(464, 430); s.shot(P("19_cancel_confirm")); cancel(s, DANGER)
    s.click(728, 430); s.shot(P("20_home_printing"))
    s.click(*RAIL["printer"]); s.click(*SUB5["overview"]); s.wait(1200)
    s.shot(P("27_printer_overview_printing"))
    s.click(*SUB5["switches"]); s.wait(1200); s.shot(P("29_start_switches_printing"))
    s.click(*SUB5["tools"]); s.wait(1200); s.shot(P("36_tools_locked_printing"))
    s.click(*RAIL["machine"]); s.click(*SUB2["left"]); s.click(179, 190); s.wait(600)
    s.shot(P("41_restart_guard_printing")); dismiss(s, DANGER)
    s.click(*RAIL["home"])
    s.scenario("paused", wait=1500); s.shot(P("21_home_paused"))
    s.click(400, 20); s.wait(600); s.shot(P("22_print_paused"))
    # the print-done page (camera picture of the fake) opens on paused -> done
    s.scenario("done", wait=2500); s.shot(P("23_print_done"))
    s.click(*DONE_CLOSE); s.wait(800); s.shot(P("23b_home_after_done"))
    s.scenario("error", wait=1500); s.shot(P("24_error_shutdown"))
    action(s); s.shot(P("43_firmware_restart_confirm")); cancel(s)
    s.scenario("maintenance", wait=3000); s.click(*RAIL["home"]); s.shot(P("25_home_maintenance_due"))
    s.click(*RAIL["printer"]); s.click(*SUB5["maint"]); s.wait(1200)
    s.shot(P("37b_maintenance_due"))
    s.click(721, 253); s.wait(600); s.shot(P("38_maintenance_confirm")); action(s); s.wait(1200)
    s.shot(P("38b_maintenance_marked"))
    s.click(*RAIL["home"])
    os.unlink(TMP)
    print("sent:")
    for sc in s.scripts():
        print("  " + sc)
