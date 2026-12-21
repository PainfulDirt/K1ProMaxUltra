"""k1-timelapse: one camera frame per layer, rendered to mp4 on the Pi (FG10).

    python3 -m k1pi.timelapse                service loop (systemd: k1-timelapse)
    python3 -m k1pi.timelapse --duration S   run the loop for S seconds

Polls the printer's Moonraker every K1PI_TL_POLL_S seconds. Each new layer
(print_stats.info.current_layer, set by the slicer's layer-change G-code)
gives one frame from K1PI_SNAPSHOT_URL; the end of the print gives one more.
Once the printer has been idle for 60 s, the oldest finished job is rendered
with ffmpeg (nice 19, idle I/O) and its frames are deleted. A print that
starts during a render stops it (ffmpeg is killed, its frames are kept and
it is rendered again once the printer is idle), so ffmpeg never shares the
Pi's memory with a print's LiDAR checks or the detector.

Layout under <K1PI_STATE_DIR>/timelapse (served read-only on
K1PI_TL_HTTP_BIND:K1PI_TL_HTTP_PORT, with a directory listing):
    <job>.mp4                  finished videos, the newest K1PI_TL_KEEP kept
    frames/<job>/%06d.jpg      frames of a job
    frames/<job>/job.json      {"filename", "started"}
    frames/<job>/DONE          the print ended; ready to render
    frames/<job>/RENDER_FAILED "<count> <time>" after a failed render

A restart mid-print resumes the newest unfinished job of the same file.
Planner holds the rules and touches only the job directories; Service does
the network, the frame files and ffmpeg.
"""
import argparse
import functools
import http.server
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Mapping, Optional

from . import camera, config
from .moonraker import Moonraker, MoonrakerError

log = logging.getLogger("k1pi.timelapse")

PRINTING = ("printing", "paused")
ENDED = ("complete", "cancelled", "error")
MIN_FRAMES = 10            # jobs with fewer frames are deleted, not rendered
IDLE_BEFORE_RENDER_S = 60
RENDER_RETRY_S = 3600
RENDER_TRIES = 2           # the first render and one retry
RENDER_TIMEOUT_S = 3600
MAX_FETCH_FAILURES = 10
FRAME_RE = re.compile(r"^(\d{6})\.jpg$")

QUERY = {
    "print_stats": ["state", "filename", "info"],
    "idle_timeout": ["state"],
}

# replaced in tests
_time = time.time
_sleep = time.sleep


@dataclass
class TimelapseConfig:
    poll_s: float = 2.0
    fps: int = 25
    keep: int = 20
    min_free_mb: int = 1024
    max_frames: int = 5000
    http_bind: str = "0.0.0.0"
    http_port: int = 8092  # 0 = no HTTP server

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "TimelapseConfig":
        d = cls()
        c = cls(
            poll_s=config.env_float(environ, "K1PI_TL_POLL_S", d.poll_s),
            fps=config.env_int(environ, "K1PI_TL_FPS", d.fps),
            keep=config.env_int(environ, "K1PI_TL_KEEP", d.keep),
            min_free_mb=config.env_int(environ, "K1PI_TL_MIN_FREE_MB",
                                       d.min_free_mb),
            max_frames=config.env_int(environ, "K1PI_TL_MAX_FRAMES", d.max_frames),
            http_bind=config.env_str(environ, "K1PI_TL_HTTP_BIND", d.http_bind),
            http_port=config.env_int(environ, "K1PI_TL_HTTP_PORT", d.http_port),
        )
        if c.poll_s <= 0:
            raise ValueError("K1PI_TL_POLL_S: must be > 0")
        if not 1 <= c.fps <= 120:
            raise ValueError("K1PI_TL_FPS: must be 1..120")
        if c.keep < 1:
            raise ValueError("K1PI_TL_KEEP: must be >= 1")
        if c.min_free_mb < 0:
            raise ValueError("K1PI_TL_MIN_FREE_MB: must be >= 0")
        if c.max_frames < MIN_FRAMES:
            raise ValueError("K1PI_TL_MAX_FRAMES: must be >= %d" % MIN_FRAMES)
        if not 0 <= c.http_port <= 65535:
            raise ValueError("K1PI_TL_HTTP_PORT: must be 0..65535")
        return c


