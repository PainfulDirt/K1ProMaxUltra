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
import urllib.error

import tests.lidar_fixture  # noqa: F401  (custom/ and helper/ on sys.path)

import lidar
import spike_shrink
import spike_zdrift
import spike_tare


class FakeMoonraker:
    """An opener(req, timeout) -> bytes answering like Moonraker; records
    every request as (method, url, body)."""

    def __init__(self, status, refuse=None):
        self.status, self.refuse, self.reqs = status, refuse, []

    def __call__(self, req, timeout):
        body = json.loads(req.data.decode()) if req.data else None
        self.reqs.append((req.get_method(), req.full_url, body))
        if self.refuse:
            raise urllib.error.HTTPError(req.full_url, self.refuse, "no",
                                         {}, None)
        if req.full_url.endswith("/printer/gcode/script"):
            return json.dumps({"result": "ok"}).encode()
        return json.dumps({"result": {"eventtime": 1.0,
                                      "status": self.status}}).encode()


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


# --- FL9 ----------------------------------------------------------------------
def _zrec(n, chamber, probe_z, bed=100.0, bed_tgt=100.0):
    return {"t": 1000.0 + 120 * n, "n": n, "bed": bed, "bed_tgt": bed_tgt,
            "chamber": chamber, "probe_z": probe_z,
            "lidar": {"last_result": {}}, "module_temp": None}


class ZDriftTest(unittest.TestCase):
    def test_fit_line_exact(self):
        xs = [20.0 + 1.5 * i for i in range(12)]
        slope, icpt, r2 = spike_zdrift.fit_line(xs, [0.006 * x + 1
                                                     for x in xs])
        self.assertAlmostEqual(slope, 0.006, places=9)
        self.assertAlmostEqual(icpt, 1.0, places=9)
        self.assertAlmostEqual(r2, 1.0, places=9)

    def test_fit_only_bed_stable(self):
        recs = [_zrec(i, 25.0 + i, 0.006 * (25.0 + i) + 1) for i in range(15)]
        # heating up and cooling down: far off the line, and excluded
        recs.insert(0, _zrec(-2, 24.0, 5.0, bed=40.0))
        recs.insert(1, _zrec(-1, 24.5, 5.0, bed=98.9))
        recs.append(_zrec(15, 40.0, -3.0, bed=101.2))
        f = spike_zdrift.fit_records(recs)
        self.assertEqual(f["n"], 15)
        self.assertEqual(f["excluded"], 3)
        self.assertAlmostEqual(f["slope"], 0.006, places=9)
        self.assertAlmostEqual(f["r2"], 1.0, places=9)
        self.assertAlmostEqual(f["span"], 14.0)
        self.assertTrue(spike_zdrift.go(f)[0])

    def test_go_rules(self):
        f = {"n": 10, "excluded": 0, "slope": 0.004, "intercept": 0.0,
             "r2": 0.95, "span": 12.0}
        self.assertFalse(spike_zdrift.go(f)[0])
        self.assertTrue(spike_zdrift.go(dict(f, slope=-0.005))[0])
        self.assertFalse(spike_zdrift.go(dict(f, slope=0.006, r2=0.7))[0])
        self.assertFalse(spike_zdrift.go(dict(f, slope=0.006, span=9.9))[0])

    def _log(self, mr, cycles=2):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        out = os.path.join(d, "zdrift.jsonl")
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = spike_zdrift.main(
                ["log", "--moonraker", "http://k1:7125", "--cycles",
                 str(cycles), "--interval", "120", "--chamber",
                 "temperature_sensor chamber_temp", "--out", out],
                opener=mr, sleep=lambda s: None, environ={})
        recs = []
        if os.path.exists(out):
            with open(out) as f:
                recs = [json.loads(x) for x in f]
        return rc, recs

    def test_log_cycle(self):
        st = {"probe": {"last_z_result": 0.123},
              "lidar": {"last_result": {"x": 1}, "preflight_ok": None},
              "heater_bed": {"temperature": 99.8, "target": 100.0},
              "extruder": {"temperature": 140.0},
              "temperature_sensor chamber_temp": {"temperature": 31.5}}
        mr = FakeMoonraker(st)
        rc, recs = self._log(mr)
        self.assertEqual(rc, 0)
        self.assertEqual(len(recs), 2)
        r = recs[1]
        for k in ("t", "n", "bed", "chamber", "probe_z", "lidar",
                  "module_temp"):
            self.assertIn(k, r)
        self.assertEqual((r["n"], r["bed"], r["bed_tgt"], r["chamber"],
                          r["probe_z"]), (1, 99.8, 100.0, 31.5, 0.123))
        self.assertEqual(r["lidar"], st["lidar"])
        posts = [q for q in mr.reqs if q[0] == "POST"]
        self.assertEqual(len(posts), 2)
        script = posts[1][2]["script"].split("\n")
        self.assertEqual(script[2], "G0 X150.00 Y150.00 F6000")
        self.assertEqual(script[3], "PROBE")
        self.assertEqual(script[-1], "LIDAR_SCAN NAME=zdrift_1 X=150.00"
                         " Y0=149.00 Y1=151.00")
        gets = [q[1] for q in mr.reqs if q[0] == "GET"]
        self.assertIn("temperature_sensor%20chamber_temp", gets[0])

    def test_log_refused_needs_human(self):
        rc, recs = self._log(FakeMoonraker({}, refuse=401))
        self.assertEqual(rc, 2)
        self.assertEqual(recs, [])


