"""Tests of k1-detector (pi/k1pi/detector.py, FG14). No numpy, PIL or
onnxruntime: the backend is a fake that returns scripted detections.

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_detector.py' -v
"""
import contextlib
import hashlib
import io
import logging
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.pi_util import PI_DIR
from k1pi import detector  # noqa: E402
from k1pi.moonraker import MoonrakerError  # noqa: E402

MIB = 1024 * 1024
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16 + b"\xff\xd9"


def setUpModule():
    logging.getLogger("k1pi.detector").setLevel(logging.CRITICAL)


def tearDownModule():
    logging.getLogger("k1pi.detector").setLevel(logging.NOTSET)


class FakeBackend:
    """detect() gives one box whose confidence is the next scripted score
    (0 gives no box), so frame_score() of the frame equals that score."""

    def __init__(self, scores=()):
        self.scores = list(scores)
        self.calls = 0

    def detect(self, jpeg):
        self.calls += 1
        score = self.scores.pop(0) if self.scores else 0.0
        return [(score, (0.1, 0.1, 0.2, 0.2))] if score else []


class FakeClient:
    def __init__(self, error=None):
        self.posts = []
        self.error = error

    def post(self, path, params=None):
        self.posts.append(path)
        if self.error:
            raise self.error
        return "ok"


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, title, message, level="info"):
        self.sent.append((level, message))
        return True


def cfg(**env):
    return detector.DetectConfig.from_env({k: str(v) for k, v in env.items()})


class TestScoring(unittest.TestCase):
    def test_nms_drops_overlaps(self):
        # two boxes with IoU 0.8: (0,0)-(1,1) and (0,0)-(1,0.8)
        a = (0.6, (0.0, 0.0, 1.0, 1.0))
        b = (0.9, (0.0, 0.0, 1.0, 0.8))
        far = (0.3, (2.0, 2.0, 3.0, 3.0))
        self.assertEqual(detector.nms([a, b]), [b])
        self.assertEqual(detector.nms([a, far, b]), [b, far])
        self.assertEqual(detector.nms([]), [])

    def test_nms_keeps_small_overlaps(self):
        a = (0.9, (0.0, 0.0, 1.0, 1.0))
        b = (0.5, (0.0, 0.0, 1.0, 0.3))  # IoU 0.3: below the threshold
        self.assertEqual(detector.nms([a, b], iou=0.4), [a, b])
        self.assertEqual(detector.nms([a, b], iou=0.2), [a])

    def test_frame_score_threshold(self):
        dets = [(0.5, (0, 0, 1, 1)), (0.25, (0, 0, 1, 1)), (0.2, (0, 0, 1, 1))]
        self.assertAlmostEqual(detector.frame_score(dets), 0.75)
        self.assertAlmostEqual(detector.frame_score(dets, min_conf=0.3), 0.5)
        self.assertEqual(detector.frame_score([]), 0.0)


class TestTracker(unittest.TestCase):
    def test_tracker_warmup_and_alert(self):
        t = detector.Tracker()
        self.assertEqual([t.update(2.0) for _ in range(3)], ["ok"] * 3)
        self.assertEqual(t.update(2.0), "warn")
        self.assertEqual(t.update(2.0), "alert")
        t.reset()
        self.assertEqual([t.update(2.0) for _ in range(3)], ["ok"] * 3)

    def test_single_spike_no_alert(self):
        t = detector.Tracker()
        for _ in range(5):
            self.assertEqual(t.update(0.0), "ok")
        # EWM 0.9: above alert once, then 0.72 (warn) and falling
        self.assertEqual(t.update(4.5), "warn")
        self.assertEqual(t.update(0.0), "warn")
        out = [t.update(0.0) for _ in range(10)]
        self.assertNotIn("alert", out)
        self.assertEqual(out[-1], "ok")

    def test_warn_level(self):
        t = detector.Tracker(warmup=0)
        self.assertEqual(t.update(1.0), "ok")    # 0.2
        self.assertEqual(t.update(1.0), "ok")    # 0.36
        self.assertEqual(t.update(1.0), "warn")  # 0.488


class LoopCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.frame_dir = Path(self._tmp.name) / "detector"
        self.make()

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, scores=(), client_error=None, **env):
        self.backend = FakeBackend(scores)
        self.client = FakeClient(client_error)
        self.notifier = FakeNotifier()
        self.fetched = 0
        self.loads = 0
        self.unloads = 0

        def fetch():
            self.fetched += 1
            return JPEG

        def load():
            self.loads += 1
            return self.backend
        self.loop = detector.Loop(cfg(**env), load, self.client,
                                  self.notifier, fetch, frame_dir=self.frame_dir)
        self.loop.release = self._release

    def _release(self):
        self.unloads += 1

    def run_frames(self, n, t0=0, layer=5, filename="cube.gcode", state="printing"):
        events = []
        for i in range(n):
            events += self.loop.tick(t0 + 20 * i, state, layer, filename)
        return events


class TestLoop(LoopCase):
    def test_not_before_layer_2(self):
        self.make(scores=[5.0] * 20)
        for layer in (0, 1):
            self.assertEqual(self.run_frames(8, layer=layer), [])
        self.assertEqual(self.backend.calls, 0)
        self.assertEqual(self.fetched, 0)
        self.assertEqual(self.loads, 0)  # no model in memory before layer 2
        self.run_frames(1, t0=1000, layer=2)
        self.assertEqual(self.backend.calls, 1)
        self.assertEqual(self.loads, 1)

    def test_model_loaded_only_while_a_print_runs(self):
        # I3: the model holds ~300 MB; it must not stay resident between
        # prints, when the timelapse render runs
        self.make()
        for state in ("standby", "complete", "cancelled", "error", ""):
            self.loop.tick(0, state, 5, "cube.gcode")
        self.assertEqual((self.loads, self.unloads), (0, 0))
        self.run_frames(5)
        self.assertEqual(self.loads, 1)  # once per print, not per frame
        self.assertIsNotNone(self.loop.backend)
        # a pause keeps it: the print goes on
        self.loop.tick(200, "paused", 5, "cube.gcode")
        self.assertEqual((self.loads, self.unloads), (1, 0))
        self.run_frames(2, t0=300)
        self.loop.tick(400, "complete", 5, "cube.gcode")
        self.assertEqual((self.loads, self.unloads), (1, 1))
        self.assertIsNone(self.loop.backend)
        self.loop.tick(420, "standby", 0, "")
        self.assertEqual(self.unloads, 1)
        # the next print loads it again
        self.run_frames(2, t0=1000, filename="b.gcode")
        self.assertEqual((self.loads, self.unloads), (2, 1))

    def test_load_failure_not_retried_in_the_same_print(self):
        self.make()

        def bad_load():
            self.loads += 1
            raise RuntimeError("onnx")
        self.loop.load = bad_load
        with self.assertLogs("k1pi.detector", "WARNING"):
            self.assertEqual(self.run_frames(5), [])
        self.assertEqual(self.loads, 1)
        self.loop.tick(200, "complete", 5, "cube.gcode")
        self.loop.load = lambda: self.backend
        self.run_frames(1, t0=1000)
        self.assertEqual(self.backend.calls, 1)

    def test_not_while_paused(self):
        self.make(scores=[5.0] * 20)
        for state in ("paused", "standby", "complete", ""):
            self.assertEqual(self.run_frames(8, state=state), [])
        self.assertEqual(self.backend.calls, 0)

    def test_interval_respected(self):
        self.make(K1PI_DETECT_INTERVAL_S=20)
        for t in (0, 5, 10, 19.9, 20, 25, 39, 40):
            self.loop.tick(t, "printing", 5, "cube.gcode")
        self.assertEqual(self.backend.calls, 3)  # 0, 20, 40

    def test_alert_notifies_once_no_pause_by_default(self):
        self.make(scores=[2.0] * 30)
        events = self.run_frames(30)
        self.assertEqual(events, ["warn", "alert"])
        self.assertEqual(self.client.posts, [])
        levels = [s[0] for s in self.notifier.sent]
        self.assertEqual(levels, ["warn", "error"])
        self.assertEqual(self.notifier.sent[1][1],
                         "Possible spaghetti on cube.gcode (layer 5); "
                         "frame saved on the Pi")
        saved = sorted(p.name for p in self.frame_dir.glob("*.jpg"))
        self.assertEqual(saved, ["cube-5.jpg"])
        self.assertEqual((self.frame_dir / "cube-5.jpg").read_bytes(), JPEG)

    def test_alert_pauses_when_enabled_once(self):
        self.make(scores=[2.0] * 30, K1PI_DETECT_PAUSE=1)
        events = self.run_frames(30)
        self.assertEqual(events, ["warn", "alert", "pause"])
        self.assertEqual(self.client.posts, ["/printer/print/pause"])

    def test_pause_failure_is_reported(self):
        self.make(scores=[2.0] * 30, K1PI_DETECT_PAUSE=1,
                  client_error=MoonrakerError("/printer/print/pause: HTTP 500"))
        events = self.run_frames(30)
        self.assertEqual(events, ["warn", "alert", "pause"])
        self.assertEqual(self.client.posts, ["/printer/print/pause"])
        self.assertEqual([s[0] for s in self.notifier.sent],
                         ["warn", "error", "error"])

    def test_reset_on_new_file(self):
        self.make(scores=[2.0] * 60)
        self.assertEqual(self.run_frames(10, filename="a.gcode"),
                         ["warn", "alert"])
        # a new file: warm-up again, and one warn/alert of its own
        events = self.run_frames(3, t0=1000, filename="b.gcode")
        self.assertEqual(events, [])
        self.assertEqual(self.run_frames(10, t0=2000, filename="b.gcode"),
                         ["warn", "alert"])

    def test_reset_on_new_print_of_same_file(self):
        self.make(scores=[2.0] * 60)
        self.assertEqual(self.run_frames(10), ["warn", "alert"])
        self.loop.tick(500, "complete", 5, "cube.gcode")
        self.assertEqual(self.run_frames(10, t0=1000), ["warn", "alert"])

    def test_fetch_or_backend_error_skips_frame(self):
        self.make()

        def bad_fetch():
            raise OSError("x")
        self.loop.fetch = bad_fetch
        self.assertEqual(self.run_frames(3), [])
        self.loop.fetch = lambda: JPEG
        self.backend.detect = mock.Mock(side_effect=RuntimeError("onnx"))
        self.assertEqual(self.run_frames(3, t0=100), [])

    def test_saved_frames_pruned_to_50(self):
        self.make()
        self.frame_dir.mkdir()
        (self.frame_dir / "model.onnx").write_bytes(b"m")
        for i in range(55):
            p = self.frame_dir / ("old-%d.jpg" % i)
            p.write_bytes(JPEG)
            os.utime(p, (1000 + i, 1000 + i))
        self.loop.save_frame(JPEG, "new.gcode", 7)
        jpgs = sorted(p.name for p in self.frame_dir.glob("*.jpg"))
        self.assertEqual(len(jpgs), 50)
        self.assertIn("new-7.jpg", jpgs)
        self.assertNotIn("old-5.jpg", jpgs)
        self.assertIn("old-6.jpg", jpgs)
        self.assertTrue((self.frame_dir / "model.onnx").exists())


