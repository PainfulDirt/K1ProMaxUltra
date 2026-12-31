"""bed_screw_watch feature A: BED_SCREWS_RECORD, tilt history, advice, jump flag.

    python3 -I -m unittest discover -s tests -t . -p test_plugins_bed_screw_watch_a.py
"""
import ast
import re
import time
import unittest

from tests.klippy_stub import (FakeConfig, FakePrinter, FakeSaveVariables,
                               command_error, error)
from tests.test_plugins_fakes import (FakeBedMesh, FakeGCmd, FakeHeaterBed,
                                      FakeStartReport, FakeZMesh,
                                      ScriptedGCode, load)

REF = (153.0, 173.3)
SCREW_OPTS = {
    "screw1": "19, 23", "screw1_name": "front left",
    "screw2": "278, 23", "screw2_name": "front right",
    "screw3": "248, 272", "screw3_name": "rear right",
    "screw4": "48, 272", "screw4_name": "rear left",
}
# a rectangle: with the zero reference at the back, a plane change can be
# largest at the rear left screw only when that screw is a corner of the hull
RECT_OPTS = dict(SCREW_OPTS, screw3="278, 272", screw4="19, 272")
A0, B0 = 2.44e-4, 2.7e-5     # the plane of the saved LiDAR mesh


def plane_mesh(a, b, x0=5.0, x1=269.0, y0=5.0, y1=265.0, n=12,
               name="lidar"):
    params = {"min_x": x0, "max_x": x1, "min_y": y0, "max_y": y1,
              "x_count": n, "y_count": n}
    rows = []
    for j in range(n):
        y = y0 + (y1 - y0) * j / (n - 1)
        rows.append([a * (x0 + (x1 - x0) * i / (n - 1) - REF[0])
                     + b * (y - REF[1]) for i in range(n)])
    return FakeZMesh(params, rows, name)


def entry(t, a_um=244, b_um=27, used=1, plate="textured_pei", bed=60,
          source="probe"):
    return [t, a_um, b_um, 31, 6, 144, source, bed, plate, "127.0",
            [5.0, 269.0, 5.0, 265.0], used, None]


class Lidar:
    def __init__(self):
        self.mesh_info = {}


class Env:
    def __init__(self, options=None, sections=None, variables=None,
                 sv=True, mesh=None):
        self.bs = load("bed_screw_watch")
        self.gcode = ScriptedGCode()
        self.printer = FakePrinter(gcode=self.gcode)
        self.sv = None
        if sv:
            self.sv = FakeSaveVariables(
                dict({"lidar_plate": "textured_pei",
                      "cal_twist_hours": 127.0}, **(variables or {})))
            self.printer.add_object("save_variables", self.sv)
            self.gcode.on("SAVE_VARIABLE", self._save)
        self.saves = 0
        self.save_error = None
        self.bed_mesh = FakeBedMesh(mesh if mesh is not None else
                                    plane_mesh(A0, B0))
        self.printer.add_object("bed_mesh", self.bed_mesh)
        self.bed = FakeHeaterBed(60.0, 60.0, self.gcode)
        self.printer.add_object("heater_bed", self.bed)
        self.sr = FakeStartReport()
        self.printer.add_object("start_report", self.sr)
        opts = dict(SCREW_OPTS)
        opts.update(options or {})
        self.config = FakeConfig(opts, self.printer, name="bed_screw_watch",
                                 sections=sections)
        self.obj = self.bs.load_config(self.config)
        self.clock = 1.8e9
        self.obj._wall = lambda: self.clock
        self.printer.send_event("klippy:ready")

    def _save(self, line):
        if self.save_error is not None:
            raise self.save_error
        m = re.match(r'SAVE_VARIABLE VARIABLE=(\S+) VALUE="(.*)"$', line)
        self.sv.allVariables = dict(self.sv.allVariables)
        self.sv.allVariables[m.group(1)] = ast.literal_eval(m.group(2))
        self.saves += 1

    def run(self, cmd, **params):
        self.gcode.responses[:] = []
        self.gcode.commands[cmd](FakeGCmd(params, self.gcode))
        return list(self.gcode.responses)

    def record(self, mesh=None, **params):
        self.clock += 3600.0
        if mesh is not None:
            self.bed_mesh.z_mesh = mesh
        return self.run("BED_SCREWS_RECORD", **params)

    @property
    def tilt(self):
        return self.sv.allVariables.get("bed_tilt")

    def status(self):
        return self.obj.get_status(0.0)


