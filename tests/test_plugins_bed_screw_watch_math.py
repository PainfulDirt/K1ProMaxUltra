"""bed_screw_watch: the pure math (plane fit, shape map, advice, jumps).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_bed_screw_watch_math.py
"""
import math
import os
import re
import unittest

from tests.klippy_stub import ROOT
from tests.test_plugins_fakes import load

SCREWS = [(19.0, 23.0), (278.0, 23.0), (248.0, 272.0), (48.0, 272.0)]
NAMES = ["front left", "front right", "rear right", "rear left"]
REF = (153.0, 173.3)


def read_mesh(path):
    """Port of proto_fit.py's read_mesh: [bed_mesh lidar] of save_config."""
    with open(path) as f:
        txt = f.read()
    blk = txt.split("[bed_mesh lidar]")[1]
    rows = []
    for line in blk.splitlines():
        m = re.match(r"#\*#\s+(-?\d.*)$", line)
        if m and "," in m.group(1):
            rows.append([float(v) for v in m.group(1).split(",")])

    def g(k):
        return float(re.search(r"%s = ([-\d.]+)" % k, blk).group(1))
    params = {"min_x": g("min_x"), "max_x": g("max_x"),
              "min_y": g("min_y"), "max_y": g("max_y")}
    return params, rows


def grid(x0, x1, y0, y1, nx, ny, f):
    params = {"min_x": x0, "max_x": x1, "min_y": y0, "max_y": y1}
    rows = []
    for j in range(ny):
        y = y0 + (y1 - y0) * j / (ny - 1)
        rows.append([f(x0 + (x1 - x0) * i / (nx - 1), y) for i in range(nx)])
    return params, rows


