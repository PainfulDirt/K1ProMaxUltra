"""LIDAR_MICROSCOPE's picture (helper/lidar_microscope.py) and its requests in
the helper service, with photos of a made-up plate seen through a slightly
turned, distorting camera under a lamp. Needs numpy and PIL. Run from the repo
root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_microscope.py'
"""
import base64
import io
import json
import os
import shutil
import tempfile
import unittest

import tests.lidar_fixture as fx
from lidar_service import Service

try:
    import numpy as np
    from PIL import Image
    import lidar_microscope as M
    import lidar_xycheck as xc
except ImportError:
    np = Image = M = xc = None

PLATE = (80.0, 80.0, 0.02)      # left, bottom, mm per value


def bilinear(a, r, c):
    r = np.clip(r, 0, a.shape[0] - 1.01)
    c = np.clip(c, 0, a.shape[1] - 1.01)
    ri, ci = r.astype(int), c.astype(int)
    r, c = r - ri, c - ci
    return (a[ri, ci] * (1 - r) + a[ri + 1, ci] * r) * (1 - c) \
        + (a[ri, ci + 1] * (1 - r) + a[ri + 1, ci + 1] * r) * c


@unittest.skipIf(np is None, "no numpy or PIL")
class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(3)
        n = 3500                        # 70 x 70 mm
        f = np.fft.rfft2(rng.standard_normal((n, n)).astype(np.float32))
        q = np.fft.fftfreq(n)[:, None] ** 2 + np.fft.rfftfreq(n)[None] ** 2
        t = np.fft.irfft2(f * np.exp(-2 * np.pi ** 2 * 9 * q), (n, n))
        cls.plate = np.clip(110 + 45 * t / t.std(), 0, 220).astype(np.float32)
        # the camera: 1.8 degrees turned, 1.5 % shorter mm per px, a lens
        k = np.zeros((9, 2))
        a, s = np.radians(1.8), 800 * 0.0191
        k[1] = -s * np.cos(a), -s * np.sin(a)
        k[0] = -s * np.sin(a), s * np.cos(a)
        k[8, 0], k[5, 1] = -0.15, 0.20
        cls.k = k
        r, c = np.mgrid[0:M.H, 0:M.W]
        cls.mm = M.to_mm(k, np.stack([r.ravel(), c.ravel()], 1))
        cls.lamp = 0.25 + 0.75 * np.exp(-((r - M.SPOT[0]) ** 2 + (
            c - M.SPOT[1]) ** 2) / (2 * 450.0 ** 2))

    def shot(self, x, y, flat=False):
        """The photo with its centre at plate X/Y."""
        if flat:                        # the sensor's noise only
            v = 120.0 + np.random.default_rng(int(x * 7 + y * 1000)).normal(
                0, 2, M.W * M.H)
        else:
            v = bilinear(self.plate, (y + self.mm[:, 1] - PLATE[1]) / PLATE[2],
                         (x + self.mm[:, 0] - PLATE[0]) / PLATE[2])
        return (v.reshape(M.H, M.W) * self.lamp).astype(np.float32)

    def truth(self, area, px):
        w = int(round((area[2] - area[0]) / px))
        h = int(round((area[3] - area[1]) / px))
        r, c = np.mgrid[0:h, 0:w]
        return bilinear(self.plate,
                        (area[3] - (r + .5) * px - PLATE[1]) / PLATE[2],
                        (area[0] + (c + .5) * px - PLATE[0]) / PLATE[2])


class TestLens(Case):
    def test_measured_from_three_photos(self):
        pts = [(115.0, 115.0), (112.5, 115.0), (115.0, 112.5)]
        r = M.lens([(x, y, xc.prepare(self.shot(x, y))) for x, y in pts])
        self.assertIsNotNone(r)
        self.assertGreater(r["n"], M.MIN_PAIRS)
        self.assertLess(r["rms"], 0.01)
        # mm in the part of the photo that is used: within 0.02 mm
        rc = [(r_, c) for r_ in (470, 740, 1010) for c in (460, 780, 1100)]
        d = M.to_mm(r["k"], rc) - M.to_mm(self.k, rc)
        self.assertLess(np.abs(d).max(), 0.02)

    def test_no_texture_no_lens(self):
        self.assertIsNone(M.lens([
            (x, y, xc.prepare(self.shot(x, y, flat=True)))
            for x, y in ((115, 115), (112.5, 115), (115, 112.5))]))

    def test_printed_lines_never_give_a_wrong_lens(self):
        """Lines 0.42 mm apart look the same one line further."""
        r, c = np.mgrid[0:3500, 0:3500] * 0.02
        for name, u in (("along X", r), ("diagonal", (r + c) / 2 ** 0.5)):
            for share in (0.05, 0.3):
                lines = 110 + 60 * np.cos(2 * np.pi * u / 0.42)
                plate = self.plate
                self.plate = lines * (1 - share) + plate * share
                try:
                    k = M.lens([(x, y, xc.prepare(self.shot(x, y)))
                                for x, y in ((115, 115), (112.5, 115),
                                             (115, 112.5))])
                finally:
                    self.plate = plate
                if k is None:
                    continue
                rc = [(a, b) for a in (470, 1010) for b in (460, 1100)]
                off = np.abs(M.to_mm(k["k"], rc) - M.to_mm(self.k, rc)).max()
                self.assertLess(off, 0.05, (name, share, k["n"], k["rms"]))

    def test_there_and_back(self):
        rc = np.array([(100.0, 50.0), (600.0, 800.0), (1100.0, 1500.0)])
        self.assertLess(np.abs(M.to_px(self.k, M.to_mm(self.k, rc)) - rc
                               ).max(), 0.01)
        self.assertAlmostEqual(M.AIM[0], 0.39, 2)
        self.assertAlmostEqual(M.AIM[1], 2.72, 2)