class RecordTest(unittest.TestCase):
    def test_record_appends_entry(self):
        env = Env()
        env.record()
        hist = env.tilt["hist"]
        self.assertEqual(len(hist), 1)
        e = hist[0]
        self.assertEqual(e[1:3], [244, 27])
        self.assertEqual(e[5], 144)
        self.assertEqual(e[6], "probe")
        self.assertEqual(e[7], 60)
        self.assertEqual(e[8], "textured_pei")
        self.assertEqual(e[9], "127.0")
        self.assertEqual(e[10], [5.0, 269.0, 5.0, 265.0])
        self.assertEqual(e[11], 1)
        self.assertEqual(len(e), 13)
        self.assertEqual(env.tilt["v"], 1)
        st = env.status()
        self.assertEqual(st["advice"], "")
        self.assertFalse(st["due"])
        self.assertEqual(st["prints"], 1)
        self.assertAlmostEqual(st["span"], 0.063, delta=0.001)
        self.assertEqual(len(st["screws"]), 4)
        # every value written is one token without double quotes
        line = env.gcode.lines_starting("SAVE_VARIABLE")[-1]
        self.assertEqual(len(line.split()), 3)
        self.assertEqual(line.count('"'), 2)

    def test_record_no_mesh(self):
        for mesh in (None,
                     plane_mesh(A0, B0, n=2),
                     FakeZMesh({"min_x": 5, "max_x": 269, "min_y": 5,
                                "max_y": 265},
                               [[float("nan")] * 5 for _ in range(5)])):
            env = Env()
            env.bed_mesh.z_mesh = mesh
            out = env.record()
            self.assertIn("bed screws: no mesh to fit", out)
            self.assertEqual(env.saves, 0)
            self.assertIsNone(env.tilt)

    def test_record_never_raises(self):
        env = Env()

        def broken():
            raise RuntimeError("boom")
        env.bed_mesh.get_mesh = broken
        out = env.record()
        self.assertTrue(any("boom" in r for r in out))
        env = Env()
        env.save_error = command_error("disk full")
        out = env.record()
        self.assertTrue(any("disk full" in r for r in out))
        env = Env()
        env.printer.objects.pop("start_report")
        env.printer.objects.pop("heater_bed")
        env.record()
        self.assertEqual(len(env.tilt["hist"]), 1)

    def test_corrupt_bed_tilt_reset(self):
        for bad in ("garbage", {"v": 99}, {"v": 1, "hist": [[1, 2]]}):
            env = Env(variables={"bed_tilt": bad})
            st = env.status()   # a corrupt value never breaks the status
            self.assertEqual(st["advice"], "")
            out = env.record()
            msgs = [r for r in out if "bed_tilt" in r]
            self.assertEqual(len(msgs), 1, out)
            self.assertEqual(env.tilt["v"], 1)
            self.assertEqual(len(env.tilt["hist"]), 1)

    def test_no_save_variables_keeps_history_in_memory(self):
        env = Env(sv=False)
        env.record()
        env.record()
        self.assertEqual(env.status()["prints"], 2)

    def test_small_mesh_unused_without_shape(self):
        env = Env()
        env.record(plane_mesh(A0, B0, 123, 183, 143.3, 203.3))
        e = env.tilt["hist"][-1]
        self.assertEqual(e[11], 0)
        self.assertIsNone(env.tilt.get("shape"))
        self.assertEqual(env.status()["prints"], 0)

    def test_small_mesh_used_with_shape(self):
        env = Env()
        env.record()
        shape = env.tilt["shape"]
        self.assertEqual(shape["plate"], "textured_pei")
        self.assertEqual(len(shape["z"]), 6)
        full_err = env.tilt["hist"][-1][4]
        env.record(plane_mesh(A0, B0, 98, 208, 118.3, 228.3))
        e = env.tilt["hist"][-1]
        self.assertEqual(e[11], 1)
        self.assertGreater(e[4], full_err)
        self.assertEqual(e[1:3], [244, 27])
        # another plate: its shape map is not this one
        env.sv.allVariables["lidar_plate"] = "smooth"
        env.record(plane_mesh(A0, B0, 98, 208, 118.3, 228.3))
        self.assertEqual(env.tilt["hist"][-1][11], 0)

    def test_small_mesh_says_little_about_the_screws(self):
        """2026-12-31: a 70 x 85 mm mesh, then one of 219 x 193 mm with 97 um
        between them at a screw, on the same area within 40 um: a false
        "rear left down 0.18 mm". The glass isn't flat, its shape tilts a
        small mesh (16 um per half mesh size beyond it, 12 LiDAR meshes)."""
        full = plane_mesh(A0, B0)
        env = Env(mesh=full)
        env.record()                    # the shape map of this plate
        env.clock += 60.0
        env.run("SCREWS_ADJUSTED")
        out = env.record(plane_mesh(288e-6, 80e-6, 93.0, 163.0, 93.0, 178.3,
                                    5))
        self.assertIn("not used (error 0.0", out[0])
        self.assertEqual(env.tilt["hist"][-1][11], 0)
        self.assertGreater(env.tilt["hist"][-1][4], 50)
        out = env.record(plane_mesh(595e-6, -310e-6, 5.3, 224.7, 48.3, 241.7,
                                    10))
        self.assertEqual(len(out), 1, out)
        self.assertIsNone(env.tilt.get("flag"))
        self.assertEqual(env.tilt["hist"][-1][11], 1)

    def test_error_beyond_the_mesh(self):
        bs = load("bed_screw_watch")
        foot = [100.0, 200.0, 50.0, 250.0]
        self.assertEqual(bs.beyond(foot, 100.0, 250.0), 0.0)
        self.assertEqual(bs.beyond(foot, 150.0, 60.0), 0.0)
        self.assertAlmostEqual(bs.beyond(foot, 250.0, 150.0), 1.0)
        self.assertAlmostEqual(bs.beyond(foot, 0.0, 350.0), 5 ** 0.5)

    def test_full_mesh_stores_saddle(self):
        env = Env()
        env.record()
        self.assertEqual(env.tilt["hist"][-1][12], 0)
        env.record(plane_mesh(A0, B0, 123, 183, 143.3, 203.3))
        self.assertIsNone(env.tilt["hist"][-1][12])


