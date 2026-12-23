# The number crunching of klipper-phase-correction for custom/phase_remote.py:
# runs the plugin's own Runner.lockin / lockin3 / log_run / disp_spectrum on one
# stroke, and its report.py for the graphs. The plugin's files are a copy of
# the K1's (local/deploy.sh puts it next to this file: phase_correction/).
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import base64
import hashlib
import importlib
import os
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(HERE, "phase_correction")
FILES = ("measure.py", "verify.py", "report.py", "metrics.py")
PLOT_TIMEOUT = 150


def check_id(want):
    """Same plugin files as on the K1, else ValueError."""
    h = hashlib.sha256()
    try:
        for n in FILES:
            with open(os.path.join(FOLDER, n), "rb") as f:
                h.update(f.read())
    except OSError:
        raise ValueError("the plugin's files are not on the Pi")
    if h.hexdigest()[:16] != want:
        raise ValueError("another version of the plugin on the Pi")


def load(name):
    """A module of the plugin without its __init__ (that one needs klippy)."""
    if "phase_plugin" not in sys.modules:
        pkg = types.ModuleType("phase_plugin")
        pkg.__path__ = [FOLDER]
        sys.modules["phase_plugin"] = pkg
    return importlib.import_module("phase_plugin." + name)


def ranges(idx):
    """Sorted sample numbers as [first, last + 1] pieces."""
    import numpy as np
    cut = np.flatnonzero(np.diff(idx) != 1) + 1
    return [[int(p[0]), int(p[-1]) + 1] for p in np.split(idx, cut)]


class Stroke:
    """What the plugin's methods read from their Runner and Motor."""

    def __init__(self, me, req):
        self.gcmd = types.SimpleNamespace(error=ValueError)
        self.pc = types.SimpleNamespace(harmonics=req["all_hs"])
        self.axes = {}
        self.run_log = []
        fs, period = req["fs"], req["period"]
        fmax = me.FMAX_FRACTION * fs if fs else me.FMAX_DEFAULT
        self.m = types.SimpleNamespace(
            name="m", label="m", chip_name="", u=req["u"], period=period,
            fmax=lambda: fmax,
            measurable=lambda h, v: h * v / period <= fmax)

    def info(self, msg):
        pass

    def _warn(self, msg):
        return msg

    def current_scale(self, m, v, cap, idx):
        return None


def stroke(req):
    import numpy as np
    me = load("measure")

    def arr(k, kind):
        a = np.frombuffer(base64.b64decode(req[k]), kind).astype(float)
        if len(a) != req["n"] * (3 if k == "xyz" else 1):
            raise ValueError("%s: wrong length" % (k,))
        return a
    xyz = arr("xyz", "<f4").reshape(-1, 3)
    u = req["u"]
    acc = (xyz[:, 0] * u[0] + xyz[:, 1] * u[1]) / np.linalg.norm(u[:2])
    cap = me.CaptureData(arr("t", "<f8"), acc, arr("theta", "<f8"),
                         arr("pos", "<f8"))
    cap.xyz = xyz
    run = Stroke(me, req)
    R, v, hs = me.Runner, req["v"], req["hs"]
    run.lockin = types.MethodType(R.lockin, run)
    if req["per_axis"] is None:
        out, nz, idx = run.lockin(run.m, cap, v, hs, axes=req["axes"])
        z = [[[float(out[h].real), float(out[h].imag)]] for h in hs]
    else:
        out, nz, idx = R.lockin3(run, run.m, cap, v, hs, axes=req["axes"],
                                 per_axis=req["per_axis"])
        z = [[[float(c.real), float(c.imag)] for c in out[h]] for h in hs]
    R.log_run(run, run.m, v, 1, cap, idx, {}, 0.0)
    gap, med = me.sample_gap(cap.t, cap.t[idx[0]], cap.t[idx[-1]])
    rep = {"ok": True, "z": z, "idx": ranges(idx),
           "noise": np.asarray(nz, dtype=float).tolist(),
           "z3": run.run_log[-1]["z3"],
           "gap": float(gap) if med > 0 and gap > max(10.0 * med, 0.005)
           else None}
    if req["axes"]:
        rep["axes_pt"] = {k: float(x) for k, x in run.axes["m"][0].items()}
    if req["spectrum"]:
        f, disp = load("verify").Verification.disp_spectrum(cap, idx)
        for k, a in (("f", f), ("disp", disp)):
            rep[k] = base64.b64encode(a.astype("<f8").tobytes()).decode()
    return rep


def plot(req, data_dir):
    """A report's JSON -> its PNG (the plugin's report.py, own process)."""
    check_id(req["id"])
    if req["theme"] not in ("light", "dark"):
        raise ValueError("unknown theme")
    with tempfile.TemporaryDirectory() as tmp:
        # the name is in the graph's title; no path from the request
        name = os.path.basename(str(req["report"]))
        if not name.endswith(".json") or name.startswith("."):
            raise ValueError("not a report name")
        src = os.path.join(tmp, name)
        with open(src, "wb") as f:
            f.write(base64.b64decode(req["data"]))
        out = src[:-5] + ".png"
        r = subprocess.run(
            [sys.executable, os.path.join(FOLDER, "report.py"), "--theme",
             req["theme"], src, out], stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=PLOT_TIMEOUT,
            env=dict(os.environ, MPLCONFIGDIR=os.path.join(
                data_dir, "matplotlib")))
        if r.returncode or not os.path.exists(out):
            err = r.stderr.decode(errors="replace").strip().splitlines()
            raise ValueError(err[-1][:300] if err else "report.py failed")
        with open(out, "rb") as f:
            return {"ok": True, "png": base64.b64encode(f.read()).decode()}
