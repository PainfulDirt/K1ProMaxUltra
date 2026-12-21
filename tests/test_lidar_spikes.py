"""LiDAR spikes (W3 FL8-FL10): helper/spike_shrink.py, spike_zdrift.py and
spike_tare.py on synthetic data. No printer, no socket. Run from the repo
root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_spikes.py'
"""
import contextlib
import io
import json
import os
import random
import shutil
import tempfile
import unittest

import tests.lidar_fixture  # noqa: F401  (custom/ and helper/ on sys.path)

import lidar
import spike_shrink


# --- FL8 ----------------------------------------------------------------------
PLATE_D, BAR_H = 30.0, 3.0         # plate 30 mm from the module, bar 3 mm high


def _cover(lo, hi, a, b):
    """Share of the bin [lo, hi] inside [a, b]."""
    return max(0.0, min(hi, b) - max(lo, a)) / (hi - lo)


def _bar_strip(sx, x0, x1, y0=40.0, y1=50.0, rng=None, noise=0.005,
               x_dir=-1.0):
    """One LIDAR_SCAN strip at laser X sx over a bar x0..x1, y0..y1, in the
    _save format (distances in um, -1 = empty). Each row's ends move by up
    to +-noise and each height by up to +-noise; a bin across an end reads
    the share of it on the bar."""
    rng = rng or random.Random(1)
    ys = [round(y0 - 2.8 + 0.4 * i, 4) for i in range(41)]
    rows = []
    for y in ys:
        a = x0 + rng.uniform(-noise, noise)
        b = x1 + rng.uniform(-noise, noise)
        r = []
        for k in range(lidar.NBINS):
            x = sx + x_dir * lidar.bin_center(k)
            on = _cover(x - lidar.BIN / 2, x + lidar.BIN / 2, a, b) \
                if y0 <= y <= y1 else 0.0
            d = PLATE_D - BAR_H * on + rng.uniform(-noise, noise)
            r.append(int(round(d * 1000)))
        rows.append(r)
    return {"x": sx, "z": 3.0, "x_dir": x_dir, "ys": ys,
            "bin": lidar.BIN, "bin_min": lidar.BIN_MIN, "rows": rows}


def _bar_run(seed, x0=50.0, length=100.0):
    """The two strips of one run, centred on the bar's ends."""
    rng = random.Random(seed)
    x1 = x0 + length
    return [_bar_strip(x0, x0, x1, rng=rng), _bar_strip(x1, x0, x1, rng=rng)]


class ShrinkTest(unittest.TestCase):
    def test_shrink_synthetic(self):
        runs = []
        for seed in range(5):
            e = []
            for scan in _bar_run(seed):
                e.extend(spike_shrink.edges(scan))
            runs.append(e)
        s = spike_shrink.summary(runs, 100.0)
        self.assertLess(s["length_std"], 0.01)
        self.assertLess(abs(s["error_pct"]), 0.01)
        self.assertLess(s["edge_rms"], 0.02)
        self.assertAlmostEqual(s["length_mean"], 100.0, delta=0.01)

    def test_shrink_sees_0_2_pct(self):
        runs = [spike_shrink.edges(s) for s in _bar_run(7, length=100.2)]
        s = spike_shrink.summary([runs[0] + runs[1]], 100.0)
        self.assertAlmostEqual(s["error_pct"], 0.2, delta=0.01)

    def test_edges_one_end_per_strip(self):
        e = spike_shrink.edges(_bar_run(3)[0])
        self.assertGreaterEqual(len(e), 20)
        for y, xl, xr in e:
            self.assertTrue(40.0 <= y <= 50.0)
            self.assertIsNone(xr)
            self.assertAlmostEqual(xl, 50.0, delta=0.02)

    def test_edges_flat_plate_refused(self):
        flat = _bar_strip(100.0, 500.0, 600.0)
        with self.assertRaises(ValueError):
            spike_shrink.edges(flat)

    def test_skewed_bar_length_square_to_ends(self):
        # ends 0.5 deg off square: the X length grows, the length doesn't
        e = []
        for scan in _bar_run(11):
            sl = 0.00873
            for y, xl, xr in spike_shrink.edges(scan):
                dx = sl * (y - 45.0)
                e.append((y, None if xl is None else xl + dx,
                          None if xr is None else xr + dx))
        length, rms, dropped = spike_shrink.run_length(e)
        self.assertAlmostEqual(length, 100.0 / (1 + sl * sl) ** 0.5,
                               delta=0.01)

    def test_cli_appends_and_reports(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        out = os.path.join(d, "shrink.jsonl")
        for rot in (0, 90):
            for seed in range(5):
                paths = []
                for i, scan in enumerate(_bar_run(seed + rot)):
                    p = os.path.join(d, "s%d_%d_%d.json" % (rot, seed, i))
                    with open(p, "w") as f:
                        json.dump(scan, f)
                    paths.append(p)
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = spike_shrink.main(["--nominal", "100", "--rot",
                                            str(rot), "--caliper", "100.01",
                                            "--out", out] + paths)
                self.assertEqual(rc, 0)
        with open(out) as f:
            lines = [json.loads(x) for x in f]
        self.assertEqual(len(lines), 10)
        self.assertEqual(set(lines[0]), {"time", "rot", "nominal", "caliper",
                                         "length", "edge_rms"})
        go, per = spike_shrink.verdict(lines)
        self.assertTrue(go, per)
        # one rotation only, or a caliper 0.1 mm off: NO-GO
        self.assertFalse(spike_shrink.verdict(lines[:5])[0])
        bad = [dict(x, caliper=100.1) for x in lines]
        go, per = spike_shrink.verdict(bad)
        self.assertFalse(go)
        self.assertIn("caliper", per[0]["why"])


if __name__ == "__main__":
    unittest.main()