class TestConfig(unittest.TestCase):
    def test_defaults(self):
        c = cfg()
        self.assertEqual((c.interval_s, c.model, c.model_sha256, c.pause,
                          c.warn, c.alert),
                         (20.0, "/var/lib/k1-pi/detector/model.onnx", "",
                          False, 0.4, 0.8))

    def test_env(self):
        c = cfg(K1PI_DETECT_INTERVAL_S=10, K1PI_DETECT_MODEL="/m.onnx",
                K1PI_DETECT_MODEL_SHA256="AB" * 32, K1PI_DETECT_PAUSE=1,
                K1PI_DETECT_WARN=0.5, K1PI_DETECT_ALERT=1.0)
        self.assertEqual((c.interval_s, c.model, c.model_sha256, c.pause,
                          c.warn, c.alert),
                         (10.0, "/m.onnx", "ab" * 32, True, 0.5, 1.0))

    def test_bad_values(self):
        for env in ({"K1PI_DETECT_INTERVAL_S": 0},
                    {"K1PI_DETECT_WARN": 0.9, "K1PI_DETECT_ALERT": 0.8},
                    {"K1PI_DETECT_PAUSE": "maybe"}):
            with self.assertRaises(ValueError, msg=env):
                cfg(**env)


class TestMain(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.model = os.path.join(self._tmp.name, "model.onnx")
        with open(self.model, "wb") as f:
            f.write(b"fake model")
        self.sha = hashlib.sha256(b"fake model").hexdigest()

    def tearDown(self):
        self._tmp.cleanup()

    def run_main(self, argv, **env):
        environ = {"K1PI_DETECT_MODEL": self.model,
                   "K1PI_STATE_DIR": self._tmp.name}
        environ.update(env)
        out, err = io.StringIO(), io.StringIO()
        factory = mock.Mock(return_value=FakeBackend([0.5, 0.0]))
        with mock.patch.object(detector, "BACKEND_FACTORY", factory), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = detector.main(argv, environ)
        return rc, out.getvalue(), err.getvalue(), factory

    def test_sha_mismatch_refuses_start(self):
        rc, out, err, factory = self.run_main(
            ["--duration", "0"], K1PI_DETECT_MODEL_SHA256="0" * 64)
        self.assertEqual(rc, 1)
        self.assertIn("K1PI_DETECT_MODEL_SHA256", err)
        factory.assert_not_called()

    def test_missing_sha_refuses_start(self):
        rc, out, err, factory = self.run_main(["--duration", "0"])
        self.assertEqual(rc, 1)
        factory.assert_not_called()

    def test_missing_model_refuses_start(self):
        os.remove(self.model)
        rc, out, err, factory = self.run_main(
            ["--duration", "0"], K1PI_DETECT_MODEL_SHA256=self.sha)
        self.assertEqual(rc, 1)
        factory.assert_not_called()

    def test_matching_sha_starts(self):
        sleeps = []
        with mock.patch.object(detector, "_sleep", sleeps.append), \
                mock.patch.object(detector, "Moonraker") as mr:
            mr.return_value.query.return_value = {
                "print_stats": {"state": "standby", "filename": "",
                                "info": {"current_layer": 0}}}
            rc, out, err, factory = self.run_main(
                ["--duration", "0"], K1PI_DETECT_MODEL_SHA256=self.sha.upper())
        self.assertEqual(rc, 0, err)
        # no print runs: the model is not loaded
        factory.assert_not_called()

    def test_model_loaded_when_a_print_reaches_layer_2(self):
        sleeps = []
        replies = [{"print_stats": {"state": "printing", "filename": "a.gcode",
                                    "info": {"current_layer": 2}}}] * 3 + \
                  [{"print_stats": {"state": "complete", "filename": "a.gcode",
                                    "info": {"current_layer": 9}}}]
        with mock.patch.object(detector, "_sleep", sleeps.append), \
                mock.patch.object(detector, "_monotonic",
                                  mock.Mock(side_effect=[0, 0, 30, 60, 90])), \
                mock.patch.object(detector, "Moonraker") as mr, \
                mock.patch.object(detector.camera, "fetch_jpeg",
                                  return_value=JPEG):
            mr.return_value.query.side_effect = replies
            rc, out, err, factory = self.run_main(
                ["--duration", "90"], K1PI_DETECT_MODEL_SHA256=self.sha)
        self.assertEqual(rc, 0, err)
        factory.assert_called_once_with(self.model)

    def test_model_changed_after_start_is_not_loaded(self):
        loop_load = detector.verified_loader(self.model, self.sha,
                                             mock.Mock(return_value="backend"))
        self.assertEqual(loop_load(), "backend")
        with open(self.model, "wb") as f:
            f.write(b"another model")
        with self.assertRaises(ValueError):
            loop_load()

    def image_main(self, peak_mib, cgroup_max):
        img = os.path.join(self._tmp.name, "a.jpg")
        with open(img, "wb") as f:
            f.write(JPEG)
        with mock.patch.object(detector, "_peak_rss_bytes",
                               return_value=peak_mib * MIB), \
                mock.patch.object(detector, "_cgroup_memory_max",
                                  return_value=cgroup_max):
            return img, self.run_main(["--image", img, img])

    def test_image_mode_prints_scores(self):
        img, (rc, out, err, factory) = self.image_main(300, None)
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[:2], ["0.500 " + img, "0.000 " + img])
        # the gate measures the real peak and gives the MemoryMax to set:
        # peak x 1.25, rounded up to 16 MiB
        self.assertEqual(lines[2], "memory: peak RSS 300 MiB; "
                                   "MemoryMax needs >= 384M (cgroup max: none)")

    def test_image_mode_fails_above_the_cgroup_limit(self):
        img, (rc, out, err, factory) = self.image_main(420, 512 * MIB)
        self.assertEqual(rc, 3)
        self.assertIn("MemoryMax needs >= 528M (cgroup max: 512M)", out)
        self.assertIn("raise MemoryMax", err)
        img, (rc, out, err, factory) = self.image_main(400, 512 * MIB)
        self.assertEqual(rc, 0, err)

    def test_cgroup_memory_max(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "system.slice", "gate.scope"))
            proc = os.path.join(root, "cgroup")
            with open(proc, "w") as f:
                f.write("0::/system.slice/gate.scope\n")
            path = os.path.join(root, "system.slice", "gate.scope", "memory.max")
            with open(path, "w") as f:
                f.write("536870912\n")
            self.assertEqual(detector._cgroup_memory_max(proc, root), 512 * MIB)
            with open(path, "w") as f:
                f.write("max\n")
            self.assertIsNone(detector._cgroup_memory_max(proc, root))
            self.assertIsNone(detector._cgroup_memory_max(proc + "x", root))

    def test_peak_rss_is_bytes(self):
        # ru_maxrss is in KiB on Linux: this process uses more than 1 MiB
        self.assertGreater(detector._peak_rss_bytes(), MIB)