def screw_moved(i, m, screws):
    """Slopes after screw i moved by m (the least squares plane through
    the screw heights: the bed settles on its springs)."""
    n = len(screws)
    cx = sum(x for x, _ in screws) / n
    cy = sum(y for _, y in screws) / n
    sxx = sum((x - cx) ** 2 for x, _ in screws)
    syy = sum((y - cy) ** 2 for _, y in screws)
    sxy = sum((x - cx) * (y - cy) for x, y in screws)
    ex, ey = screws[i][0] - cx, screws[i][1] - cy
    det = sxx * syy - sxy * sxy
    return (m * (syy * ex - sxy * ey) / det,
            m * (sxx * ey - sxy * ex) / det)


DEFAULT_SCREWS = [(19.0, 23.0), (278.0, 23.0), (248.0, 272.0),
                  (48.0, 272.0)]
RECT_SCREWS = [(19.0, 23.0), (278.0, 23.0), (278.0, 272.0), (19.0, 272.0)]


class JumpTest(unittest.TestCase):
    def jumped(self, screws=RECT_SCREWS, i=3, m=0.5):
        a, b = screw_moved(i, m, screws)
        return plane_mesh(A0 + a, B0 + b)

    def test_jump_names_rear_left_default_layout(self):
        # M4 finding 3: with the default screws the largest change from the
        # zero reference is always at a front screw; the warning must name
        # the rear left one that was knocked
        env = Env()
        env.record()
        env.record()
        out = env.record(self.jumped(DEFAULT_SCREWS, 3, 0.4))
        flag = env.status()["flag"]
        self.assertIn("rear left up 0.40 mm", flag)
        self.assertNotIn("front left", flag)
        self.assertTrue(any("rear left" in r for r in out))
        self.assertIn(3, [i for i, _ in env.tilt["flag"]["moved"]])
        self.assertIn("rear left", env.sr.steps[-1][1]["msg"])

    def test_jump_front_right_down(self):
        env = Env()
        env.record()
        env.record(self.jumped(DEFAULT_SCREWS, 1, -0.3))
        self.assertIn("front right down 0.30 mm", env.status()["flag"])

    def test_jump_unknown_screw(self):
        # both rear screws raised: no single screw explains it
        env = Env()
        env.record()
        a0, b0 = screw_moved(2, 0.4, DEFAULT_SCREWS)
        a1, b1 = screw_moved(3, 0.4, DEFAULT_SCREWS)
        env.record(plane_mesh(A0 + a0 + a1, B0 + b0 + b1))
        flag = env.status()["flag"]
        self.assertIn("screw unknown", flag)
        self.assertEqual(env.tilt["flag"]["moved"], [])
        self.assertEqual(env.tilt["flag"]["screw"], -1)
        self.assertIn("unknown", env.sr.steps[-1][1]["msg"])

    def test_old_flag_still_shown(self):
        flag = {"time": "2026-01-01T10:00:00", "kind": "jump", "screw": 0,
                "mm": 0.14, "lead": None, "teeth": None, "confirmed": 0,
                "prev": {"a": 244.0, "b": 27.0, "err": 6.0}}
        env = Env(variables={"bed_tilt": {"v": 1, "base": None, "hist": [],
                                          "flag": flag}})
        self.assertIn("0.14 mm at front left", env.status()["flag"])

    def test_jump_flag_withdrawn(self):
        env = Env(options=RECT_OPTS)
        env.record()
        env.record()
        out = env.record(self.jumped())
        flag = env.status()["flag"]
        self.assertIn("rear left", flag)
        self.assertIn("SCREWS_ADJUSTED", flag)
        self.assertEqual(env.status()["advice"], flag)
        self.assertTrue(any("rear left" in r for r in out))
        self.assertIn([3, 0.5], env.tilt["flag"]["moved"])
        self.assertEqual(env.tilt["flag"]["confirmed"], 0)
        env.record(plane_mesh(A0, B0))
        self.assertEqual(env.status()["flag"], "")
        self.assertIsNone(env.tilt["flag"])
        # the one-off does not count in the estimate any more
        self.assertEqual(env.tilt["hist"][2][11], 0)
        self.assertEqual(env.status()["prints"], 3)

    def test_jump_confirmed(self):
        env = Env(options=RECT_OPTS)
        env.record()
        env.record()
        env.record(self.jumped())
        jump_time = env.tilt["flag"]["time"]
        env.record(self.jumped())
        flag = env.status()["flag"]
        self.assertIn("confirmed over 2 prints", flag)
        self.assertEqual(env.tilt["flag"]["confirmed"], 1)
        self.assertEqual(env.tilt["base"]["time"], jump_time)
        self.assertEqual(env.status()["prints"], 2)

    def test_jump_names_lead_screw(self):
        env = Env(options={"z_screw1": "0, 0", "z_screw2": "300, 0",
                           "z_screw3": "150, 300", "z_tooth": "0.125"})
        env.record()
        env.record(plane_mesh(A0, B0 + 0.25 / 300))
        self.assertIn("lead screw 3 looks +2 tooth off", env.status()["flag"])
        self.assertEqual(env.tilt["flag"]["lead"], 3)
        self.assertEqual(env.tilt["flag"]["teeth"], 2)

    def test_open_flag_settled_by_same_class_only(self):
        # M4 finding 6: a print on another plate neither confirms nor
        # withdraws the open warning
        env = Env(options=RECT_OPTS)
        env.record()
        env.record()
        env.record(self.jumped())
        flag_time = env.tilt["flag"]["time"]
        env.sv.allVariables["lidar_plate"] = "smooth_pei"
        env.record(self.jumped())
        self.assertEqual(env.tilt["flag"]["confirmed"], 0)
        self.assertIsNone(env.tilt["base"])
        env.record(plane_mesh(A0, B0))
        self.assertIsNotNone(env.tilt["flag"])
        self.assertEqual(env.tilt["flag"]["confirmed"], 0)
        env.sv.allVariables["lidar_plate"] = "textured_pei"
        out = env.record(plane_mesh(A0, B0))
        self.assertIsNone(env.tilt["flag"])
        self.assertTrue(any(flag_time in r and "withdrawn" in r
                            for r in out), out)

    def test_other_plate_no_jump(self):
        env = Env(options=RECT_OPTS)
        env.record()
        env.sv.allVariables["lidar_plate"] = "smooth_pei"
        env.record(self.jumped())
        self.assertEqual(env.status()["flag"], "")
        self.assertIsNone(env.tilt["flag"])

    def test_screws_adjusted_resets(self):
        env = Env(options=RECT_OPTS)
        env.record()
        env.record(self.jumped())
        self.assertTrue(env.status()["flag"])
        env.clock += 60
        env.run("SCREWS_ADJUSTED", NOTE="new springs!")
        base = env.tilt["base"]
        self.assertEqual(base["note"], "new_springs_")
        self.assertEqual(base["reason"], "SCREWS_ADJUSTED")
        self.assertIsNone(env.tilt["flag"])
        st = env.status()
        self.assertEqual(st["flag"], "")
        self.assertEqual(st["prints"], 0)
        # no jump against the entries before the new baseline
        env.record(plane_mesh(A0, B0))
        self.assertIsNone(env.tilt["flag"])