# --- FL10 ---------------------------------------------------------------------
def _tare_run(label, t0, n, step=0.0, seed=1, drift=0.002, sigma=0.5):
    rng = random.Random(seed)
    return [{"t": t0 + i, "label": label, "bed": 100.0, "bed_tgt": 100.0,
             "value": 100.0 + drift * (t0 + i) + step + rng.gauss(0, sigma)}
            for i in range(n)]


class TareTest(unittest.TestCase):
    def test_compare_detects_5g(self):
        empty = _tare_run("empty", 0, 600, seed=1)
        part = _tare_run("part5g", 600, 600, step=5.0, seed=2)
        c = spike_tare.compare(empty, part)
        self.assertAlmostEqual(c["sigma"], 0.5, delta=0.05)
        self.assertAlmostEqual(c["delta"], 5.0, delta=0.2)
        self.assertGreaterEqual(c["ratio"], 3)

    def test_compare_small_part_below_3_sigma(self):
        empty = _tare_run("empty", 0, 600, seed=3, sigma=2.0)
        part = _tare_run("part5g", 600, 600, step=5.0, seed=4, sigma=2.0)
        self.assertLess(spike_tare.compare(empty, part)["ratio"], 3)

    def test_compare_reads_w6_rows_and_skips_bed_off(self):
        def w6(r, bed=100.0):
            return {"t": r["t"], "ps": "standby", "layer": 0, "fil_mm": 0.0,
                    "bed": bed, "bed_tgt": 100.0, "fan": 0.0,
                    "lc": {"force_g": r["value"]}}
        empty = [w6(r) for r in _tare_run("empty", 0, 300, seed=5)]
        # a wild sample while the bed is 3 C off its target: left out
        empty.append(dict(w6(_tare_run("x", 300, 1)[0], bed=97.0),
                          lc={"force_g": 500.0}))
        part = _tare_run("part5g", 301, 300, step=5.0, seed=6)
        c = spike_tare.compare(empty, part)
        self.assertEqual(c["n_empty"], 300)
        self.assertGreaterEqual(c["ratio"], 3)

    def _log(self, mr, label="empty", samples=3):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        out = os.path.join(d, "tare.jsonl")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = spike_tare.main(
                ["log", "--moonraker", "http://k1:7125", "--label", label,
                 "--samples", str(samples), "--interval", "1", "--out", out],
                opener=mr, sleep=lambda s: None, environ={})
        recs = []
        if os.path.exists(out):
            with open(out) as f:
                recs = [json.loads(x) for x in f]
        return rc, recs, buf.getvalue()

    def test_log_records(self):
        st = {"load_cell_probe": {"force_g": 12.5, "tare_counts": 100,
                                  "is_calibrated": True, "name": "lc"},
              "heater_bed": {"temperature": 60.1, "target": 60.0}}
        mr = FakeMoonraker(st)
        rc, recs, out = self._log(mr)
        self.assertEqual(rc, 0)
        self.assertEqual(len(recs), 3)
        r = recs[0]
        self.assertEqual((r["label"], r["bed"], r["bed_tgt"], r["value"]),
                         ("empty", 60.1, 60.0, 12.5))
        self.assertEqual(r["lc"], {"force_g": 12.5, "tare_counts": 100})
        self.assertIn('"is_calibrated": true', out)   # full dict printed
        # constant value: not live
        self.assertIn("NO-GO", out)
        self.assertEqual([q[0] for q in mr.reqs], ["GET"] * 3)
        self.assertIn("load_cell_probe&heater_bed", mr.reqs[0][1])

    def test_log_refused_needs_human(self):
        rc, recs, out = self._log(FakeMoonraker({}, refuse=403))
        self.assertEqual(rc, 2)
        self.assertEqual(recs, [])


if __name__ == "__main__":
    unittest.main()