class TestPlan(Case):
    def test_cells_cover_the_area(self):
        p = M.plan((100, 100, 130, 130))
        self.assertEqual(len(p["cells"]), 3 * 4)
        self.assertLessEqual(p["cell"][0], M.CELL[0])
        self.assertLessEqual(p["cell"][1], M.CELL[1])
        # a serpentine: never more than one cell from photo to photo
        for a, b in zip(p["cells"], p["cells"][1:]):
            self.assertLess(abs(a[0] - b[0]) + abs(a[1] - b[1]), 12.01)
        self.assertEqual(len(p["lens"]), 3)
        self.assertIn(p["lens"][0], p["cells"])

    def test_refused(self):
        for area in ((100, 100, 104, 130), (130, 100, 100, 130),
                     (100, 100, float("nan"), 130)):
            with self.assertRaises(ValueError):
                M.plan(area)
        with self.assertRaisesRegex(ValueError, "smaller area"):
            M.plan((0, 0, 250, 250))

    def test_large_areas_get_larger_pixels(self):
        self.assertEqual(M.scale((0, 0, 60, 60)), 0.02)
        px = M.scale((0, 0, 150, 120))
        self.assertAlmostEqual(150 * 120 / px ** 2, M.MAX_PX, delta=1e3)


class TestPicture(Case):
    def test_the_picture_is_the_plate(self):
        area = (100.0, 100.0, 125.0, 118.0)
        job = M.Job("mic", area, loader=lambda p: self.shot(*p))
        for kind, pts in (("lens", job.plan["lens"]),
                          ("cell", job.plan["cells"])):
            for i, p in enumerate(pts):
                job.add(kind, i, p)
        im, info = job.finish()
        self.assertEqual((info["lens"], info["mm_px"], info["missing"]),
                         ("measured", 0.02, 0))
        pic = np.asarray(im, np.float32)[:900, :1250]
        want = self.truth(area, 0.02)
        self.assertEqual(want.shape, pic.shape)
        # everywhere, also across the seams and at the edges
        for r in range(0, 900, 150):
            for c in range(0, 1250, 125):
                a = pic[r:r + 150, c:c + 125].ravel()
                b = want[r:r + 150, c:c + 125].ravel()
                self.assertGreater(np.corrcoef(a, b)[0, 1], 0.95, (r, c))
                self.assertLess(abs(a.mean() / b.mean() / (
                    pic.mean() / want.mean()) - 1.0), 0.25, (r, c))

    def test_saved_lens_when_there_is_no_texture(self):
        job = M.Job("mic", (100, 100, 110, 108),
                    loader=lambda p: self.shot(*p, flat=True))
        for i, p in enumerate(job.plan["lens"]):
            job.add("lens", i, p)
        self.assertEqual(job.lens()[1], "nominal")
        k, how = job.lens(self.k.tolist())
        self.assertEqual(how, "saved")
        self.assertTrue(np.allclose(k, self.k))
        with self.assertRaisesRegex(ValueError, "no photos"):
            job.finish()

    def test_exposure(self):
        flat = np.ones((M.H, M.W), np.float32)
        self.assertEqual(M.next_exposure(flat * 255, 1000), 333)
        self.assertEqual(M.next_exposure(flat * 105, 1000), 2000)
        self.assertIsNone(M.next_exposure(flat * 200, 1000))
        self.assertEqual(M.next_exposure(flat * 2, 1000), 4000)
        self.assertIsNone(M.next_exposure(flat * 2, 4000))
        self.assertIsNone(M.next_exposure(flat * 255, 200))