class AdviceTest(unittest.TestCase):
    def test_due_after_min_prints(self):
        a = 0.21 / 259
        env = Env()
        env.record(plane_mesh(a, 0.0))
        env.record(plane_mesh(a, 0.0))
        self.assertEqual(env.status()["advice"], "")
        self.assertFalse(env.status()["due"])
        env.record(plane_mesh(a, 0.0))
        st = env.status()
        self.assertTrue(st["due"])
        self.assertTrue(st["advice"].startswith("span 0.21 mm"),
                        st["advice"])
        self.assertNotIn('"', st["advice"])
        self.assertIn("CCW", st["advice"])
        self.assertEqual(st["text"], st["advice"])
        self.assertEqual(st["prints"], 3)
        moved = [s for s in st["screws"] if s["dir"]]
        self.assertTrue(moved)
        self.assertTrue(all(s["turns"] > 0 for s in moved))

    def assert_gcode_safe(self, st):
        # MAINTENANCE_STATUS puts these into RESPOND MSG="...": klippy cuts
        # a line at ';' (and '#', '*' are no better), the open quote then
        # fails with "Malformed command"
        for key in ("advice", "text", "flag"):
            for ch in ';#*"':
                self.assertNotIn(ch, st[key], (key, st[key]))

    def test_status_strings_gcode_safe(self):
        a, b = 0.21 / 259, 0.3 / 249
        env = Env()
        for _ in range(3):
            env.record(plane_mesh(a, b))
        st = env.status()
        self.assertTrue(st["due"])
        turned = [s for s in st["screws"] if s["dir"]]
        self.assertGreaterEqual(len(turned), 2)
        self.assert_gcode_safe(st)
        for s_ in turned:
            self.assertIn(s_["name"], st["advice"])

    def test_screw_names_gcode_safe(self):
        a = 0.21 / 259
        opts = {"screw1_name": "front;left", "screw2_name": "front#right",
                "screw3_name": "rear*right", "screw4_name": 'rear "left"'}
        env = Env(options=opts)
        for _ in range(3):
            env.record(plane_mesh(a, 0.0))
        st = env.status()
        self.assertTrue(st["due"])
        self.assert_gcode_safe(st)
        env.record(plane_mesh(a - 0.001, 0.0001))
        st = env.status()
        self.assertTrue(st["flag"])
        self.assert_gcode_safe(st)

    def test_not_due_when_entries_disagree(self):
        a = 0.21 / 259
        env = Env()
        env.record(plane_mesh(a, 0.0))
        env.record(plane_mesh(a, 0.0))
        env.record(plane_mesh(a + 0.0012, 0.0))
        st = env.status()
        self.assertFalse(st["due"])
        self.assertEqual(st["advice"], st["flag"])

    def test_history_trim(self):
        hist = [entry("2026-01-%02dT10:00:00" % (i + 1,)) for i in range(28)]
        hist += [entry("2026-02-%02dT10:00:00" % (i + 1,)) for i in range(7)]
        env = Env(variables={"bed_tilt": {"v": 1, "base": None,
                                          "hist": hist}})
        env.record()
        h = env.tilt["hist"]
        self.assertEqual(len(h), 30)
        self.assertEqual(h[0][0], hist[6][0])
        self.assertNotEqual(h[-1][0], hist[-1][0])

    def test_report_step(self):
        env = Env()
        env.record()
        self.assertEqual(env.sr.steps[-1], ("tilt", {"msg": "span 0.06 mm"}))
        env = Env(options=RECT_OPTS)
        env.record()
        a, b = screw_moved(3, 0.5, RECT_SCREWS)
        env.record(plane_mesh(A0 + a, B0 + b))
        self.assertEqual(env.sr.steps[-1],
                         ("tilt", {"msg": "JUMP front right down 0.50 mm"
                                   " or rear left up 0.50 mm"}))

    def test_source_from_lidar_mesh_info(self):
        env = Env()
        lidar = Lidar()
        env.printer.add_object("lidar", lidar)
        env.sv.allVariables["lidar_twist"] = {"time": "2026-12-06T20:22"}

        def info(age):
            return {"method": "lidar level 2 continuous",
                    "time": time.strftime("%Y-%m-%dT%H:%M:%S",
                                          time.localtime(env.clock - age))}
        env.clock += 3600
        lidar.mesh_info["lidar"] = info(30)
        env.run("BED_SCREWS_RECORD")
        e = env.tilt["hist"][-1]
        self.assertEqual(e[6], "lidar2")
        self.assertEqual(e[9], "2026-12-06T20:22")
        env.clock += 3600
        lidar.mesh_info["lidar"] = info(180)
        env.run("BED_SCREWS_RECORD")
        e = env.tilt["hist"][-1]
        self.assertEqual(e[6], "probe")
        self.assertEqual(e[9], "127.0")
        env.record(SOURCE="test run")
        self.assertEqual(env.tilt["hist"][-1][6], "test_run")

    def test_status_and_shape_commands(self):
        env = Env()
        env.record()
        out = env.run("BED_SCREWS_STATUS", ALL=1)
        text = "\n".join(out)
        self.assertIn("front left", text)
        self.assertIn("textured_pei", text)
        env.clock += 10
        env.run("BED_SCREWS_SHAPE")
        self.assertEqual(env.tilt["shape"]["plate"], "textured_pei")
        env.bed_mesh.z_mesh = plane_mesh(A0, B0, 123, 183, 143.3, 203.3)
        with self.assertRaises(command_error):
            env.run("BED_SCREWS_SHAPE")

    def test_status_cached(self):
        env = Env()
        env.record()
        st = env.status()
        self.assertIs(env.status(), st)
        env.record()
        self.assertIsNot(env.status(), st)


