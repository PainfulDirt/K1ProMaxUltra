"""Shared helpers of the W6 Pi tests (tests/test_pi_*.py).

Importing this module puts <repo>/pi first on sys.path, so the tests can
"from k1pi import ...". No test opens a network socket: every HTTP request
goes through an injected opener, usually FakeOpener.
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PI_DIR = os.path.join(REPO, "pi")

if not sys.path or sys.path[0] != PI_DIR:
    sys.path.insert(0, PI_DIR)


class FakeOpener:
    """Stands in for k1pi.net.default_opener(req, timeout) -> bytes.

    Each call is recorded in .calls as
    (req.full_url, req.get_method(), dict(req.header_items()), req.data).
    Replies come from the queue in order: bytes are returned, an exception
    (class or instance) is raised. When the queue is empty, .default is
    returned (bytes), or OSError is raised when .default is None.
    """

    def __init__(self, *replies, default=b"{}"):
        self.replies = list(replies)
        self.default = default
        self.calls = []
        self.timeouts = []

    def queue(self, *replies):
        self.replies.extend(replies)

    def __call__(self, req, timeout):
        self.calls.append((req.full_url, req.get_method(),
                           dict(req.header_items()), req.data))
        self.timeouts.append(timeout)
        if self.replies:
            reply = self.replies.pop(0)
        elif self.default is not None:
            reply = self.default
        else:
            raise OSError("FakeOpener: no reply queued")
        if isinstance(reply, BaseException) or (
                isinstance(reply, type) and issubclass(reply, BaseException)):
            raise reply
        return reply

    @staticmethod
    def header(call, name):
        """The value of header `name` in a recorded call, case-insensitive
        (urllib stores "X-Api-Key" as "X-api-key"), or None."""
        for key, value in call[2].items():
            if key.lower() == name.lower():
                return value
        return None