def job_name(filename: str, started: float) -> str:
    """'My Part v2.gcode' -> 'My_Part_v2-20261221-1200' (local time)."""
    base = os.path.basename(filename or "")
    if base.endswith(".gcode"):
        base = base[:-len(".gcode")]
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base)[:60] or "print"
    return base + time.strftime("-%Y%m%d-%H%M", time.localtime(started))


def render_cmd(job_dir: Path, mp4: Path, fps: int) -> List[str]:
    return ["nice", "-n", "19", "ionice", "-c3", "ffmpeg", "-hide_banner",
            "-loglevel", "error", "-y", "-framerate", str(fps),
            "-i", str(job_dir / "%06d.jpg"),
            "-vf", "tpad=stop_mode=clone:stop_duration=2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-threads", "2", "-movflags", "+faststart",
            str(mp4)]


def prune(out_dir: Path, keep: int) -> List[Path]:
    """Delete the oldest mp4s in out_dir beyond the newest `keep`."""
    videos = sorted((p for p in Path(out_dir).glob("*.mp4") if p.is_file()),
                    key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    deleted = []
    for p in videos[max(keep, 0):]:
        try:
            p.unlink()
            deleted.append(p)
        except OSError as e:
            log.warning("prune %s: %s", p.name, type(e).__name__)
    return deleted


def frame_indexes(job_dir: Path) -> List[int]:
    try:
        names = os.listdir(job_dir)
    except OSError:
        return []
    return sorted(int(m.group(1)) for m in map(FRAME_RE.match, names) if m)


def after_render(job_dir: Path, mp4: Path, returncode: Optional[int],
                 keep: int) -> bool:
    """After ffmpeg: on success (exit 0, mp4 not empty) delete the frames
    and prune; otherwise keep the frames and remove a broken mp4."""
    try:
        size = mp4.stat().st_size
    except OSError:
        size = 0
    if returncode == 0 and size > 0:
        shutil.rmtree(job_dir, ignore_errors=True)
        prune(mp4.parent, keep)
        log.info("rendered %s", mp4.name)
        return True
    try:
        mp4.unlink()
    except OSError:
        pass
    log.warning("render of %s failed (exit %s); frames kept", job_dir.name,
                returncode)
    return False


class Planner:
    """All rules. step() returns the commands
        ("capture", job_dir, index)   fetch a frame into job_dir/%06d.jpg
        ("finish", job_dir)           the print ended: create job_dir/DONE
        ("render", job_dir, mp4)      run render_cmd, then after_render
        ("abort_render", job_dir)     a print started: kill that render
    and touches only the job directories (create, job.json, delete small
    jobs, RENDER_FAILED). `now` is the wall-clock time.
    """

    def __init__(self, cfg: TimelapseConfig, root: Path):
        self.cfg = cfg
        self.root = Path(root)
        self.frames_root = self.root / "frames"
        self.last_state: Optional[str] = None  # None until the first step
        self.job: Optional[Path] = None
        self.job_filename = ""
        self.index = 0             # last frame index issued
        self.capturing = False
        self.last_layer: Optional[int] = None
        self.fails = 0
        self._last_failed = False
        self.idle_since: Optional[float] = None
        self.rendering: Optional[Path] = None
        self._abort_sent = False
        self._start_failed = False

    # --- job directories ----------------------------------------------------
    def _jobs(self) -> List[tuple]:
        """(started, dir, meta) of every job directory, oldest first."""
        jobs = []
        try:
            entries = list(self.frames_root.iterdir())
        except OSError:
            return []
        for d in entries:
            try:
                meta = json.loads((d / "job.json").read_text(encoding="utf-8"))
                started = float(meta["started"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            jobs.append((started, d.name, d, meta))
        jobs.sort()
        return [(s, d, m) for s, _, d, m in jobs]

    def _unfinished(self) -> List[tuple]:
        return [j for j in self._jobs() if not (j[1] / "DONE").exists()]

    def _try_start(self, now: float, filename: str, cmds: list) -> None:
        try:
            self._start(now, filename, cmds)
            self._start_failed = False
        except OSError as e:
            # retried on the next step; logged once
            if not self._start_failed:
                log.warning("cannot start a job: %s", type(e).__name__)
            self._start_failed = True

    def _start(self, now: float, filename: str, cmds: list) -> None:
        unfinished = self._unfinished()
        match = [j for j in unfinished if j[2].get("filename") == filename]
        if match:
            job = match[-1][1]
            self._open(job, filename, max(frame_indexes(job) or [0]))
            log.info("resumed %s at frame %d", job.name, self.index + 1)
        else:
            name = job_name(filename, now)
            job = self.frames_root / name
            n = 2
            while job.exists():
                job = self.frames_root / ("%s-%d" % (name, n))
                n += 1
            job.mkdir(parents=True)
            (job / "job.json").write_text(
                json.dumps({"filename": filename, "started": now}),
                encoding="utf-8")
            self._open(job, filename, 0)
            log.info("started %s", job.name)
        for _, other, _ in unfinished:
            if other != job:
                cmds.append(("finish", other))

    def _open(self, job: Path, filename: str, index: int) -> None:
        self.job = job
        self.job_filename = filename
        self.index = index
        self.capturing = True
        self.last_layer = None
        self.fails = 0
        self._last_failed = False

    def _stop(self, why: str) -> None:
        if self.capturing:
            self.capturing = False
            log.info("capture stopped for %s: %s", self.job.name, why)

    def _capture(self, cmds: list, free_mb: float) -> None:
        if not self.capturing:
            return
        if self.index >= self.cfg.max_frames:
            self._stop("%d frames reached" % self.cfg.max_frames)
            return
        if free_mb < self.cfg.min_free_mb:
            self._stop("only %d MB free" % free_mb)
            return
        if not self._last_failed:
            self.fails = 0
        self._last_failed = False
        self.index += 1
        cmds.append(("capture", self.job, self.index))

    # --- feedback from the service ------------------------------------------
    def capture_failed(self) -> None:
        """The last capture did not give a frame: its index is reused (ffmpeg
        stops at a gap in the numbering)."""
        self.index = max(self.index - 1, 0)
        self.fails += 1
        self._last_failed = True
        if self.fails >= MAX_FETCH_FAILURES:
            self._stop("%d snapshot fetches failed in a row" % self.fails)

    def render_finished(self, job: Path, ok: Optional[bool], now: float) -> None:
        """ok: True rendered, False failed, None aborted (not a failure: it
        is rendered again at the next idle time)."""
        self.rendering = None
        self._abort_sent = False
        if ok or ok is None:
            return
        count = self._render_failures(job)[0] + 1
        try:
            (job / "RENDER_FAILED").write_text("%d %.0f\n" % (count, now))
        except OSError as e:
            log.warning("RENDER_FAILED for %s: %s", job.name, type(e).__name__)
        if count >= RENDER_TRIES:
            log.warning("%s: render failed %d times; frames kept, no retry",
                        job.name, count)

    @staticmethod
    def _render_failures(job: Path) -> tuple:
        try:
            count, at = (job / "RENDER_FAILED").read_text().split()
            return int(count), float(at)
        except (OSError, ValueError):
            return 0, 0.0

    # --- rules --------------------------------------------------------------
    def step(self, now: float, print_state: str, filename: str, layer: int,
             idle_state: str, free_mb: float) -> List[tuple]:
        cmds: List[tuple] = []
        first = self.last_state is None
        last = self.last_state or ""
        self.last_state = print_state

        if print_state in PRINTING:
            if self.rendering is not None and not self._abort_sent:
                self._abort_sent = True
                cmds.append(("abort_render", self.rendering))
            if self.job is not None and filename and \
                    filename != self.job_filename:
                # a new print without a visible end of the last one
                cmds.append(("finish", self.job))
                self.job = None
            if self.job is None and (first or last not in PRINTING
                                     or self._start_failed):
                self._try_start(now, filename, cmds)
        elif first:
            # started while no print runs: whatever was left is finished
            for _, job, _ in self._unfinished():
                cmds.append(("finish", job))

        if print_state == "printing" and self.job is not None and \
                layer >= 1 and layer != self.last_layer:
            self.last_layer = layer
            self._capture(cmds, free_mb)

        if print_state not in PRINTING and last in PRINTING and \
                self.job is not None:
            if print_state in ENDED:
                self._capture(cmds, free_mb)
            cmds.append(("finish", self.job))
            log.info("finished %s (%s, %d frames)", self.job.name,
                     print_state or "unknown", self.index)
            self.job = None
            self.capturing = False

        idle = print_state not in PRINTING and idle_state != "Printing"
        if not idle:
            self.idle_since = None
        elif self.idle_since is None:
            self.idle_since = now
        if idle and self.rendering is None and \
                now - self.idle_since >= IDLE_BEFORE_RENDER_S:
            self._pick_render(now, cmds)
        return cmds

    def _pick_render(self, now: float, cmds: list) -> None:
        for _, job, _ in self._jobs():
            if not (job / "DONE").exists():
                continue
            count, at = self._render_failures(job)
            if count >= RENDER_TRIES or (count and now < at + RENDER_RETRY_S):
                continue
            frames = len(frame_indexes(job))
            if frames < MIN_FRAMES:
                shutil.rmtree(job, ignore_errors=True)
                log.info("deleted %s: only %d frames", job.name, frames)
                continue
            self.rendering = job
            self._abort_sent = False
            cmds.append(("render", job, self.root / (job.name + ".mp4")))
            return


class Service:
    """The poll loop's I/O around a Planner."""

    def __init__(self, cfg: TimelapseConfig, root: Path, client,
                 fetch: Callable[[], bytes], disk_free_mb: Callable[[], float],
                 popen=subprocess.Popen, threaded: bool = True):
        self.cfg = cfg
        self.root = Path(root)
        self.client = client
        self.fetch = fetch
        self.disk_free_mb = disk_free_mb
        self.popen = popen
        self.threaded = threaded
        self._lock = threading.Lock()
        self._proc = None                  # the running ffmpeg
        self._abort = threading.Event()
        self.planner = Planner(cfg, self.root)
        self.results: "queue.Queue" = queue.Queue()
        self._unreachable_logged = False

    def tick(self, now: float) -> None:
        self._drain(now)
        try:
            status = self.client.query(QUERY)
        except MoonrakerError as e:
            # no state change while the printer does not answer
            if not self._unreachable_logged:
                log.warning("printer: %s", e)
                self._unreachable_logged = True
            return
        self._unreachable_logged = False
        ps = status.get("print_stats") if isinstance(status, dict) else None
        ps = ps if isinstance(ps, dict) else {}
        info = ps.get("info") if isinstance(ps.get("info"), dict) else {}
        idle = status.get("idle_timeout")
        idle = idle if isinstance(idle, dict) else {}
        try:
            layer = int(info.get("current_layer") or 0)
        except (TypeError, ValueError):
            layer = 0
        state = ps.get("state") if isinstance(ps.get("state"), str) else ""
        filename = ps.get("filename") if isinstance(ps.get("filename"), str) else ""
        idle_state = idle.get("state") if isinstance(idle.get("state"), str) else ""
        cmds = self.planner.step(now, state, filename, layer, idle_state,
                                 self.disk_free_mb())
        for cmd in cmds:
            self._run(cmd)
        self._drain(now)

    def _run(self, cmd: tuple) -> None:
        if cmd[0] == "capture":
            _, job, index = cmd
            try:
                data = self.fetch()
                tmp = job / (".%06d.tmp" % index)
                tmp.write_bytes(data)
                os.replace(tmp, job / ("%06d.jpg" % index))
            except (OSError, ValueError) as e:
                log.warning("frame %d: %s", index, type(e).__name__)
                self.planner.capture_failed()
        elif cmd[0] == "finish":
            try:
                (cmd[1] / "DONE").touch()
            except OSError as e:
                log.warning("finish %s: %s", cmd[1].name, type(e).__name__)
        elif cmd[0] == "abort_render":
            self._abort_render(cmd[1])
        elif cmd[0] == "render":
            _, job, mp4 = cmd
            self._abort.clear()
            if self.threaded:
                threading.Thread(target=self._render, args=(job, mp4),
                                 name="render", daemon=True).start()
            else:
                self._render(job, mp4)

    def _abort_render(self, job: Path) -> None:
        """A print started: kill ffmpeg now (SIGKILL: its partial mp4 is
        thrown away, and SIGTERM would make it finish the file first)."""
        with self._lock:
            self._abort.set()
            proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass
        log.info("render of %s stopped: a print started", job.name)

    def _render(self, job: Path, mp4: Path) -> None:
        rc = None
        try:
            with self._lock:
                if self._abort.is_set():
                    raise InterruptedError
                proc = self.popen(render_cmd(job, mp4, self.cfg.fps),
                                  stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE)
                self._proc = proc
            try:
                _, err = proc.communicate(timeout=RENDER_TIMEOUT_S)
                rc = proc.returncode
                if rc != 0 and err and not self._abort.is_set():
                    tail = err.decode("utf-8", "replace").strip()[-300:]
                    log.warning("ffmpeg: %s", tail)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                log.warning("render of %s timed out", job.name)
            finally:
                with self._lock:
                    self._proc = None
        except InterruptedError:
            pass
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("render of %s: %s", job.name, type(e).__name__)
        if self._abort.is_set():
            try:
                mp4.unlink()
            except OSError:
                pass
            self.results.put((job, None))
            return
        ok = False
        try:
            ok = after_render(job, mp4, rc, self.cfg.keep)
        except Exception as e:  # never kill the render thread silently
            log.error("after render %s: %s", job.name, type(e).__name__)
        self.results.put((job, ok))

    def _drain(self, now: float) -> None:
        while True:
            try:
                job, ok = self.results.get_nowait()
            except queue.Empty:
                return
            self.planner.render_finished(job, ok, now)


class _Handler(http.server.SimpleHTTPRequestHandler):
    """GET/HEAD only (SimpleHTTPRequestHandler has no other methods)."""

    def log_message(self, format, *args):  # noqa: A002 (stdlib signature)
        log.debug("http: " + format, *args)


def start_http(root: Path, bind: str, port: int):
    handler = functools.partial(_Handler, directory=str(root))
    server = http.server.ThreadingHTTPServer((bind, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="http",
                     daemon=True).start()
    return server


def _free_mb(path: Path) -> float:
    try:
        return shutil.disk_usage(str(path)).free / (1024 * 1024)
    except OSError:
        return 0.0


def main(argv=None, environ: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="k1-timelapse",
                                     description=__doc__.split("\n")[0])
    parser.add_argument("--duration", type=float, metavar="S",
                        help="run the loop for S seconds")
    args = parser.parse_args(argv)
    if environ is None:
        environ = config.load_env()
    try:
        settings = config.Settings.from_env(environ)
        cfg = TimelapseConfig.from_env(environ)
    except ValueError as e:
        print("k1-timelapse: %s" % e, file=sys.stderr)
        return 1
    root = Path(settings.state_dir) / "timelapse"
    root.mkdir(parents=True, exist_ok=True)
    client = Moonraker(settings.printer_url, settings.api_key)
    service = Service(cfg, root, client,
                      lambda: camera.fetch_jpeg(settings.snapshot_url),
                      lambda: _free_mb(root))
    if cfg.http_port:
        try:
            start_http(root, cfg.http_bind, cfg.http_port)
            log.info("videos on http://%s:%d/", cfg.http_bind, cfg.http_port)
        except OSError as e:
            log.error("HTTP server on port %d: %s", cfg.http_port,
                      type(e).__name__)
    log.info("k1-timelapse started (poll %.1f s, keep %d)", cfg.poll_s, cfg.keep)
    deadline = None if args.duration is None else _time() + args.duration
    while True:
        now = _time()
        try:
            service.tick(now)
        except Exception as e:  # keep running; never log the text
            log.error("timelapse step failed: %s", type(e).__name__)
        if deadline is not None and now >= deadline:
            return 0
        _sleep(cfg.poll_s)


if __name__ == "__main__":
    config.setup_logging("k1pi.timelapse")
    sys.exit(main())
