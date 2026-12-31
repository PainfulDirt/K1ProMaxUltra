# Vibration per move for custom/chopper_tune.py: the K1 streams the
# accelerometer while it moves back and forth, the numbers come from here.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import array
import base64
import json
import os
import re
import time

KEEP = 60.0             # s of samples kept, the newest ones
MIN_SAMPLES = 100       # in the even part of a move
# a sample this many times the move's median is a click (chopper-autotune
# measured 22-69 for audible ones, below 13 for noise)
CLICK = 15.0


class ChopperJob:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "chopper")
        self.stamp = time.strftime("%Y%m%d-%H%M%S")
        self.t = array.array("d")
        self.a = array.array("f")

    def data(self, req):
        t = array.array("d", base64.b64decode(req["t"]))
        a = array.array("f", base64.b64decode(req["a"]))
        if len(a) != 3 * len(t):
            raise ValueError("samples and times don't match")
        self.t.extend(t)
        self.a.extend(a)
        # cut in big steps, not with every batch
        if self.t and self.t[-1] - self.t[0] > 2.0 * KEEP:
            old = self.t[-1] - KEEP
            n = next(i for i, v in enumerate(self.t) if v >= old)
            del self.t[:n], self.a[:3 * n]
        return {"ok": True}

    def score(self, req):
        """moves: [[start, end, even part from, to], ...] in print time. For
        each the median vibration of its even part (mm/s^2, gravity off) and
        the clicks of all of it. wait: its samples are not here yet."""
        import numpy as np
        moves = [[float(v) for v in m] for m in req["moves"]]
        if not self.t or self.t[-1] < max(m[1] for m in moves):
            return {"ok": True, "wait": True}
        t = np.array(self.t)
        a = np.array(self.a, dtype=float).reshape(-1, 3)
        out = []
        for t0, t1, c0, c1 in moves:
            i, j, k, n = np.searchsorted(t, (t0, c0, c1, t1))
            even = t[j:k]
            if len(even) < MIN_SAMPLES or float(
                    np.diff(even).max()) > 0.1 * (c1 - c0):
                raise ValueError("%d samples of a %.1f s move arrived"
                                 % (len(even), c1 - c0))
            v = np.linalg.norm(a[j:k] - a[j:k].mean(axis=0), axis=1)
            med = float(np.median(v))
            w = np.linalg.norm(a[i:n] - a[j:k].mean(axis=0), axis=1)
            over = w > CLICK * max(med, 1e-6)
            out.append([round(med, 1), int((over[1:] & ~over[:-1]).sum())])
        return {"ok": True, "scores": out}

    def save(self, req):
        motor = str(req["motor"])
        if not re.match(r"^[AB]$", motor):
            raise ValueError("motor %r" % (motor,))
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, "chopper-%s-%s.json" % (self.stamp,
                                                              motor))
        with open(path, "w") as f:
            json.dump(req["result"], f)
        return {"ok": True, "file": os.path.basename(path)}
