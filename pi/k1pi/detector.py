"""k1-detector: opt-in spaghetti detection on the camera frames (FG14).

    python -m k1pi.detector                  service loop (systemd: k1-detector)
    python -m k1pi.detector --inspect        model input/output names and shapes
    python -m k1pi.detector --image F...     score per image and the memory peak
                                             (the measured gate, see below)
    python -m k1pi.detector --duration S     run the loop for S seconds

Report-only by default: a "warn" and an "alert" message per print. With
K1PI_DETECT_PAUSE=1 an alert also pauses the print (POST /printer/print/pause,
once). The service refuses to start unless the model's sha256 equals
K1PI_DETECT_MODEL_SHA256.

Memory: the model (a few hundred MB once loaded) is loaded only when a print
reaches layer 2, checked against K1PI_DETECT_MODEL_SHA256 again, and dropped
when the print ends (complete, cancelled, error, standby), so it is never in
memory while the timelapse renders (that runs only when no print runs).

The gate measures the real footprint: --image ends with the peak RSS and the
MemoryMax it needs (peak x 1.25, rounded up to 16 MiB), and exits 3 when the
cgroup it runs in allows less. Run it under the unit's limit:
    cd /opt/k1-pi && sudo systemd-run --scope -p MemoryMax=512M \
        venv-detector/bin/python -m k1pi.detector --image frame.jpg

This module is stdlib only. The ONNX backend (numpy, PIL, onnxruntime) lives
in detector_onnx.py and is imported only when a model is loaded, inside the
detector venv (/opt/k1-pi/venv-detector).
"""
import argparse
import ctypes
import gc
import hashlib
import logging
import math
import os
import re
import resource
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Mapping, Optional, Tuple

try:
    from typing import Protocol
except ImportError:  # Python < 3.8
    Protocol = object

from . import camera, config
from .moonraker import Moonraker, MoonrakerError
from .notify import Notifier

log = logging.getLogger("k1pi.detector")

TITLE = "K1 Max"
MIB = 1024 * 1024
MEMORY_HEADROOM = 1.25
POLL_S = 5.0
KEEP_FRAMES = 50
PRINTING = ("printing", "paused")
QUERY = {"print_stats": ["state", "filename", "info"]}

# confidence and normalised box (x1, y1, x2, y2)
Detection = Tuple[float, Tuple[float, float, float, float]]

# replaced in tests
_monotonic = time.monotonic
_sleep = time.sleep


class Backend(Protocol):
    def detect(self, jpeg: bytes) -> List[Detection]:
        ...


def _onnx_backend(model_path: str) -> Backend:
    from . import detector_onnx  # numpy, PIL, onnxruntime: venv only
    return detector_onnx.OnnxBackend(model_path, threads=1)


BACKEND_FACTORY: Callable[[str], Backend] = _onnx_backend


def verified_loader(model: str, sha256: str,
                    factory: Callable[[str], Backend]) -> Callable[[], Backend]:
    """A loader that checks the model's sha256 before each load: the file
    may have changed since the service started."""
    def load() -> Backend:
        if file_sha256(model) != sha256.lower():
            raise ValueError("model sha256 does not match")
        return factory(model)
    return load


def free_memory() -> None:
    """Hand the dropped model's memory back to the system (best effort:
    glibc keeps freed heap pages until malloc_trim)."""
    gc.collect()
    try:
        ctypes.CDLL(None).malloc_trim(0)
    except (OSError, AttributeError, TypeError):
        pass


# --- scoring --------------------------------------------------------------------
def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def nms(dets: List[Detection], iou: float = 0.4) -> List[Detection]:
    """Greedy non-maximum suppression, highest confidence first: a box that
    overlaps a kept one by more than `iou` is dropped."""
    kept: List[Detection] = []
    for det in sorted(dets, key=lambda d: d[0], reverse=True):
        if all(_iou(det[1], k[1]) <= iou for k in kept):
            kept.append(det)
    return kept


