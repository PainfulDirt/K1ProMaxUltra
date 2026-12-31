"""LIDAR_MICROSCOPE in custom/lidar.py: what is refused, the moves, the
requests, the picture that is fetched. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . \\
        -p 'test_lidar_microscope_command.py'
"""
import base64
import os
import re
import unittest

import tests.lidar_fixture as fx

NAME = "mic-20261231-180000.jpg"


class TestMicroscope(unittest.TestCase):
    def setUp(self):
        self.lidar, self.printer = fx.make_lidar()
        self.printer.start_args["config_file"] = os.path.join(
            self.printer.tmpdir, "printer.cfg")
        self.folder = os.path.join(self.printer.tmpdir, "microscope")
        self.toolhead = self.printer.lookup_object("toolhead")
        self.toolhead.homed_axes = "xyz"
        self.gcode = self.printer.lookup_object("gcode")
        self.scripts, self.requests = [], []
        self.gcode.run_script_from_command = self.scripts.append
        self.lidar._svc = self.svc
        self.next = [500, None]
        self.picture = bytes(range(256)) * 600          # 150 kB
        self.name, self.short, self.fail = NAME, 0, None

    def svc(self, req, timeout=30.0):
        self.requests.append(req)
        cmd = req["cmd"]
        if self.fail == cmd:
            raise fx.command_error("no answer")
        if cmd == "mic_begin":
            x, y = req["area"][0] + 6, req["area"][1] + 5
            return {"ok": True, "lens": [[x, y], [x - 2.5, y], [x, y - 2.5]],
                    "cells": [[x, y], [x + 10, y], [x + 20, y]]}
        if cmd == "mic_photo" and req["kind"] == "test":
            return {"ok": True, "next": self.next.pop(0)}
        if cmd == "mic_finish":
            return {"ok": True, "name": self.name, "file": "/data/" + NAME,
                    "bytes": len(self.picture), "lens": "measured",
                    "mm_px": 0.02, "missing": 0}
        if cmd == "mic_get":
            data = self.picture[:len(self.picture) - self.short]
            return {"ok": True, "data": base64.b64encode(
                data[req["offset"]:req["offset"] + 65536]).decode()}
        return {"ok": True}

    def run_it(self, **kw):
        return fx.run_command(self.printer, "LIDAR_MICROSCOPE", **kw)

    def refused(self, text, **kw):
        with self.assertRaises(fx.command_error) as cm:
            self.run_it(**kw)
        self.assertIn(text, str(cm.exception))
        self.assertEqual((self.requests, self.scripts), ([], []))

    def heights(self):
        return [float(v) for v in re.findall(r"Z(\S+)",
                                             "\n".join(self.scripts))]

    def test_refused(self):
        self.refused("SIZE=30", SIZE="big")
        self.refused("SIZE=30", SIZE="1,2,3")
        self.refused("outside", X=290)
        self.refused("too high", SURFACE=295)
        self.refused("minimum", SURFACE=-1)
        self.toolhead.homed_axes = "xy"
        self.refused("home first")
        self.toolhead.homed_axes = "xyz"
        for s in ("127.0.0.1:7131", ""):
            self.lidar.service = s
            self.refused("helper computer")
        for s in ("printing", "paused"):
            self.printer.lookup_object("print_stats").state = s
            self.refused("print is running")

    def test_a_run(self):
        self.run_it(X=120, Y=130, SIZE="40,20")
        self.assertEqual(self.requests[0]["area"], [100, 120, 140, 140])
        self.assertRegex(self.requests[0]["job"], r"^mic_\d{8}-\d{6}$")
        ph = [r for r in self.requests if r["cmd"] == "mic_photo"]
        self.assertEqual([(r["kind"], r["i"]) for r in ph],
                         [("test", 0), ("test", 1), ("lens", 0), ("lens", 1),
                          ("lens", 2), ("cell", 0), ("cell", 1), ("cell", 2)])
        self.assertEqual([r["exposure"] for r in ph], [1000] + [500] * 7)
        self.assertEqual(len({r["name"] for r in ph}), len(ph))
        self.assertEqual({(r["light"], r["laser"], r["z"]) for r in ph},
                         {(1, 0, 3.0)})
        # the camera, not the nozzle, goes to the spot (offset -36 / -21.2)
        self.assertAlmostEqual(ph[5]["x"], 106 + 36, 0)
        self.assertAlmostEqual(ph[5]["y"], 125 + 21.2, 0)
        with open(os.path.join(self.folder, NAME), "rb") as f:
            self.assertEqual(f.read(), self.picture)
        self.assertEqual(os.listdir(self.folder), [NAME])
        self.assertIn("config/microscope/" + NAME,
                      "\n".join(self.gcode.responses))

    def test_above_a_part_the_head_goes_up_first(self):
        self.toolhead.position[2] = 4.0
        self.run_it(SURFACE=12.4)
        self.assertEqual(self.heights()[0], 20.4)
        self.assertNotIn("X", self.scripts[0])
        self.assertGreaterEqual(min(self.heights()), 15.4)
        self.assertEqual(self.heights()[-1], 32.4)

    def test_from_high_up_it_does_not_come_down_sideways(self):
        self.toolhead.position[2] = 60.0
        self.run_it()
        self.assertEqual(self.heights()[:2], [60.0, 3.0])

    def test_up_again_after_a_failure(self):
        self.fail = "mic_photo"
        with self.assertRaises(fx.command_error):
            self.run_it()
        self.assertEqual(self.heights()[-1], 20.0)
        self.assertEqual(self.requests[-1]["cmd"], "mic_photo")

    def test_given_exposure_is_used(self):
        self.run_it(EXPOSURE=800)
        ph = [r for r in self.requests if r["cmd"] == "mic_photo"]
        self.assertEqual({r["exposure"] for r in ph}, {800})
        self.assertNotIn("test", [r["kind"] for r in ph])

    def test_a_cut_off_picture_is_not_kept(self):
        self.short = 1000
        with self.assertRaisesRegex(fx.command_error, "ends after"):
            self.run_it()
        self.assertEqual(os.listdir(self.folder), [])

    def test_only_a_picture_name_is_written(self):
        self.name = "../printer.cfg"
        with self.assertRaisesRegex(fx.command_error, "bad picture name"):
            self.run_it()
        self.assertFalse(os.path.exists(self.folder))

    def test_the_last_ten_are_kept(self):
        os.makedirs(self.folder)
        for i in range(12):
            open(os.path.join(self.folder, "mic-202611%02d-120000.jpg" % (
                i + 1)), "w").close()
        open(os.path.join(self.folder, "note.txt"), "w").close()
        self.run_it()
        names = sorted(os.listdir(self.folder))
        self.assertEqual(len(names), 11)
        self.assertIn("note.txt", names)
        self.assertIn(NAME, names)


if __name__ == "__main__":
    unittest.main()
