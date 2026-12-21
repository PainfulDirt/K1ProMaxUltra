"""HTTP for the Pi services. Every service takes an injectable `opener`, so
tests never open a socket.

An opener is called as opener(request, timeout) and returns the response
body. It raises OSError on any failure (urllib's URLError and HTTPError are
OSError subclasses), so callers catch one class.
"""
import http.client
import urllib.request
from typing import Callable

Opener = Callable[[urllib.request.Request, float], bytes]

MAX_BYTES = 20 * 1024 * 1024


def default_opener(req: urllib.request.Request, timeout: float) -> bytes:
    """Perform `req` and return at most 20 MiB of body.

    A longer body raises OSError rather than returning a truncated one.
    http.client and URL errors are re-raised as OSError carrying only the
    exception class name, since their text can contain the URL (and with it a
    topic or token).
    """
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_BYTES + 1)
    except OSError:
        raise
    except (http.client.HTTPException, ValueError) as e:
        raise OSError(type(e).__name__) from None
    if len(data) > MAX_BYTES:
        raise OSError("response larger than %d bytes" % MAX_BYTES)
    return data