class TestOnnxSession(unittest.TestCase):
    def test_session_options_keep_the_peak_low(self):
        # I4: no CPU memory arena, no memory pattern, basic graph
        # optimisation (full optimisation copies the weights while folding)
        from k1pi import detector_onnx
        fake = types.ModuleType("onnxruntime")

        class Opts:
            pass
        fake.SessionOptions = Opts
        fake.GraphOptimizationLevel = types.SimpleNamespace(
            ORT_ENABLE_BASIC="basic", ORT_ENABLE_ALL="all")
        fake.InferenceSession = mock.Mock(return_value="session")
        with mock.patch.dict(sys.modules, {"onnxruntime": fake}):
            self.assertEqual(detector_onnx._session("m.onnx", 1), "session")
        opts = fake.InferenceSession.call_args[1]["sess_options"]
        self.assertEqual((opts.intra_op_num_threads, opts.inter_op_num_threads),
                         (1, 1))
        self.assertIs(opts.enable_cpu_mem_arena, False)
        self.assertIs(opts.enable_mem_pattern, False)
        self.assertEqual(opts.graph_optimization_level, "basic")


class TestImports(unittest.TestCase):
    def test_detector_module_imports_without_numpy(self):
        code = ("import sys; sys.path.insert(0, %r); import k1pi.detector; "
                "print(sorted(m for m in ('numpy', 'PIL', 'onnxruntime') "
                "if m in sys.modules))" % PI_DIR)
        r = subprocess.run([sys.executable, "-I", "-c", code],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