class ConfigTest(unittest.TestCase):
    FULL = {"pitch": "0.7", "cw_raises": "True", "deadband": "0.02",
            "advise_above": "0.15", "min_prints": "3", "history": "30",
            "min_span": "120", "max_error": "0.05", "jump": "0.08",
            "z_screw1": "0, 0", "z_screw2": "300, 0", "z_screw3": "150, 300",
            "z_tooth": "0.125", "touch_passes": "2", "touch_samples": "3",
            "touch_max_diff": "0.02", "touch_z": "3.0", "touch_tol": "0.02"}

    def test_every_option_read(self):
        env = Env(options=self.FULL)
        self.assertEqual(env.config.get_unread_options(), set())

    def test_screws_from_screws_tilt_adjust(self):
        sta = {"use_probe_xy_offsets": "True", "screw1": "19, 23",
               "screw2": "278, 23", "screw3": "248, 272",
               "screw3_name": "back right", "screw4": "48, 272"}
        printer = FakePrinter()
        config = FakeConfig({}, printer, name="bed_screw_watch",
                            sections={"screws_tilt_adjust": sta})
        obj = load("bed_screw_watch").load_config(config)
        self.assertEqual(obj.screws, [(19.0, 23.0), (278.0, 23.0),
                                      (248.0, 272.0), (48.0, 272.0)])
        self.assertEqual(obj.names, ["front left", "front right",
                                     "back right", "rear left"])
        for bad in (dict(sta, use_probe_xy_offsets="False"), None):
            sections = {"screws_tilt_adjust": bad} if bad else {}
            config = FakeConfig({}, FakePrinter(), name="bed_screw_watch",
                                sections=sections)
            with self.assertRaises(error):
                load("bed_screw_watch").load_config(config)

    def test_bad_lead_screws(self):
        printer = FakePrinter()
        config = FakeConfig(dict(SCREW_OPTS, z_screw1="0, 0"), printer,
                            name="bed_screw_watch")
        with self.assertRaises(error):
            load("bed_screw_watch").load_config(config)


if __name__ == "__main__":
    unittest.main()