class MathTest(unittest.TestCase):
    def setUp(self):
        self.bs = load("bed_screw_watch")

    def test_fit_plane_exact(self):
        pts = [(x, y, 0.5 + 2e-4 * (x - 100) - 3e-5 * (y - 50))
               for x in range(0, 300, 50) for y in range(0, 300, 60)]
        fit = self.bs.fit_plane(pts)
        self.assertAlmostEqual(fit.a, 2e-4, places=12)
        self.assertAlmostEqual(fit.b, -3e-5, places=12)
        self.assertLess(fit.rms, 1e-9)
        self.assertEqual(fit.n, len(pts))
        self.assertAlmostEqual(self.bs.predict(fit, 100, 50), 0.5, places=9)

    def test_fit_plane_degenerate(self):
        line = [(x, 2 * x, 0.1) for x in range(10)]
        with self.assertRaises(ValueError):
            self.bs.fit_plane(line)
        few = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (2, 3, 0)]
        with self.assertRaises(ValueError):
            self.bs.fit_plane(few)

    def test_saved_mesh_numbers(self):
        params, rows = read_mesh(os.path.join(
            ROOT, "tests", "fixtures", "bed_mesh_12x12.cfg"))
        pts = self.bs.mesh_points(params, rows)
        self.assertEqual(len(pts), 144)
        fit = self.bs.fit_plane(pts)
        self.assertAlmostEqual(fit.a * 1e5, 24.4, delta=0.1)
        self.assertAlmostEqual(fit.b * 1e5, 2.7, delta=0.1)
        self.assertAlmostEqual(fit.rms * 1e3, 30.7, delta=0.2)
        h = self.bs.screw_heights(fit.a, fit.b, SCREWS, REF)
        mean = sum(h) / 4
        for got, want in zip(h, [-0.035, 0.028, 0.028, -0.021]):
            self.assertAlmostEqual(got - mean, want, delta=0.001)
        self.assertAlmostEqual(max(h) - min(h), 0.063, delta=0.001)
        self.assertAlmostEqual(self.bs.predict_err(fit, 19, 23, fit.rms),
                               0.006, delta=0.001)

    def test_small_mesh_error_larger(self):
        def f(x, y):
            return 1e-4 * x + 0.003 * math.sin(x * 0.7 + y * 1.3)
        full = self.bs.fit_plane(self.bs.mesh_points(*grid(
            5, 269, 5, 265, 12, 12, f)))
        small = self.bs.fit_plane(self.bs.mesh_points(*grid(
            123, 183, 143.3, 203.3, 5, 5, f)))
        e_full = self.bs.predict_err(full, 19, 23, 0.01)
        e_small = self.bs.predict_err(small, 19, 23, 0.01)
        self.assertGreater(e_small, 5 * e_full)

    def test_mesh_points_drops_nan_and_thins(self):
        params, rows = grid(0, 290, 0, 290, 30, 30, lambda x, y: 0.0)
        rows[0][0] = float("nan")
        rows[1][1] = None
        pts = self.bs.mesh_points(params, rows)
        # 900 points, stride ceil(sqrt(900/400)) = 2: 15 x 15, one NaN
        self.assertEqual(len(pts), 224)
        self.assertTrue(all(z == z for _, _, z in pts))
        small = self.bs.mesh_points(*grid(0, 10, 0, 10, 3, 3,
                                          lambda x, y: 0.0))
        self.assertEqual(len(small), 9)

    def test_shape_removes_bowl(self):
        a = 1e-4

        def f(x, y):
            return 1e-6 * ((x - 150) ** 2 + (y - 150) ** 2) + a * x
        full_pts = self.bs.mesh_points(*grid(5, 295, 5, 295, 12, 12, f))
        full = self.bs.fit_plane(full_pts)
        shape = self.bs.shape_map(full_pts, full)
        self.assertEqual(len(shape["xs"]), 6)
        self.assertEqual(len(shape["z"]), 6)
        self.assertTrue(all(isinstance(v, int) for r in shape["z"] for v in r))
        small = self.bs.mesh_points(*grid(123, 183, 143.3, 203.3, 7, 7, f))
        raw = self.bs.fit_plane(small)
        flat = [(x, y, z - self.bs.shape_at(shape, x, y)) for x, y, z in small]
        fit = self.bs.fit_plane(flat)
        self.assertGreater(abs(raw.b), 4e-5)   # the bowl's local slope
        self.assertAlmostEqual(fit.a, a, delta=2e-5)
        self.assertAlmostEqual(fit.b, 0.0, delta=2e-5)

    def test_shape_at_clamped(self):
        shape = {"xs": [0, 100], "ys": [0, 100], "z": [[0, 10], [20, 30]]}
        self.assertAlmostEqual(self.bs.shape_at(shape, 50, 50), 0.015)
        self.assertAlmostEqual(self.bs.shape_at(shape, -50, -50), 0.0)
        self.assertAlmostEqual(self.bs.shape_at(shape, 500, 500), 0.030)

    def test_fit_saddle(self):
        def f(x, y):
            return 0.01 + 1e-4 * x + 2e-6 * (x - 150) * (y - 150)
        pts = self.bs.mesh_points(*grid(10, 290, 10, 290, 9, 9, f))
        fit = self.bs.fit_plane(pts)
        self.assertAlmostEqual(self.bs.fit_saddle(pts, fit), 2e-6, places=10)

    def test_estimate(self):
        est = self.bs.estimate([(1e-4, 0.0, 0.01), (2e-4, 1e-5, 0.01),
                                (4e-4, 0.0, 0.02)])
        # weights 1/err^2: 10000, 10000, 2500
        self.assertAlmostEqual(est["a"], (1e-4 + 2e-4 + 0.25 * 4e-4) / 2.25)
        self.assertAlmostEqual(est["err"], 1 / math.sqrt(22500))
        self.assertEqual(est["n"], 3)

    def test_turn_words(self):
        self.assertEqual(self.bs.turn_words(0.14, 0.7, True),
                         "raise 0.14 mm = CW 00:12 (1/5 turn)")
        self.assertEqual(self.bs.turn_words(-0.049, 0.7, True),
                         "lower 0.05 mm = CCW 00:04 (0.07 turn)")
        self.assertEqual(self.bs.turn_words(0.14, 0.7, False),
                         "raise 0.14 mm = CCW 00:12 (1/5 turn)")
        self.assertEqual(self.bs.turn_words(-0.7, 0.7, True),
                         "lower 0.70 mm = CCW 01:00 (1.00 turns)")
        self.assertEqual(self.bs.turn_words(0.35, 0.7, True),
                         "raise 0.35 mm = CW 00:30 (1/2 turn)")

    def test_advice_auto(self):
        r = self.bs.advice([-0.035, 0.028, 0.028, -0.021], NAMES, 0.7, True,
                           0.02)
        self.assertEqual(r["base"], 3)
        for got, want in zip(r["moves"], [0.014, -0.049, -0.049, 0.0]):
            self.assertAlmostEqual(got, want, places=9)
        self.assertFalse(r["capped"])
        self.assertAlmostEqual(r["span"], 0.063)
        self.assertIn("leave", r["lines"][0])
        self.assertTrue(r["lines"][0].startswith("front left   -0.035 mm   "))
        self.assertIn("CCW 00:04", r["lines"][1])
        self.assertIn("base", r["lines"][3])

    def test_advice_modes(self):
        h = [-0.035, 0.028, 0.028, -0.021]
        r = self.bs.advice(h, NAMES, 0.7, True, 0.02, ref="mean")
        self.assertIsNone(r["base"])
        self.assertAlmostEqual(r["target"], sum(h) / 4)
        for ref in ("front left", "1", 1, "FRONT_LEFT"):
            self.assertEqual(self.bs.advice(h, NAMES, 0.7, True, 0.02,
                                            ref=ref)["base"], 0)
        r = self.bs.advice(h, NAMES, 0.7, True, 0.02, direction="CW")
        self.assertTrue(all(m >= 0 for m in r["moves"]))
        self.assertTrue(all("CCW" not in l for l in r["lines"]))
        r = self.bs.advice(h, NAMES, 0.7, True, 0.02, direction="ccw")
        self.assertTrue(all(m <= 0 for m in r["moves"]))
        with self.assertRaises(ValueError):
            self.bs.advice(h, NAMES, 0.7, True, 0.02, ref="middle")
        with self.assertRaises(ValueError):
            self.bs.advice(h, NAMES, 0.7, True, 0.02, ref="5")

    def test_advice_cap(self):
        r = self.bs.advice([0, 0.9, 0, 0], NAMES, 0.7, True, 0.02,
                           ref="front left")
        self.assertAlmostEqual(r["moves"][1], -0.7)
        self.assertTrue(r["capped"])
        self.assertIn("then measure again", r["lines"][1])

    def test_classify_jump(self):
        z = [(0, 0), (300, 0), (150, 300)]
        prev = {"a": 0.0, "b": 0.0, "err": 0.005}
        cur = {"a": 0.0, "b": 0.25 / 300, "err": 0.005}
        kind, d = self.bs.classify_jump(prev, cur, SCREWS, REF, 0.08,
                                        z_screws=z, tooth=0.125)
        self.assertIn("lead screw 3", kind)
        self.assertIn("+2", kind)
        self.assertEqual(len(d), 4)
        kind, d = self.bs.classify_jump(prev, cur, SCREWS, REF, 0.08)
        self.assertEqual(kind, "possible Z belt tooth skip or knock")
        cur = {"a": 0.0, "b": 0.05 / 300, "err": 0.005}
        self.assertIsNone(self.bs.classify_jump(prev, cur, SCREWS, REF, 0.08,
                                                z_screws=z, tooth=0.125))


