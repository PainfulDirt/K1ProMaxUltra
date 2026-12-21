"""Tests of k1-timelapse (pi/k1pi/timelapse.py, pi/k1pi/camera.py, FG10).

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_timelapse.py' -v
"""
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi_util import FakeOpener
from k1pi import camera, timelapse  # noqa: E402
from k1pi.moonraker import MoonrakerError  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16 + b"\xff\xd9"
T0 = 1798200000.0  # 2026-12-25 22:40 UTC; any fixed wall-clock time

_LOG = logging.getLogger("k1pi.timelapse")


def setUpModule():
    # quiet test output; assertLogs still sees the records
    _LOG.setLevel(logging.CRITICAL)


def tearDownModule():
    _LOG.setLevel(logging.NOTSET)


def cfg(**env):
    return timelapse.TimelapseConfig.from_env({k: str(v) for k, v in env.items()})


class PlannerCase(unittest.TestCase):
    """Drives a Planner and executes its capture/finish commands the way the
    service does (a frame file per capture, DONE per finish)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "timelapse"
        self.make()

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, **env):
        self.cfg = cfg(**env)
        self.p = timelapse.Planner(self.cfg, self.root)
        return self.p

    def step(self, t, state="printing", filename="cube.gcode", layer=0,
             idle="Printing", free_mb=10000, execute=True):
        cmds = self.p.step(T0 + t, state, filename, layer, idle, free_mb)
        if execute:
            for c in cmds:
                if c[0] == "capture":
                    (c[1] / ("%06d.jpg" % c[2])).write_bytes(JPEG)
                elif c[0] == "finish":
                    (c[1] / "DONE").touch()
        return cmds

    def captures(self, cmds):
        return [c[2] for c in cmds if c[0] == "capture"]

    def jobs(self):
        frames = self.root / "frames"
        return sorted(p.name for p in frames.iterdir()) if frames.exists() else []

    def print_layers(self, layers, t=0, filename="cube.gcode"):
        out = []
        for i, layer in enumerate(layers):
            out += self.step(t + i, filename=filename, layer=layer)
        return out


class TestNames(unittest.TestCase):
    def test_job_name(self):
        with mock.patch.dict(os.environ, {"TZ": "UTC"}):
            time.tzset()
            ts = 1797854400.0  # 2026-12-21 12:00:00 UTC
            names = [timelapse.job_name("My Part v2.gcode", ts),
                     timelapse.job_name("sub/dir/a+b.gcode", ts),
                     timelapse.job_name("x" * 80 + ".gcode", ts)]
        time.tzset()
        self.assertEqual(names, ["My_Part_v2-20261221-1200",
                                 "a_b-20261221-1200",
                                 "x" * 60 + "-20261221-1200"])

    def test_render_cmd_exact(self):
        job, mp4 = Path("/s/frames/j"), Path("/s/j.mp4")
        self.assertEqual(
            timelapse.render_cmd(job, mp4, 25),
            ["nice", "-n", "19", "ionice", "-c3", "ffmpeg", "-hide_banner",
             "-loglevel", "error", "-y", "-framerate", "25", "-i",
             "/s/frames/j/%06d.jpg", "-vf", "tpad=stop_mode=clone:stop_duration=2",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-pix_fmt", "yuv420p", "-threads", "2", "-movflags", "+faststart",
             "/s/j.mp4"])


class TestConfig(unittest.TestCase):
    def test_defaults(self):
        c = cfg()
        self.assertEqual((c.poll_s, c.fps, c.keep, c.min_free_mb, c.max_frames,
                          c.http_bind, c.http_port),
                         (2.0, 25, 20, 1024, 5000, "0.0.0.0", 8092))

    def test_env(self):
        c = cfg(K1PI_TL_POLL_S=1.5, K1PI_TL_FPS=30, K1PI_TL_KEEP=5,
                K1PI_TL_MIN_FREE_MB=100, K1PI_TL_MAX_FRAMES=99,
                K1PI_TL_HTTP_BIND="127.0.0.1", K1PI_TL_HTTP_PORT=0)
        self.assertEqual((c.poll_s, c.fps, c.keep, c.min_free_mb, c.max_frames,
                          c.http_bind, c.http_port),
                         (1.5, 30, 5, 100, 99, "127.0.0.1", 0))

    def test_bad_values(self):
        for env in ({"K1PI_TL_FPS": 0}, {"K1PI_TL_KEEP": 0},
                    {"K1PI_TL_POLL_S": 0}, {"K1PI_TL_HTTP_PORT": 70000},
                    {"K1PI_TL_MAX_FRAMES": "x"}):
            with self.assertRaises(ValueError, msg=env):
                cfg(**env)


class TestPlanner(PlannerCase):
    def test_capture_once_per_layer(self):
        cmds = self.print_layers([0, 1, 1, 2, 2, 3])
        self.assertEqual(self.captures(cmds), [1, 2, 3])
        self.assertEqual(len(self.jobs()), 1)
        job = self.root / "frames" / self.jobs()[0]
        meta = json.loads((job / "job.json").read_text())
        self.assertEqual(meta, {"filename": "cube.gcode", "started": T0})

    def test_final_frame_on_complete(self):
        for end in ("complete", "cancelled", "error"):
            with self.subTest(end=end):
                self.make()
                self.print_layers([1, 2], t=0, filename=end + ".gcode")
                cmds = self.step(10, state=end, filename=end + ".gcode",
                                 layer=2, idle="Ready")
                self.assertEqual([c[0] for c in cmds], ["capture", "finish"])
                self.assertEqual(cmds[0][2], 3)
                self.assertEqual(cmds[0][1], cmds[1][1])
                self.assertEqual(self.step(11, state=end, idle="Ready"), [])

    def test_pause_is_not_an_end(self):
        self.print_layers([1, 2])
        self.assertEqual(self.step(5, state="paused", layer=2), [])
        self.assertEqual(self.captures(self.step(6, layer=3)), [3])
        self.assertEqual(len(self.jobs()), 1)

    def test_restart_resumes_job(self):
        self.print_layers([1, 2, 3])
        self.assertEqual(len(self.jobs()), 1)
        # the service restarts mid-print: a new planner over the same root
        self.make()
        cmds = self.step(100, layer=4)
        self.assertEqual(self.captures(cmds), [4])
        self.assertNotIn("finish", [c[0] for c in cmds])
        self.assertEqual(len(self.jobs()), 1)
        self.assertEqual(self.captures(self.step(101, layer=5)), [5])

    def test_restart_while_idle_finishes_old_job(self):
        self.print_layers([1, 2, 3])
        self.make()
        cmds = self.step(100, state="complete", layer=3, idle="Ready")
        self.assertEqual([c[0] for c in cmds], ["finish"])

    def test_other_file_starts_new_job(self):
        self.print_layers([1, 2])
        self.make()
        cmds = self.step(100, filename="other.gcode", layer=1)
        kinds = [c[0] for c in cmds]
        self.assertEqual(kinds, ["finish", "capture"])
        self.assertEqual(cmds[1][2], 1)
        self.assertEqual(len(self.jobs()), 2)

    def test_failed_start_is_retried(self):
        self.root.mkdir()
        (self.root / "frames").write_text("not a directory")
        with self.assertLogs("k1pi.timelapse", "WARNING") as cm:
            self.assertEqual(self.step(0, layer=1), [])
            self.assertEqual(self.step(1, layer=2), [])
        self.assertEqual(len(cm.output), 1)
        (self.root / "frames").unlink()
        self.assertEqual(self.captures(self.step(2, layer=3)), [1])

    def test_no_render_while_printing_or_soon_after(self):
        self.print_layers(range(1, 13))
        self.step(100, state="complete", layer=12, idle="Printing")
        # idle_timeout still says Printing: the clock has not started
        self.assertEqual(self.step(200, state="complete", idle="Printing"), [])
        self.assertEqual(self.step(201, state="complete", idle="Ready"), [])
        self.assertEqual(self.step(260, state="complete", idle="Ready"), [])
        cmds = self.step(261, state="complete", idle="Ready")
        self.assertEqual([c[0] for c in cmds], ["render"])
        job, mp4 = cmds[0][1], cmds[0][2]
        self.assertEqual(mp4, self.root / (job.name + ".mp4"))
        # one render at a time
        self.assertEqual(self.step(262, state="complete", idle="Ready"), [])

    def test_no_render_during_print(self):
        self.print_layers(range(1, 13), filename="a.gcode")
        self.step(100, state="complete", filename="a.gcode", layer=12, idle="Ready")
        self.step(110, filename="b.gcode", layer=1)
        for t in range(120, 400, 30):
            self.assertNotIn("render", [c[0] for c in self.step(
                t, filename="b.gcode", layer=1)])

    def test_too_few_frames_deleted(self):
        self.print_layers(range(1, 9))   # 8 frames + 1 final = 9
        self.step(100, state="complete", layer=8, idle="Ready")
        self.assertEqual(len(self.jobs()), 1)
        self.assertEqual(self.step(200, state="complete", idle="Ready"), [])
        self.assertEqual(self.jobs(), [])

    def test_stop_on_low_disk(self):
        self.make(K1PI_TL_MIN_FREE_MB=500)
        self.step(0, layer=1)
        with self.assertLogs("k1pi.timelapse", "INFO") as cm:
            self.assertEqual(self.step(1, layer=2, free_mb=499), [])
            self.assertEqual(self.step(2, layer=3, free_mb=10000), [])
        self.assertEqual(len([m for m in cm.output if "stopped" in m]), 1)
        cmds = self.step(3, state="complete", layer=3, idle="Ready")
        self.assertEqual([c[0] for c in cmds], ["finish"])

    def test_stop_on_max_frames(self):
        self.make(K1PI_TL_MAX_FRAMES=12)
        cmds = self.print_layers(range(1, 20))
        self.assertEqual(self.captures(cmds), list(range(1, 13)))
        cmds = self.step(30, state="complete", layer=19, idle="Ready")
        self.assertEqual([c[0] for c in cmds], ["finish"])

    def test_stop_after_10_fetch_failures(self):
        self.step(0, layer=1)
        for layer in range(2, 12):
            cmds = self.step(layer, layer=layer, execute=False)
            self.assertEqual(self.captures(cmds), [2], layer)
            self.p.capture_failed()
        self.assertEqual(self.step(20, layer=12), [])

    def test_failures_must_be_consecutive(self):
        self.step(0, layer=1)
        layer = 2
        for _ in range(3):
            for _ in range(9):
                self.step(layer, layer=layer, execute=False)
                self.p.capture_failed()
                layer += 1
            self.assertEqual(len(self.captures(self.step(layer, layer=layer))), 1)
            layer += 1
        self.assertEqual(len(self.captures(self.step(layer, layer=layer))), 1)

    def test_render_aborted_when_a_print_starts(self):
        # I3: ffmpeg must not run on into the next print (LiDAR pre-flight,
        # detector): the render stops and is redone later, not counted as
        # a failure
        self.print_layers(range(1, 13))
        self.step(100, state="complete", layer=12, idle="Ready")
        cmds = self.step(200, state="complete", idle="Ready")
        job = cmds[0][1]
        cmds = self.step(300, filename="next.gcode", layer=0)
        self.assertIn(("abort_render", job), cmds)
        self.assertNotIn("abort_render",
                         [c[0] for c in self.step(302, filename="next.gcode")])
        self.p.render_finished(job, None, T0 + 303)
        self.assertFalse((job / "RENDER_FAILED").exists())
        self.step(400, state="complete", filename="next.gcode", layer=1,
                  idle="Ready")
        cmds = self.step(500, state="complete", filename="next.gcode",
                         idle="Ready")
        self.assertEqual(cmds, [("render", job, self.root / (job.name + ".mp4"))])

    def test_no_abort_without_a_render(self):
        self.print_layers(range(1, 13))
        self.assertNotIn("abort_render",
                         [c[0] for c in self.print_layers(range(13, 20), t=20)])

    def test_failed_render_retried_once_after_an_hour(self):
        self.print_layers(range(1, 13))
        self.step(100, state="complete", layer=12, idle="Ready")
        cmds = self.step(200, state="complete", idle="Ready")
        job = cmds[0][1]
        self.p.render_finished(job, False, T0 + 200)
        self.assertEqual(self.step(300, state="complete", idle="Ready"), [])
        self.assertEqual(self.step(3799, state="complete", idle="Ready"), [])
        cmds = self.step(3800, state="complete", idle="Ready")
        self.assertEqual([c[0] for c in cmds], ["render"])
        self.p.render_finished(job, False, T0 + 3800)
        # a new planner (restart) does not retry it a third time
        self.make()
        for t in (8000, 20000, 90000):
            self.assertEqual(self.step(t, state="standby", idle="Idle"), [])
        self.assertTrue(job.exists())


class TestRenderResult(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.job = self.root / "frames" / "j"
        self.job.mkdir(parents=True)
        (self.job / "000001.jpg").write_bytes(JPEG)
        self.mp4 = self.root / "j.mp4"

    def tearDown(self):
        self._tmp.cleanup()

    def test_success_deletes_frames_and_prunes(self):
        self.mp4.write_bytes(b"mp4")
        with mock.patch.object(timelapse, "prune") as prune:
            self.assertTrue(timelapse.after_render(self.job, self.mp4, 0, 7))
        self.assertFalse(self.job.exists())
        prune.assert_called_once_with(self.root, 7)

    def test_failure_keeps_frames(self):
        for rc, data in ((1, b"x"), (0, b""), (None, None)):
            if data is None:
                if self.mp4.exists():
                    self.mp4.unlink()
            else:
                self.mp4.write_bytes(data)
            self.assertFalse(timelapse.after_render(self.job, self.mp4, rc, 7))
            self.assertTrue((self.job / "000001.jpg").exists())
            self.assertFalse(self.mp4.exists())


class TestPrune(unittest.TestCase):
    def test_prune_keeps_newest(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for i in range(5):
                p = out / ("v%d.mp4" % i)
                p.write_bytes(b"x")
                os.utime(p, (1000 + i, 1000 + i))
            (out / "frames").mkdir()
            (out / "note.txt").write_text("x")
            deleted = timelapse.prune(out, 2)
            self.assertEqual(sorted(p.name for p in deleted),
                             ["v0.mp4", "v1.mp4", "v2.mp4"])
            self.assertEqual(sorted(p.name for p in out.iterdir()),
                             ["frames", "note.txt", "v3.mp4", "v4.mp4"])


class TestCamera(unittest.TestCase):
    def test_fetch_jpeg(self):
        opener = FakeOpener(JPEG)
        self.assertEqual(camera.fetch_jpeg("http://cam/snapshot", opener), JPEG)
        self.assertEqual(opener.calls[0][:2], ("http://cam/snapshot", "GET"))
        self.assertEqual(opener.timeouts, [5.0])

    def test_fetch_jpeg_rejects_html(self):
        opener = FakeOpener(b"<html>camera offline</html>")
        with self.assertRaises(ValueError) as cm:
            camera.fetch_jpeg("http://cam/snapshot", opener)
        self.assertEqual(str(cm.exception), "not a JPEG")

    def test_fetch_jpeg_error_is_oserror(self):
        with self.assertRaises(OSError):
            camera.fetch_jpeg("http://cam/snapshot", FakeOpener(default=None))


class FakeClient:
    def __init__(self):
        self.status = {}
        self.error = None

    def set(self, state, filename="cube.gcode", layer=0, idle="Printing"):
        self.status = {"print_stats": {"state": state, "filename": filename,
                                       "info": {"current_layer": layer}},
                       "idle_timeout": {"state": idle}}

    def query(self, objects):
        if self.error:
            raise self.error
        return self.status


class FakeProc:
    """subprocess.Popen stand-in for ffmpeg: writes the mp4 and exits 0, or
    (block=True) writes part of it and waits until killed."""

    def __init__(self, cmd, kw, block=False):
        self.cmd = cmd
        self.kw = kw
        self.block = block
        self.returncode = None
        self.timeout = None
        self.started = threading.Event()
        self.killed = threading.Event()

    def communicate(self, timeout=None):
        self.timeout = timeout
        if self.block:
            Path(self.cmd[-1]).write_bytes(b"vid")
            self.started.set()
            self.killed.wait(5)
            self.returncode = -9
            return b"", b""
        Path(self.cmd[-1]).write_bytes(b"video")
        self.returncode = 0
        return b"", b""

    def kill(self):
        self.killed.set()

    terminate = kill


class TestService(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "timelapse"
        self.client = FakeClient()
        self.frames = []
        self.runs = []

        def fetch():
            if isinstance(self.frames[0], Exception):
                raise self.frames.pop(0)
            return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

        self.block = False
        self.procs = []

        def popen(cmd, **kw):
            proc = FakeProc(cmd, kw, self.block)
            self.procs.append(proc)
            self.runs.append((cmd, kw))
            return proc

        self.svc = timelapse.Service(cfg(), self.root, self.client, fetch,
                                     disk_free_mb=lambda: 10000, popen=popen,
                                     threaded=False)
        self.fetch = fetch

    def tearDown(self):
        self._tmp.cleanup()

    def test_full_print_is_rendered(self):
        self.frames = [JPEG]
        for layer in range(1, 13):
            self.client.set("printing", layer=layer)
            self.svc.tick(T0 + layer)
        self.client.set("complete", layer=12, idle="Ready")
        self.svc.tick(T0 + 20)
        job = self.root / "frames" / os.listdir(self.root / "frames")[0]
        self.assertEqual(len(list(job.glob("*.jpg"))), 13)
        self.assertTrue((job / "DONE").exists())
        self.svc.tick(T0 + 90)
        self.assertEqual(len(self.runs), 1)
        cmd, kw = self.runs[0]
        self.assertEqual(self.procs[0].timeout, 3600)
        self.assertNotIn("shell", kw)
        self.assertFalse(job.exists())
        self.assertEqual([p.name for p in self.root.glob("*.mp4")],
                         [job.name + ".mp4"])

    def test_render_killed_when_a_print_starts(self):
        self.svc.threaded = True
        self.block = True
        self.frames = [JPEG]
        for layer in range(1, 13):
            self.client.set("printing", layer=layer)
            self.svc.tick(T0 + layer)
        self.client.set("complete", layer=12, idle="Ready")
        self.svc.tick(T0 + 20)
        job = self.root / "frames" / os.listdir(self.root / "frames")[0]
        self.svc.tick(T0 + 90)          # the render starts, ffmpeg blocks
        self.assertEqual(len(self.procs), 1)
        self.assertTrue(self.procs[0].started.wait(5))
        self.client.set("printing", filename="next.gcode", layer=0)
        self.svc.tick(T0 + 100)
        self.assertTrue(self.procs[0].killed.is_set())
        for t in self.svc_threads():
            t.join(5)
        self.svc.tick(T0 + 102)         # collects the result
        self.assertIsNone(self.svc.planner.rendering)
        self.assertTrue(job.exists())   # frames kept
        self.assertFalse((job / "RENDER_FAILED").exists())
        self.assertEqual(list(self.root.glob("*.mp4")), [])

    def svc_threads(self):
        return [t for t in threading.enumerate() if t.name == "render"]

    def test_fetch_failure_reported_and_no_gap(self):
        self.frames = [OSError("x"), JPEG]
        self.client.set("printing", layer=1)
        with self.assertLogs("k1pi.timelapse", "WARNING"):
            self.svc.tick(T0)
        self.client.set("printing", layer=2)
        self.svc.tick(T0 + 1)
        job = self.root / "frames" / os.listdir(self.root / "frames")[0]
        self.assertEqual(sorted(p.name for p in job.glob("*.jpg")), ["000001.jpg"])

    def test_unreachable_printer_changes_nothing(self):
        self.frames = [JPEG]
        self.client.set("printing", layer=1)
        self.svc.tick(T0)
        self.client.error = MoonrakerError("/printer/objects/query: OSError")
        for t in range(1, 5):
            self.svc.tick(T0 + t)
        self.client.error = None
        self.client.set("printing", layer=2)
        self.svc.tick(T0 + 10)
        job = self.root / "frames" / os.listdir(self.root / "frames")[0]
        self.assertFalse((job / "DONE").exists())
        self.assertEqual(len(list(job.glob("*.jpg"))), 2)


if __name__ == "__main__":
    unittest.main()
