"""Publish the LiDAR trend page to Fluidd (contract "LiDAR trend page").

W3's helper writes /var/lib/k1-lidar/trend.html on the Pi. This uploads it
through the printer's Moonraker (POST /server/files/upload, root config,
path lidar), so it opens from Fluidd as config/lidar/trend.html. No new HTTP
listener.

    python3 -m k1pi.trend_publish [FILE]

systemd: k1-trend-publish.path (PathModified) starts the oneshot
k1-trend-publish.service after each change. An unchanged file (same mtime
and size as the last upload, remembered in /var/lib/k1-pi) is not sent again.
"""
import logging
import os
import sys
from typing import Mapping, Optional

from . import config
from .moonraker import Moonraker, MoonrakerError

log = logging.getLogger("k1pi.trend_publish")

TREND_FILE = "/var/lib/k1-lidar/trend.html"
STAMP_FILE = "/var/lib/k1-pi/trend-publish.stamp"
UPLOAD_NAME = "trend.html"
UPLOAD_ROOT = "config"
UPLOAD_PATH = "lidar"
TIMEOUT_S = 30.0

_published = {}  # path -> stamp of the last upload in this process


def _stamp(st: os.stat_result) -> str:
    return "%d %d" % (st.st_mtime_ns, st.st_size)


def _last_stamp(path: str) -> Optional[str]:
    if path in _published:
        return _published[path]
    try:
        with open(STAMP_FILE, encoding="utf-8") as f:
            stored_path, _, stamp = f.read().strip().partition("\t")
        return stamp if stored_path == path else None
    except OSError:
        return None


def _save_stamp(path: str, stamp: str) -> None:
    _published[path] = stamp
    try:
        os.makedirs(os.path.dirname(STAMP_FILE), exist_ok=True)
        tmp = STAMP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("%s\t%s\n" % (path, stamp))
        os.replace(tmp, STAMP_FILE)
    except OSError as e:
        log.info("stamp not saved: %s", type(e).__name__)


def publish(path: str, client) -> bool:
    """Upload `path` as config/lidar/trend.html. True when uploaded or
    unchanged since the last upload; False (logged, never raised) when the
    file is missing or the upload fails."""
    try:
        st = os.stat(path)
        stamp = _stamp(st)
        if stamp == _last_stamp(path):
            log.info("%s unchanged; not uploaded", os.path.basename(path))
            return True
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        log.info("nothing to publish: %s", type(e).__name__)
        return False
    try:
        client.upload(UPLOAD_NAME, data, root=UPLOAD_ROOT, path=UPLOAD_PATH)
    except (OSError, MoonrakerError) as e:
        log.warning("upload failed: %s", e if isinstance(e, MoonrakerError)
                    else type(e).__name__)
        return False
    _save_stamp(path, stamp)
    log.info("published %s/%s/%s (%d bytes)", UPLOAD_ROOT, UPLOAD_PATH,
             UPLOAD_NAME, len(data))
    return True


def main(argv=None, environ: Optional[Mapping[str, str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        print("usage: python3 -m k1pi.trend_publish [FILE]", file=sys.stderr)
        return 2
    path = argv[0] if argv else TREND_FILE
    if environ is None:
        environ = config.load_env()
    try:
        settings = config.Settings.from_env(environ)
    except ValueError as e:
        print("trend_publish: %s" % e, file=sys.stderr)
        return 1
    client = Moonraker(settings.printer_url, settings.api_key, timeout=TIMEOUT_S)
    return 0 if publish(path, client) else 1


if __name__ == "__main__":
    config.setup_logging("k1pi.trend_publish")
    sys.exit(main())