def screw_move(bs, screws, i, m):
    """Slopes (a, b) of the bed after screw i moved by m: the bed on its
    springs settles to the least squares plane through the screw heights
    (each point twice: fit_plane wants six)."""
    pts = [(x, y, m if j == i else 0.0) for j, (x, y) in enumerate(screws)]
    fit = bs.fit_plane(pts + pts)
    return fit.a, fit.b


class MovedScrewTest(unittest.TestCase):
    """M4 finding 3: name the screw that moved, not the one furthest from
    the zero reference (always a front one with the default layout)."""

    def setUp(self):
        self.bs = load("bed_screw_watch")

    def test_each_screw_named(self):
        for i in range(4):
            for m in (0.3, -0.2):
                a, b = screw_move(self.bs, SCREWS, i, m)
                got = self.bs.moved_screws(a, b, SCREWS)
                self.assertTrue(1 <= len(got) <= 2, (i, m, got))
                d = dict(got)
                self.assertIn(i, d, (i, m, got))
                self.assertAlmostEqual(d[i], m, places=6)

    def test_rear_left_named_with_default_layout(self):
        a, b = screw_move(self.bs, SCREWS, 3, 0.5)
        got = self.bs.moved_screws(a, b, SCREWS)
        self.assertIn(3, [i for i, _ in got])
        # the only other candidate is the opposite corner, moved the other
        # way: a plane can't tell those two apart
        for i, m in got:
            if i != 3:
                self.assertEqual(i, 1)
                self.assertLess(m, 0.0)

    def test_two_screws_unknown(self):
        # the rear edge raised (both rear screws): no single screw explains it
        pts = [(x, y, 0.3 if y > 200 else 0.0) for x, y in SCREWS]
        fit = self.bs.fit_plane(pts + pts)
        self.assertEqual(self.bs.moved_screws(fit.a, fit.b, SCREWS), [])
        # a plain X tilt: both left screws against both right ones
        self.assertEqual(self.bs.moved_screws(0.001, 0.0, SCREWS), [])

    def test_no_change(self):
        self.assertEqual(self.bs.moved_screws(0.0, 0.0, SCREWS), [])


if __name__ == "__main__":
    unittest.main()