def frame_score(dets: List[Detection], min_conf: float = 0.25) -> float:
    return float(sum(d[0] for d in dets if d[0] >= min_conf))


class Tracker:
    """Exponentially weighted mean of the frame scores (starts at 0). The
    first `warmup` frames always give "ok"; "alert" needs the mean at or
    above `alert` on 2 consecutive frames (the first one gives "warn")."""

    def __init__(self, alpha: float = 0.2, warn: float = 0.4,
                 alert: float = 0.8, warmup: int = 3):
        self.alpha = alpha
        self.warn = warn
        self.alert = alert
        self.warmup = warmup
        self.reset()

    def reset(self) -> None:
        self.ewm = 0.0
        self.frames = 0
        self.above_alert = 0

    def update(self, score: float) -> str:
        self.frames += 1
        self.ewm = self.alpha * score + (1 - self.alpha) * self.ewm
        if self.frames <= self.warmup:
            self.above_alert = 0
            return "ok"
        if self.ewm >= self.alert:
            self.above_alert += 1
            return "alert" if self.above_alert >= 2 else "warn"
        self.above_alert = 0
        return "warn" if self.ewm >= self.warn else "ok"


# --- config ---------------------------------------------------------------------
@dataclass
class DetectConfig:
    interval_s: float = 20.0
    model: str = "/var/lib/k1-pi/detector/model.onnx"
    model_sha256: str = ""
    pause: bool = False
    warn: float = 0.4
    alert: float = 0.8

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "DetectConfig":
        d = cls()
        c = cls(
            interval_s=config.env_float(environ, "K1PI_DETECT_INTERVAL_S",
                                        d.interval_s),
            model=config.env_str(environ, "K1PI_DETECT_MODEL", d.model),
            model_sha256=config.env_str(environ, "K1PI_DETECT_MODEL_SHA256",
                                        d.model_sha256).lower(),
            pause=config.env_bool(environ, "K1PI_DETECT_PAUSE", d.pause),
            warn=config.env_float(environ, "K1PI_DETECT_WARN", d.warn),
            alert=config.env_float(environ, "K1PI_DETECT_ALERT", d.alert),
        )
        if c.interval_s <= 0:
            raise ValueError("K1PI_DETECT_INTERVAL_S: must be > 0")
        if not 0 < c.warn <= c.alert:
            raise ValueError("K1PI_DETECT_WARN/K1PI_DETECT_ALERT: "
                             "need 0 < warn <= alert")
        return c


# --- the loop -------------------------------------------------------------------
def _job(filename: str) -> str:
    base = os.path.basename(filename or "")
    if base.endswith(".gcode"):
        base = base[:-len(".gcode")]
    return re.sub(r"[^A-Za-z0-9._-]", "_", base)[:60] or "print"


