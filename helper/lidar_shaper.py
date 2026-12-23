# Input shaper calculation for custom/shaper_remote.py: the K1 streams the
# accelerometer samples of each sweep, the fit runs here with Kalico's own code
# (lidar_shaper_calibrate.py, lidar_shaper_defs.py).
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import array
import base64
import csv
import os
import time

NAMES = ("x", "y", "belt_a", "belt_b")
MAX_SAMPLES = 3200 * 600        # 10 minutes per sweep


class ShaperJob:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.stamp = time.strftime("%Y%m%d_%H%M%S")
        self.t = {}
        self.a = {}
        self.sweeps = {}            # name -> N x 4 array (time, x, y, z)

    def data(self, req):
        name = self._name(req)
        t = array.array("d", base64.b64decode(req["t"]))
        a = array.array("f", base64.b64decode(req["a"]))
        if len(a) != 3 * len(t):
            raise ValueError("samples and times don't match")
        ts = self.t.setdefault(name, array.array("d"))
        if len(ts) + len(t) > MAX_SAMPLES:
            raise ValueError("sweep too long")
        ts.extend(t)
        self.a.setdefault(name, array.array("f")).extend(a)
        return {"ok": True}

    def sweep_end(self, req):
        import numpy as np
        name = self._name(req)
        t = np.array(self.t.pop(name, ()), dtype=float)
        a = np.array(self.a.pop(name, ()), dtype=float).reshape(-1, 3)
        use = (t >= float(req["t0"])) & (t <= float(req["t1"]))
        d = np.column_stack((t[use], a[use]))
        span = float(req["t1"]) - float(req["t0"])
        if len(d) < 3200 or d[-1, 0] - d[0, 0] < 0.95 * span:
            raise ValueError("%s: only %d samples over %.0f s arrived" % (
                name, len(d), span))
        gap = float(np.diff(d[:, 0]).max())
        if gap > 0.1:
            raise ValueError("%s: %.2f s of samples missing" % (name, gap))
        self.sweeps[name] = d
        np.save(os.path.join(self.data_dir, "shaper_%s.npy" % (name,)),
                d.astype("float64"))
        return {"ok": True, "samples": len(d)}

    def _name(self, req):
        if req.get("axis") not in NAMES:
            raise ValueError("unknown sweep %r" % (req.get("axis"),))
        return req["axis"]

    def _response(self, name):
        import lidar_shaper_calibrate as sc
        if name not in self.sweeps:
            raise ValueError("no sweep %s here" % (name,))
        h = sc.ShaperCalibrate(None)
        d = h.process_accelerometer_data(self.sweeps[name])
        return h, d

    def fit(self, req):
        name = self._name(req)
        h, d = self._response(name)
        d.normalize_to_frequencies()
        ms = req.get("max_smoothing")
        best, every = h.find_best_shaper(
            d, max_smoothing=float(ms) if ms else None,
            scv=float(req["scv"]), max_freq=float(req["max_freq"]))
        h.save_calibration_data(
            os.path.join(self.data_dir, "shaper_calibration_%s_%s.csv" % (
                name, self.stamp)), d, every,
            max_freq=float(req["max_freq"]),
            accel_per_hz=float(req["accel_per_hz"]))
        return {"ok": True, "best": best.name, "freq": float(best.freq),
                "shapers": [{"name": s.name, "freq": float(s.freq),
                             "vibrs": float(s.vibrs),
                             "smoothing": float(s.smoothing),
                             "max_accel": float(s.max_accel)}
                            for s in every]}

    def belts(self):
        """How alike the two belts' spectra are, and their peaks."""
        import numpy as np
        out = {"ok": True}
        psd = {}
        for key, name in (("a", "belt_a"), ("b", "belt_b")):
            _h, d = self._response(name)
            f = d.freq_bins
            use = (f >= 10) & (f <= 133)
            f, p = f[use], d.psd_sum[use]
            p = p / p.max()
            top = [i for i in range(1, len(p) - 1)
                   if p[i] > p[i - 1] and p[i] >= p[i + 1] and p[i] > 0.1]
            top = sorted(sorted(top, key=lambda i: -p[i])[:3])
            out[key] = ", ".join("%.0f Hz (%.2f)" % (f[i], p[i]) for i in top)
            psd[key] = (f, p)
        b = np.interp(psd["a"][0], *psd["b"])
        out["similarity"] = round(
            100.0 * float(np.corrcoef(psd["a"][1], b)[0, 1]), 1)
        with open(os.path.join(self.data_dir, "shaper_belts_%s.csv" % (
                self.stamp,)), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(("freq", "belt_a", "belt_b"))
            w.writerows(zip(psd["a"][0].round(2), psd["a"][1].round(5),
                            b.round(5)))
        return out