class PhotoMw:
    """The driver: takes the photo where the head stands."""

    def __init__(self, case):
        self.case, self.at, self.calls, self.fail = case, None, [], False

    def call(self, msg, timeout=15.0):
        self.calls.append(msg)
        if self.fail:
            return {"result": {"code": 5}}
        b = io.BytesIO()
        Image.fromarray(np.clip(self.case.shot(*self.at), 0, 255).astype(
            np.uint8)).save(b, "JPEG", quality=90)
        return {"result": {"code": 0, "intr": [1, 2],
                           "jpeg": base64.b64encode(b.getvalue()).decode()}}


class TestService(Case):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="lidar_mic_test_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.mw = PhotoMw(self)
        self.svc = Service(mw=self.mw, data_dir=self.dir, profile="pi")

    def ask(self, cmd, **kw):
        return self.svc.handle(dict(kw, cmd=cmd))

    def photo(self, job, kind, i, p, exposure=1000):
        self.mw.at = p
        return self.ask("mic_photo", job=job, kind=kind, i=i,
                        name="%s_%03d" % (kind, i), x=p[0], y=p[1], z=3.0,
                        light=1, laser=0, exposure=exposure)

    def run_it(self, job="mic_20261231-120000", area=(105, 105, 116, 114)):
        r = self.ask("mic_begin", job=job, area=area)
        self.assertTrue(r["ok"], r)
        json.dumps(r)
        self.assertEqual(self.photo(job, "test", 0, r["lens"][0])["next"],
                         None)
        for kind in ("lens", "cells"):
            for i, p in enumerate(r[kind]):
                q = self.photo(job, kind.rstrip("s") if kind == "cells"
                               else kind, i, p)
                self.assertTrue(q["ok"], q)
        return self.ask("mic_finish", job=job)

    def test_a_whole_run(self):
        r = self.run_it()
        self.assertTrue(r["ok"], r)
        json.dumps(r)
        self.assertEqual((r["lens"], r["missing"]), ("measured", 0))
        self.assertNotIn("k", r)
        with Image.open(r["file"]) as im:
            self.assertEqual((im.width, r["width"]), (550, 550))
        self.assertEqual(os.path.getsize(r["file"]), r["bytes"])
        # photos gone, the lens kept for a plate without texture
        self.assertEqual(os.listdir(os.path.join(self.dir, "photos")), [])
        self.assertIn("lens.json", os.listdir(
            os.path.join(self.dir, "microscope")))
        # and the picture in pieces
        got, at = b"", 0
        while at < r["bytes"]:
            p = self.ask("mic_get", name=r["name"], offset=at)
            self.assertTrue(p["ok"], p)
            d = base64.b64decode(p["data"])
            self.assertLessEqual(len(d), 65536)
            got += d
            at += len(d)
        with open(r["file"], "rb") as f:
            self.assertEqual(f.read(), got)

    def test_refused(self):
        self.assertIn("smaller area", self.ask(
            "mic_begin", job="mic_20261231-120000",
            area=(0, 0, 250, 250))["error"])
        r = self.ask("mic_photo", job="mic_20261231-120000", kind="cell",
                     i=0, name="a")
        self.assertIn("no microscope run", r["error"])
        self.assertFalse(self.ask("mic_get", name="../lidar", offset=0)["ok"])
        self.assertFalse(self.ask("mic_get", name="mic-20200101-000000.jpg",
                                  offset=0)["ok"])
        k1 = Service(mw=self.mw, data_dir=self.dir, profile="k1")
        self.assertIn("helper computer", k1.handle(
            {"cmd": "mic_begin", "job": "mic_20261231-120000",
             "area": [0, 0, 20, 20]})["error"])

    def test_a_failed_photo_is_reported(self):
        self.ask("mic_begin", job="mic_20261231-120000",
                 area=(105, 105, 116, 114))
        self.mw.fail = True
        self.assertFalse(self.photo("mic_20261231-120000", "cell", 0,
                                    (110, 110))["ok"])

    def test_old_pictures_go(self):
        d = os.path.join(self.dir, "microscope")
        os.makedirs(d)
        for i in range(14):
            open(os.path.join(d, "mic-202612%02d-120000.jpg" % (i + 1)),
                 "w").close()
        open(os.path.join(d, "mine.jpg"), "w").close()
        r = self.run_it()
        names = sorted(os.listdir(d))
        self.assertEqual(sum(n.startswith("mic-") for n in names), 10)
        self.assertIn(r["name"], names)
        self.assertIn("mine.jpg", names)


if __name__ == "__main__":
    unittest.main()