class Loop:
    """`load` gives the backend; it is called when a print reaches layer 2
    and the backend is dropped (then `release`) when the print ends."""

    def __init__(self, cfg: DetectConfig, load: Callable[[], Backend], client,
                 notifier, fetch: Callable[[], bytes],
                 frame_dir: Optional[Path] = None):
        self.cfg = cfg
        self.load = load
        self.release: Callable[[], None] = free_memory
        self.backend: Optional[Backend] = None
        self.client = client
        self.notifier = notifier
        self.fetch = fetch
        self.frame_dir = Path(frame_dir) if frame_dir is not None else None
        self.tracker = Tracker(warn=cfg.warn, alert=cfg.alert)
        self.filename: Optional[str] = None
        self.last_state = ""
        self._new_print()

    def _new_print(self) -> None:
        self.tracker.reset()
        self.last_frame: Optional[float] = None
        self.warned = self.alerted = self.paused = False
        self.load_failed = False

    def _unload(self) -> None:
        if self.backend is not None:
            self.backend = None
            self.release()
            log.info("model unloaded")

    def _ensure_backend(self) -> bool:
        if self.backend is not None:
            return True
        if self.load_failed:
            return False
        try:
            self.backend = self.load()
        except Exception as e:  # retried at the next print
            self.load_failed = True
            log.warning("model load failed: %s", type(e).__name__)
            return False
        log.info("model loaded")
        return True

    def tick(self, now: float, print_state: str, layer: int,
             filename: str) -> List[str]:
        """One poll; returns the events emitted ("warn", "alert", "pause")."""
        if filename != self.filename or (
                print_state in PRINTING and self.last_state not in PRINTING):
            self.filename = filename
            self._new_print()
        self.last_state = print_state
        if print_state not in PRINTING:
            self._unload()
        if print_state != "printing" or layer < 2:
            return []
        if self.last_frame is not None and \
                now - self.last_frame < self.cfg.interval_s:
            return []
        self.last_frame = now
        if not self._ensure_backend():
            return []
        try:
            jpeg = self.fetch()
        except (OSError, ValueError) as e:
            log.warning("snapshot: %s", type(e).__name__)
            return []
        try:
            score = frame_score(nms(self.backend.detect(jpeg)))
        except Exception as e:  # a model problem must not end the service
            log.warning("detect: %s", type(e).__name__)
            return []
        level = self.tracker.update(score)
        log.debug("layer %d score %.3f ewm %.3f %s", layer, score,
                  self.tracker.ewm, level)
        events: List[str] = []
        if level in ("warn", "alert") and not self.warned:
            self.warned = True
            events.append("warn")
            self.notifier.send(TITLE, f"Print may be failing: {filename} "
                               f"(layer {layer}); watching", "warn")
        if level == "alert" and not self.alerted:
            self.alerted = True
            events.append("alert")
            self.save_frame(jpeg, filename, layer)
            self.notifier.send(TITLE, f"Possible spaghetti on {filename} "
                               f"(layer {layer}); frame saved on the Pi", "error")
            if self.cfg.pause and not self.paused:
                self.paused = True
                events.append("pause")
                try:
                    self.client.post("/printer/print/pause")
                    log.info("print paused")
                except MoonrakerError as e:
                    log.warning("pause failed: %s", e)
                    self.notifier.send(TITLE, "The detector could not pause "
                                       "the print", "error")
        return events

    def save_frame(self, jpeg: bytes, filename: str, layer: int) -> None:
        """<frame_dir>/<job>-<layer>.jpg; the newest 50 frames are kept."""
        if self.frame_dir is None:
            return
        try:
            self.frame_dir.mkdir(parents=True, exist_ok=True)
            path = self.frame_dir / ("%s-%d.jpg" % (_job(filename), layer))
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(jpeg)
            os.replace(tmp, path)
            frames = sorted(self.frame_dir.glob("*.jpg"),
                            key=lambda p: p.stat().st_mtime, reverse=True)
            for old in frames[KEEP_FRAMES:]:
                old.unlink()
        except OSError as e:
            log.warning("saving the frame: %s", type(e).__name__)


# --- main -----------------------------------------------------------------------
def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _peak_rss_bytes() -> int:
    """The peak resident set of this process (ru_maxrss is KiB on Linux)."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def _cgroup_memory_max(proc: str = "/proc/self/cgroup",
                       root: str = "/sys/fs/cgroup") -> Optional[int]:
    """memory.max of this process's cgroup (v2) in bytes; None when there is
    no limit or it can't be read."""
    try:
        with open(proc) as f:
            lines = f.read().splitlines()
        path = next(line[3:] for line in lines if line.startswith("0::"))
        with open(os.path.join(root, path.lstrip("/"), "memory.max")) as f:
            return int(f.read().strip())
    except (OSError, StopIteration, ValueError):
        return None


def memory_needed_mib(peak_bytes: int) -> int:
    return int(math.ceil(peak_bytes * MEMORY_HEADROOM / MIB / 16)) * 16


