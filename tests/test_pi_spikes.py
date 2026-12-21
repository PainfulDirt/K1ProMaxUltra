"""Tests of the FG11/FG22 measurement spikes (pi/spikes/loadcell_log.py and
pi/spikes/loadcell_report.py) on synthetic rows. No printer, no socket.

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_spikes.py' -v
"""
import contextlib
import importlib.util
import io
import json
import math
import os
import tempfile
import unittest

from tests.pi_util import PI_DIR, FakeOpener

SPIKES = os.path.join(PI_DIR, "spikes")


def _load(name):
    spec = importlib.util.spec_from_file_location(
        "spike_" + name, os.path.join(SPIKES, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


log_mod = _load("loadcell_log")
rep = _load("loadcell_report")


def row(t, force, ps="printing", layer=0, fil=0.0, bed=60.0, bed_tgt=60.0,
        fan=0.0, span=False):
    lc = {"force_g": force}
    if span:
        lc.update(min_force_g=force - 2, max_force_g=force + 2)
    return {"t": t, "ps": ps, "layer": layer, "fil_mm": fil, "bed": bed,
            "bed_tgt": bed_tgt, "fan": fan, "lc": lc}


def print_rows():
    """A 100 g print: tare 1000 g before layer 1 (t=40), 1100 g at the end,
    33000 mm of filament from layer 1 to the end."""
    rows = []
    for t in range(0, 100):
        layer = 0 if t < 40 else 1 + (t - 40) // 10
        force = 1000.0 if t < 40 else (1050.0 if t < 60 else 1100.0)
        fil = 0.0 if t < 40 else 33000.0 * (t - 40) / 59
        rows.append(row(float(t), force, layer=layer, fil=fil))
    for t in range(100, 130):
        rows.append(row(float(t), 1100.0, ps="complete", layer=7, fil=33000.0))
    return rows


class TestReport(unittest.TestCase):
    def test_drift_slope(self):
        rows = [row(float(t), 1000.0 + 6.0 * t / 7200, ps="standby")
                for t in range(0, 7201, 60)]
        # printing rows are ignored
        rows += [row(8000.0 + t, 5000.0) for t in range(10)]
        self.assertAlmostEqual(rep.drift_g_per_h(rows), 3.0, delta=0.01)

    def test_mass_estimate(self):
        m_lc, m_exp = rep.mass_estimate(print_rows())
        self.assertAlmostEqual(m_lc, 100.0, delta=1e-6)
        expected = 33000 * math.pi * 0.875 ** 2 * 1.24 / 1000
        self.assertAlmostEqual(m_exp, expected, delta=0.1)
        self.assertAlmostEqual(m_exp, 98.4, delta=0.1)
        m_lc, _ = rep.mass_estimate(print_rows(), cal=1.02)
        self.assertAlmostEqual(m_lc, 102.0, delta=1e-6)

    def test_mass_estimate_needs_layer_1(self):
        rows = [row(float(t), 1000.0) for t in range(50)]
        with self.assertRaises(ValueError):
            rep.mass_estimate(rows)

    def test_fg11_go_and_no_go(self):
        ok = [(102.0, 100.0), (98.0, 100.0), (60.0, 60.0)]
        v = rep.verdicts(drift=1.0, prints=ok)
        self.assertEqual(v["FG11"][0], "GO", v)
        # just above 2 %
        v = rep.verdicts(drift=1.0, prints=[(102.1, 100.0)] + ok[1:])
        self.assertEqual(v["FG11"][0], "NO-GO")
        # drift above 3 g/h
        self.assertEqual(rep.verdicts(drift=-3.1, prints=ok)["FG11"][0], "NO-GO")
        self.assertEqual(rep.verdicts(drift=3.0, prints=ok)["FG11"][0], "GO")
        # no idle run, or only 2 prints of >= 50 g
        self.assertEqual(rep.verdicts(drift=None, prints=ok)["FG11"][0], "NO-GO")
        v = rep.verdicts(drift=1.0, prints=ok[:2] + [(30.0, 30.0)])
        self.assertEqual(v["FG11"][0], "NO-GO")
        self.assertIn("3", v["FG11"][1])

    def test_collision_need_raw_without_span(self):
        rows = [row(float(t), 1000.0 + (t % 3)) for t in range(200)]
        noise = rep.collision_noise(rows)
        self.assertFalse(noise["span_available"])
        v = rep.verdicts(noise=noise, noise_prints=5)
        self.assertEqual(v["FG22"][0], "NEED-RAW")

    def test_collision_go(self):
        rows = [row(float(t), 1000.0 + (t % 3), span=True) for t in range(200)]
        noise = rep.collision_noise(rows)
        self.assertTrue(noise["span_available"])
        self.assertLessEqual(noise["max"], 2.0)
        self.assertEqual(rep.verdicts(noise=noise, noise_prints=5)["FG22"][0], "GO")
        # fewer than 5 normal prints: no verdict yet
        self.assertEqual(rep.verdicts(noise=noise, noise_prints=4)["FG22"][0],
                         "NO-GO")

    def test_collision_no_go_on_spike(self):
        rows = [row(float(t), 1000.0 + (t % 3), span=True) for t in range(2000)]
        rows[1000]["lc"]["force_g"] = 1200.0
        noise = rep.collision_noise(rows)
        self.assertGreaterEqual(noise["max"], 197.0)
        v = rep.verdicts(noise=noise, noise_prints=5)
        self.assertEqual(v["FG22"][0], "NO-GO")
        self.assertIn("150", v["FG22"][1])

    def test_collision_noise_only_while_printing(self):
        rows = [row(float(t), 1000.0, span=True) for t in range(100)]
        rows.append(row(100.0, 9000.0, ps="standby", span=True))
        self.assertEqual(rep.collision_noise(rows)["max"], 0.0)

    def test_fan_steps(self):
        rows = [row(float(t), 1000.0 if t < 50 else 990.0,
                    fan=0.0 if t < 50 else 1.0) for t in range(100)]
        steps = rep.fan_steps(rows)
        self.assertEqual(len(steps), 1)
        self.assertAlmostEqual(steps[0][0], 1.0)
        self.assertAlmostEqual(steps[0][1], -10.0)

    def test_load_and_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.jsonl")
            with open(path, "w") as f:
                for r in print_rows():
                    f.write(json.dumps(r) + "\n")
                f.write("not json\n")
            self.assertEqual(len(rep.load(path)), 130)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = rep.main([path, "--scale-g", "100"])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("FG11: NO-GO (", text)
            self.assertIn("FG22: NEED-RAW (", text)


class TestLogger(unittest.TestCase):
    LIST = {"result": {"objects": ["extruder", "load_cell_probe", "load_cell",
                                   "heater_bed"]}}
    STATUS = {"result": {"status": {"load_cell_probe": {
        "force_g": 12.5, "min_force_g": 10.0, "max_force_g": 15.0,
        "is_calibrated": True, "name": "lc"}}}}

    def test_logger_discover_is_read_only(self):
        opener = FakeOpener(json.dumps(self.LIST).encode(),
                            json.dumps(self.STATUS).encode())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = log_mod.main(["--printer", "http://p:7125", "--discover"],
                              opener=opener)
        self.assertEqual(rc, 0)
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual({c[1] for c in opener.calls}, {"GET"})
        self.assertTrue(all(c[3] is None for c in opener.calls))
        text = out.getvalue()
        self.assertIn("load_cell_probe", text)
        self.assertNotIn("extruder", text.split("\n")[0])
        self.assertIn('"force_g": true', text)
        self.assertIn('"tare_counts": false', text)

    def test_log_line_format(self):
        status = {"result": {"status": {
            "print_stats": {"state": "printing", "filament_used": 123.4,
                            "info": {"current_layer": 3}},
            "heater_bed": {"temperature": 60.1, "target": 60.0},
            "fan": {"speed": 0.5},
            "load_cell_probe": {"force_g": 12.5, "is_calibrated": True,
                                "name": "x", "tare_counts": 100}}}}
        opener = FakeOpener(json.dumps(status).encode(), default=None)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "log.jsonl")
            rc = log_mod.main(["--printer", "http://p:7125", "--out", out,
                               "--duration", "0"], opener=opener,
                              sleep=lambda s: None)
            self.assertEqual(rc, 0)
            with open(out) as f:
                lines = [json.loads(l) for l in f]
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(set(line), {"t", "ps", "layer", "fil_mm", "bed",
                                     "bed_tgt", "fan", "lc"})
        self.assertEqual((line["ps"], line["layer"], line["fil_mm"], line["bed"],
                          line["bed_tgt"], line["fan"]),
                         ("printing", 3, 123.4, 60.1, 60.0, 0.5))
        self.assertEqual(line["lc"], {"force_g": 12.5, "tare_counts": 100})
        self.assertEqual({c[1] for c in opener.calls}, {"GET"})

    def test_api_key_from_named_env(self):
        opener = FakeOpener(json.dumps(self.LIST).encode(),
                            json.dumps(self.STATUS).encode())
        with contextlib.redirect_stdout(io.StringIO()):
            log_mod.main(["--printer", "http://p:7125", "--discover",
                          "--api-key-env", "LC_KEY"], opener=opener,
                         environ={"LC_KEY": "k" * 32})
        self.assertEqual(FakeOpener.header(opener.calls[0], "X-Api-Key"), "k" * 32)


if __name__ == "__main__":
    unittest.main()
