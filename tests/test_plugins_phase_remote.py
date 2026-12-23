"""phase_remote: a stroke calculated on the Pi gives what the plugin's own
lockin returns, any failure falls back to that one, and a finished
calibration marks its maintenance item.

    python3 -I -m unittest discover -s tests -t . -p test_plugins_phase_remote.py
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest

from tests.klippy_stub import ROOT
from tests.test_plugins_fakes import load

HAVE_NUMPY = importlib.util.find_spec("numpy") is not None

INIT = '''
class PhaseCorrection:
    harmonics = [1, 2, 4]
    def __init__(self):
        self.ran = []
    def _measure(self, gcmd, module, cls):
        self.ran.append(cls)
'''
MEASURE = '''
import numpy as np
FMAX_FRACTION, FMAX_DEFAULT = 0.375, 1200.0
class CaptureData:
    def __init__(self, t, acc, theta, pos):
        self.t, self.acc, self.theta, self.pos = t, acc, theta, pos
        self.fs = 1.0 / np.median(np.diff(t))
def sample_gap(t, lo, hi):
    d = np.diff(t[(t >= lo) & (t <= hi)])
    return float(d.max()), float(np.median(d))
class Runner:
    def lockin(self, m, cap, v, hs, axes=False):
        idx = np.arange(5, len(cap.t) - 5)
        if v > 900:
            raise self.gcmd.error("cruise too short")
        cap.cs_scale = self.current_scale(m, v, cap, idx)
        if axes:
            self.axes.setdefault(m.name, []).append({"along": 1.0})
        return {h: complex(np.mean(cap.acc[idx] * np.exp(
            -1j * h * cap.theta[idx]))) for h in hs}, 0.5, idx
    def lockin3(self, m, cap, v, hs, axes=False, per_axis=False):
        _, _, idx = self.lockin(m, cap, v, hs, axes=axes)
        out = {h: np.mean(cap.xyz[idx] * np.exp(
            -1j * h * cap.theta[idx])[:, None], axis=0) for h in hs}
        return out, np.ones(3) if per_axis else 1.0, idx
    def log_run(self, m, v, sgn, cap, idx, cs, nz, kind=None, **extra):
        self.run_log.append(dict(
            extra, z3={"1": float(np.sum(cap.xyz[idx]))},
            samples=len(idx), t=[float(cap.t[0]), float(cap.t[idx[0]]),
                                 float(cap.t[idx[-1]]), float(cap.t[-1])]))
'''
VERIFY = '''
from .measure import Runner
class Verification(Runner):
    @staticmethod
    def disp_spectrum(cap, idx):
        return cap.t[idx], cap.acc[idx]
'''
PLOTS = '''
THEME = "light"
_last = {"error": None}
def status():
    return {"error": None}
'''


class Chan:
    """The service without a socket."""

    def __init__(self, phase):
        self.phase, self.waiting, self.fail = phase, 0, None

    def call(self, req, timeout):
        if self.fail:
            raise self.fail
        try:
            return self.phase.stroke(req)
        except ValueError as e:
            from extras import shaper_remote
            raise shaper_remote.RemoteError(str(e))

    def close(self):
        pass


@unittest.skipUnless(HAVE_NUMPY, "needs numpy")
class TestPhaseRemote(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = os.path.join(self.tmp.name, "phase_correction")
        os.mkdir(d)
        for n, src in (("__init__", INIT), ("measure", MEASURE),
                       ("verify", VERIFY), ("plots", PLOTS), ("report", ""),
                       ("metrics", "")):
            with open(os.path.join(d, n + ".py"), "w") as f:
                f.write(src)
        sys.path.insert(0, self.tmp.name)
        sys.path.insert(0, os.path.join(ROOT, "helper"))
        self.forget()
        import lidar_phase
        import phase_correction
        self.phase = lidar_phase
        self.folder, lidar_phase.FOLDER = lidar_phase.FOLDER, d
        self.pc = phase_correction.PhaseCorrection()
        self.scripts = []
        gcode = types.SimpleNamespace(
            run_script_from_command=self.scripts.append)
        printer = types.SimpleNamespace(
            get_reactor=lambda: None, load_object=lambda c, n: self.pc,
            lookup_object=lambda n: gcode)
        load("shaper_remote")
        self.mod = load("phase_remote")
        self.pr = self.mod.load_config(types.SimpleNamespace(
            get_printer=lambda: printer,
            get=lambda k, d=None: d or "127.0.0.1:1"))

    def forget(self):
        for n in [n for n in sys.modules if n.split(".")[0] in (
                "phase_correction", "phase_plugin")]:
            del sys.modules[n]

    def tearDown(self):
        self.phase.FOLDER = self.folder
        self.forget()
        sys.path.remove(self.tmp.name)
        self.tmp.cleanup()

    def stroke(self):
        import numpy as np
        from phase_correction import measure, verify
        run = verify.Verification()
        run.pc, run.axes, run.run_log, run.said = self.pc, {}, [], []
        run.info = run.said.append
        run._warn = lambda s: s
        run.gcmd = types.SimpleNamespace(
            error=RuntimeError, respond_info=run.said.append)
        run.current_scale = lambda m, v, cap, idx: [int(idx[0]), int(idx[-1])]
        t = np.arange(400) / 3200.0 + 7.0
        xyz = np.stack([np.sin(400 * t), np.cos(300 * t), t], 1)
        cap = measure.CaptureData(t, xyz[:, 0], 500.0 * t, 50.0 * t)
        cap.xyz = xyz
        m = types.SimpleNamespace(
            name="x", label="x", chip_name="a", u=[1.0, 0.0, 0.0],
            period=0.8, fs=3200.0, measurable=lambda h, v: True)
        return run, m, cap

    def test_same_numbers_as_the_plugin(self):
        import numpy as np
        for method, kw in (("lockin", {}), ("lockin3", {}),
                           ("lockin3", {"per_axis": True})):
            res = []
            self.pr._patch_measure()
            for chan in (None, Chan(self.phase)):
                self.pr.chan = chan
                run, m, cap = self.stroke()
                z, nz, idx = getattr(run, method)(m, cap, 50.0, [1, 2],
                                                  axes=True, **kw)
                run.log_run(m, 50.0, 1, cap, idx, {}, 0.0, tag=3)
                f, d = run.disp_spectrum(cap, idx)
                res.append((z, nz, idx, f, d, run, cap))
            (z0, n0, i0, f0, d0, r0, c0), (z, n, i, f, d, r, c) = res
            for h in (1, 2):
                np.testing.assert_allclose(z[h], z0[h], atol=1e-5)
                self.assertEqual(np.shape(z[h]), np.shape(z0[h]))
            np.testing.assert_allclose(n, n0)
            np.testing.assert_array_equal(i, i0)
            np.testing.assert_allclose(f, f0)
            np.testing.assert_allclose(d, d0, atol=1e-5)
            self.assertEqual(r.axes, r0.axes)
            self.assertEqual(c.cs_scale, c0.cs_scale)
            a, b = r.run_log[0], r0.run_log[0]
            self.assertAlmostEqual(a.pop("z3")["1"], b.pop("z3")["1"], 3)
            self.assertEqual(a, b)
        self.assertEqual(self.pr.strokes, [3, 3])

    def test_a_dead_pi_falls_back(self):
        self.pr._patch_measure()
        self.pr.chan = chan = Chan(self.phase)
        chan.fail = OSError("timeout")
        run, m, cap = self.stroke()
        self.assertEqual(run.lockin(m, cap, 50.0, [1])[1], 0.5)
        self.assertIsNone(self.pr.chan)
        self.assertIn("timeout", run.said[0])

    def test_the_plugins_own_refusal_stays(self):
        self.pr._patch_measure()
        self.pr.chan = chan = Chan(self.phase)
        run, m, cap = self.stroke()
        with self.assertRaisesRegex(RuntimeError, "too short"):
            run.lockin(m, cap, 1000.0, [1])
        self.assertIs(self.pr.chan, chan)      # the next stroke: the Pi

    def test_calibration_marks_maintenance(self):
        self.pr.chan = None
        self.mod.shaper_remote.Channel = lambda r, a: (_ for _ in ()).throw(
            OSError("down"))
        for cls, p, want in (("Verification", {}, 0),
                             ("Calibration", {"STEPPER": "stepper_x"}, 0),
                             ("Calibration", {}, 1)):
            g = types.SimpleNamespace(
                respond_info=lambda m: None,
                get=lambda k, d=None, p=p: p.get(k, d))
            self.pc._measure(g, "calibrate", cls)
            self.assertEqual(len(self.scripts), want)
        self.assertEqual(self.scripts, ["MAINTENANCE_DONE ITEM=phase"])


if __name__ == "__main__":
    unittest.main()