def _poll(client) -> Tuple[str, int, str]:
    status = client.query(QUERY)
    ps = status.get("print_stats") if isinstance(status, dict) else None
    ps = ps if isinstance(ps, dict) else {}
    info = ps.get("info") if isinstance(ps.get("info"), dict) else {}
    try:
        layer = int(info.get("current_layer") or 0)
    except (TypeError, ValueError):
        layer = 0
    state = ps.get("state") if isinstance(ps.get("state"), str) else ""
    filename = ps.get("filename") if isinstance(ps.get("filename"), str) else ""
    return state, layer, filename


def main(argv=None, environ: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="k1-detector",
                                     description=__doc__.split("\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--inspect", action="store_true",
                       help="print the model's input and output shapes")
    group.add_argument("--image", nargs="+", metavar="FILE",
                       help="print the frame score of each JPEG file")
    group.add_argument("--duration", type=float, metavar="S",
                       help="run the loop for S seconds")
    args = parser.parse_args(argv)
    if environ is None:
        environ = config.load_env()
    try:
        settings = config.Settings.from_env(environ)
        cfg = DetectConfig.from_env(environ)
    except ValueError as e:
        print("k1-detector: %s" % e, file=sys.stderr)
        return 1

    if args.inspect:
        from . import detector_onnx
        print(detector_onnx.inspect(cfg.model))
        return 0
    if args.image:
        backend = BACKEND_FACTORY(cfg.model)
        for path in args.image:
            with open(path, "rb") as f:
                score = frame_score(nms(backend.detect(f.read())))
            print("%.3f %s" % (score, path))
        peak = _peak_rss_bytes()
        need = memory_needed_mib(peak)
        limit = _cgroup_memory_max()
        print("memory: peak RSS %d MiB; MemoryMax needs >= %dM (cgroup max: %s)"
              % (peak // MIB, need,
                 "none" if limit is None else "%dM" % (limit // MIB)))
        if limit is not None and need * MIB > limit:
            print("k1-detector: the model needs more memory than this cgroup "
                  "allows: raise MemoryMax in k1-detector.service, or keep "
                  "the detector off", file=sys.stderr)
            return 3
        return 0

    if not cfg.model_sha256:
        print("k1-detector: K1PI_DETECT_MODEL_SHA256 is not set "
              "(sha256sum of the model)", file=sys.stderr)
        return 1
    try:
        actual = file_sha256(cfg.model)
    except OSError as e:
        print("k1-detector: cannot read the model %s: %s"
              % (cfg.model, type(e).__name__), file=sys.stderr)
        return 1
    if actual != cfg.model_sha256:
        print("k1-detector: the model's sha256 does not match "
              "K1PI_DETECT_MODEL_SHA256; not starting", file=sys.stderr)
        return 1

    client = Moonraker(settings.printer_url, settings.api_key)
    loop = Loop(cfg, verified_loader(cfg.model, cfg.model_sha256,
                                     BACKEND_FACTORY),
                client, Notifier(settings),
                lambda: camera.fetch_jpeg(settings.snapshot_url),
                frame_dir=Path(settings.state_dir) / "detector")
    log.info("k1-detector started (every %.0f s, pause %s)", cfg.interval_s,
             "on" if cfg.pause else "off")
    deadline = None if args.duration is None else _monotonic() + args.duration
    unreachable = False
    while True:
        now = _monotonic()
        try:
            state, layer, filename = _poll(client)
            unreachable = False
            loop.tick(now, state, layer, filename)
        except MoonrakerError as e:
            if not unreachable:
                log.warning("printer: %s", e)
            unreachable = True
        except Exception as e:  # keep running; never log the text
            log.error("detector step failed: %s", type(e).__name__)
        if deadline is not None and now >= deadline:
            return 0
        _sleep(min(POLL_S, cfg.interval_s))


if __name__ == "__main__":
    config.setup_logging("k1pi.detector")
    sys.exit(main())
