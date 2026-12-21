"""Camera snapshots from the printer's ustreamer (K1PI_SNAPSHOT_URL).

Used by k1-timelapse and k1-detector.
"""
import urllib.request

from . import net

JPEG_MAGIC = b"\xff\xd8"


def fetch_jpeg(url: str, opener: net.Opener = net.default_opener,
               timeout: float = 5.0) -> bytes:
    """One JPEG frame. Raises OSError when the camera does not answer and
    ValueError("not a JPEG") for anything else (an HTML error page, an empty
    reply). Neither message contains the URL."""
    req = urllib.request.Request(url, headers={"Accept": "image/jpeg"})
    data = opener(req, timeout)
    if not data.startswith(JPEG_MAGIC):
        raise ValueError("not a JPEG")
    return data
