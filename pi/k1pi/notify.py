"""Messages from the Pi straight to the phone (ntfy or Telegram).

This path does not need the printer, so the watchdog can still report a dead
printer. Notifier.send never raises: a failing backend (no internet, wrong
topic) is logged with the exception class and HTTP status only, never with the
URL, topic or token.
"""
import base64
import collections
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from . import net
from .config import Settings

log = logging.getLogger("k1pi.notify")

MAX_MESSAGE = 1000
MAX_TITLE = 200
TIMEOUT_S = 10.0
NTFY_PRIORITY = {"info": "3", "warn": "4", "error": "5"}
NTFY_TAGS = {"warn": "warning", "error": "rotating_light"}
TELEGRAM_API = "https://api.telegram.org"


def _header_text(text: str) -> str:
    """HTTP headers are latin-1 on the wire; ntfy accepts RFC 2047 for UTF-8."""
    try:
        text.encode("ascii")
        return text
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode() + "?="


class Notifier:
    def __init__(self, settings: Settings, opener: net.Opener = net.default_opener,
                 now: Callable[[], float] = time.monotonic, max_per_hour: int = 20):
        self.settings = settings
        self._opener = opener
        self._now = now
        self.max_per_hour = max_per_hour
        self._sent = collections.deque()

    @property
    def enabled(self) -> bool:
        return self.settings.notify in ("ntfy", "telegram")

    def send(self, title: str, message: str, level: str = "info") -> bool:
        """Send one message. True when the backend accepted it."""
        try:
            return self._send(str(title), str(message), str(level))
        except Exception as e:  # never raise into a service loop
            self._log_failure(e)
            return False

    def _send(self, title: str, message: str, level: str) -> bool:
        if not self.enabled:
            return False
        if level not in NTFY_PRIORITY:
            level = "info"
        title = title[:MAX_TITLE]
        message = message[:MAX_MESSAGE]
        if self.settings.notify == "ntfy":
            req = self._ntfy_request(title, message, level)
        else:
            req = self._telegram_request(title, message)
        if req is None:
            return False
        now = self._now()
        while self._sent and now - self._sent[0] >= 3600.0:
            self._sent.popleft()
        if len(self._sent) >= self.max_per_hour:
            log.warning("notification dropped: more than %d per hour",
                        self.max_per_hour)
            return False
        self._sent.append(now)
        self._opener(req, TIMEOUT_S)
        return True

    def _ntfy_request(self, title, message, level):
        s = self.settings
        if not s.ntfy_url:
            log.warning("K1PI_NOTIFY=ntfy but K1PI_NTFY_URL is empty")
            return None
        headers = {"Title": _header_text(title), "Priority": NTFY_PRIORITY[level]}
        if level in NTFY_TAGS:
            headers["Tags"] = NTFY_TAGS[level]
        if s.ntfy_token:
            headers["Authorization"] = "Bearer " + s.ntfy_token
        return urllib.request.Request(s.ntfy_url, data=message.encode("utf-8"),
                                      headers=headers, method="POST")

    def _telegram_request(self, title, message):
        s = self.settings
        if not s.telegram_token or not s.telegram_chat:
            log.warning("K1PI_NOTIFY=telegram but K1PI_TELEGRAM_TOKEN or "
                        "K1PI_TELEGRAM_CHAT is empty")
            return None
        url = f"{TELEGRAM_API}/bot{s.telegram_token}/sendMessage"
        data = urllib.parse.urlencode(
            {"chat_id": s.telegram_chat, "text": title + "\n" + message}).encode()
        return urllib.request.Request(
            url, data=data, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"})

    def _log_failure(self, e: BaseException) -> None:
        # only the class and the HTTP status: the text of a URLError can hold
        # the URL, and with it the ntfy topic or the bot token
        if isinstance(e, urllib.error.HTTPError):
            log.warning("notification failed: %s %s", type(e).__name__, e.code)
        else:
            log.warning("notification failed: %s", type(e).__name__)
