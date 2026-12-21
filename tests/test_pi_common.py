"""Tests of the common Pi package: pi/k1pi/{config,net,notify,moonraker}.py.

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_common.py' -v
"""
import json
import logging
import unittest
import urllib.error
import urllib.parse

from tests.pi_util import FakeOpener
from k1pi import config, moonraker, notify  # noqa: E402  (pi_util sets sys.path)

NTFY_URL = "https://ntfy.sh/secret-topic-123"


def ntfy_settings(token=""):
    env = {"K1PI_NOTIFY": "ntfy", "K1PI_NTFY_URL": NTFY_URL}
    if token:
        env["K1PI_NTFY_TOKEN"] = token
    return config.Settings.from_env(env)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class TestConfig(unittest.TestCase):
    def test_settings_defaults(self):
        s = config.Settings.from_env({})
        self.assertEqual(s.printer_url, "http://192.168.50.2:7125")
        self.assertEqual(s.notify, "none")
        self.assertEqual(s.printer_fallback_url, "")
        self.assertEqual(s.api_key, "")
        self.assertEqual(s.snapshot_url, "http://192.168.50.2:8080/snapshot")
        self.assertEqual(s.state_dir, "/var/lib/k1-pi")

    def test_settings_from_env_names(self):
        s = config.Settings.from_env({
            "K1PI_PRINTER_URL": "http://p:1",
            "K1PI_PRINTER_FALLBACK_URL": "http://f:2",
            "K1PI_SNAPSHOT_URL": "http://s/snap",
            "K1PI_STATE_DIR": "/tmp/x",
            "K1PI_NOTIFY": "Telegram",
            "K1PI_TELEGRAM_CHAT": "42",
        })
        self.assertEqual((s.printer_url, s.printer_fallback_url, s.snapshot_url,
                          s.state_dir, s.notify, s.telegram_chat),
                         ("http://p:1", "http://f:2", "http://s/snap",
                          "/tmp/x", "telegram", "42"))

    def test_settings_bad_notify(self):
        with self.assertRaises(ValueError) as cm:
            config.Settings.from_env({"K1PI_NOTIFY": "pigeon-xyz"})
        self.assertIn("K1PI_NOTIFY", str(cm.exception))
        self.assertNotIn("pigeon-xyz", str(cm.exception))

    def test_settings_repr_redacts(self):
        s = config.Settings.from_env({
            "K1PI_NTFY_URL": NTFY_URL,
            "K1PI_TELEGRAM_TOKEN": "123456:ABC",
            "K1PI_MOONRAKER_API_KEY": "k3y",
        })
        text = repr(s)
        for secret in (NTFY_URL, "secret-topic-123", "123456:ABC", "k3y"):
            self.assertNotIn(secret, text)
        self.assertIn("printer_url", text)

    def test_env_float_error_hides_value(self):
        with self.assertRaises(ValueError) as cm:
            config.env_float({"K1PI_X": "abc"}, "K1PI_X", 1.0)
        self.assertIn("K1PI_X", str(cm.exception))
        self.assertNotIn("abc", str(cm.exception))

    def test_env_int_and_bool(self):
        env = {"A": " 7 ", "B": "yes", "C": "0", "D": "", "E": "maybe"}
        self.assertEqual(config.env_int(env, "A", 1), 7)
        self.assertEqual(config.env_int(env, "D", 3), 3)
        self.assertEqual(config.env_int(env, "missing", 4), 4)
        self.assertTrue(config.env_bool(env, "B", False))
        self.assertFalse(config.env_bool(env, "C", True))
        self.assertTrue(config.env_bool(env, "D", True))
        self.assertEqual(config.env_str(env, "D", "x"), "x")
        with self.assertRaises(ValueError) as cm:
            config.env_bool(env, "E", False)
        self.assertNotIn("maybe", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            config.env_int({"N": "1.5"}, "N", 0)
        self.assertNotIn("1.5", str(cm.exception))

    def test_setup_logging_returns_logger(self):
        log = config.setup_logging("k1pi.test")
        self.assertIsInstance(log, logging.Logger)
        self.assertEqual(log.name, "k1pi.test")


class TestNotifier(unittest.TestCase):
    def test_ntfy_request(self):
        for level, prio in (("info", "3"), ("warn", "4"), ("error", "5")):
            op = FakeOpener()
            n = notify.Notifier(ntfy_settings(), opener=op, now=Clock())
            self.assertTrue(n.send("K1 Max", "done", level))
            self.assertEqual(len(op.calls), 1)
            url, method, _headers, data = op.calls[0]
            self.assertEqual(url, NTFY_URL)
            self.assertEqual(method, "POST")
            self.assertEqual(data, b"done")
            self.assertEqual(op.header(op.calls[0], "Title"), "K1 Max")
            self.assertEqual(op.header(op.calls[0], "Priority"), prio)
            self.assertIsNone(op.header(op.calls[0], "Authorization"))
        self.assertEqual(op.header(op.calls[0], "Title"), "K1 Max")
        op = FakeOpener()
        n = notify.Notifier(ntfy_settings(token="tk_placeholder"), opener=op,
                            now=Clock())
        n.send("K1 Max", "done", "error")
        self.assertEqual(op.header(op.calls[0], "Tags"), "rotating_light")
        self.assertEqual(op.header(op.calls[0], "Authorization"),
                         "Bearer tk_placeholder")

    def test_ntfy_non_ascii_title_is_encoded(self):
        op = FakeOpener()
        n = notify.Notifier(ntfy_settings(), opener=op, now=Clock())
        self.assertTrue(n.send("K1 Max: 60 °C → ok", "bed 60 °C", "info"))
        title = op.header(op.calls[0], "Title")
        title.encode("ascii")  # must be plain ASCII on the wire
        self.assertTrue(title.startswith("=?UTF-8?B?"))
        self.assertEqual(op.calls[0][3], "bed 60 °C".encode("utf-8"))

    def test_telegram_request(self):
        op = FakeOpener(b'{"ok":true}')
        s = config.Settings.from_env({
            "K1PI_NOTIFY": "telegram", "K1PI_TELEGRAM_TOKEN": "123456:ABC",
            "K1PI_TELEGRAM_CHAT": "-1001"})
        n = notify.Notifier(s, opener=op, now=Clock())
        self.assertTrue(n.send("K1 Max", "done"))
        url, method, _headers, data = op.calls[0]
        self.assertEqual(url, "https://api.telegram.org/bot123456:ABC/sendMessage")
        self.assertEqual(method, "POST")
        form = urllib.parse.parse_qs(data.decode())
        self.assertEqual(form["chat_id"], ["-1001"])
        self.assertEqual(form["text"], ["K1 Max\ndone"])

    def test_notify_none_returns_false_and_sends_nothing(self):
        op = FakeOpener()
        n = notify.Notifier(config.Settings.from_env({}), opener=op, now=Clock())
        self.assertFalse(n.send("K1 Max", "done"))
        self.assertEqual(op.calls, [])

    def test_ntfy_without_url_sends_nothing(self):
        op = FakeOpener()
        s = config.Settings.from_env({"K1PI_NOTIFY": "ntfy"})
        n = notify.Notifier(s, opener=op, now=Clock())
        with self.assertLogs("k1pi.notify", level="WARNING"):
            self.assertFalse(n.send("K1 Max", "done"))
        self.assertEqual(op.calls, [])

    def test_failure_logs_no_secret(self):
        for exc in (urllib.error.URLError(NTFY_URL + " failed"),
                    urllib.error.HTTPError(NTFY_URL, 403, NTFY_URL, {}, None),
                    RuntimeError(NTFY_URL)):
            op = FakeOpener(exc)
            n = notify.Notifier(ntfy_settings(token="tk_placeholder"),
                                opener=op, now=Clock())
            with self.assertLogs("k1pi.notify", level="DEBUG") as cm:
                self.assertFalse(n.send("K1 Max", "done", "error"))
            text = "\n".join(cm.output)
            self.assertNotIn("secret-topic-123", text)
            self.assertNotIn("tk_placeholder", text)
            self.assertIn(type(exc).__name__, text)
            if isinstance(exc, urllib.error.HTTPError):
                self.assertIn("403", text)

    def test_rate_limit(self):
        op = FakeOpener()
        clock = Clock()
        n = notify.Notifier(ntfy_settings(), opener=op, now=clock)
        for i in range(20):
            clock.t += 60
            self.assertTrue(n.send("K1 Max", "m%d" % i))
        clock.t += 60
        with self.assertLogs("k1pi.notify", level="WARNING"):
            self.assertFalse(n.send("K1 Max", "m20"))
        self.assertEqual(len(op.calls), 20)
        # an hour after the first send, one slot is free again
        clock.t += 3600 - 20 * 60 + 1
        self.assertTrue(n.send("K1 Max", "later"))
        self.assertEqual(len(op.calls), 21)

    def test_message_truncated_to_1000_chars(self):
        op = FakeOpener()
        n = notify.Notifier(ntfy_settings(), opener=op, now=Clock())
        n.send("K1 Max", "x" * 5000)
        self.assertEqual(len(op.calls[0][3].decode()), 1000)

    def test_unknown_level_is_info(self):
        op = FakeOpener()
        n = notify.Notifier(ntfy_settings(), opener=op, now=Clock())
        n.send("K1 Max", "m", "loud")
        self.assertEqual(op.header(op.calls[0], "Priority"), "3")


class TestMoonraker(unittest.TestCase):
    def test_query_builds_url(self):
        reply = {"result": {"eventtime": 1.0,
                            "status": {"print_stats": {"state": "printing"},
                                       "webhooks": {"state": "ready"}}}}
        op = FakeOpener(json.dumps(reply).encode())
        mr = moonraker.Moonraker("http://192.168.50.2:7125/", opener=op)
        status = mr.query({"print_stats": ["state", "filename"], "webhooks": None})
        self.assertEqual(status, reply["result"]["status"])
        url, method, _h, _d = op.calls[0]
        self.assertEqual(url, "http://192.168.50.2:7125/printer/objects/query"
                              "?print_stats=state,filename&webhooks")
        self.assertEqual(method, "GET")
        self.assertIsNone(op.header(op.calls[0], "X-Api-Key"))

        op = FakeOpener(json.dumps(reply).encode())
        mr = moonraker.Moonraker("http://h:7125", api_key="k3y", opener=op)
        mr.query({"heater_generic chamber": ["temperature"]})
        self.assertEqual(op.calls[0][0], "http://h:7125/printer/objects/query"
                                         "?heater_generic%20chamber=temperature")
        self.assertEqual(op.header(op.calls[0], "X-Api-Key"), "k3y")

    def test_get_post_raw(self):
        op = FakeOpener(b'{"result": {"klippy_state": "ready"}}',
                        b'{"result": "ok"}', b"\x89PNG")
        mr = moonraker.Moonraker("http://h:7125", opener=op, timeout=3.0)
        self.assertEqual(mr.get("/server/info"), {"klippy_state": "ready"})
        self.assertEqual(
            mr.post("/machine/device_power/device",
                    {"device": "printer_plug", "action": "off"}), "ok")
        self.assertEqual(mr.get_raw("/server/files/config/x.json"), b"\x89PNG")
        self.assertEqual(op.calls[0][1], "GET")
        self.assertEqual(op.calls[1][0], "http://h:7125/machine/device_power/device")
        self.assertEqual(op.calls[1][1], "POST")
        self.assertEqual(json.loads(op.calls[1][3]),
                         {"device": "printer_plug", "action": "off"})
        self.assertEqual(op.timeouts, [3.0, 3.0, 3.0])

    def test_get_params(self):
        op = FakeOpener(b'{"result": {}}')
        mr = moonraker.Moonraker("http://h:7125", opener=op)
        mr.get("/server/files/list", {"root": "config"})
        self.assertEqual(op.calls[0][0], "http://h:7125/server/files/list?root=config")

    def test_query_errors_are_moonrakererror(self):
        errors = (
            urllib.error.HTTPError("http://h/x?token=zzz", 503, "Busy", {}, None),
            b"<html>not json",
            b'{"no_result": 1}',
            OSError("connection refused to http://h/?token=zzz"),
            ConnectionResetError(),
        )
        for err in errors:
            mr = moonraker.Moonraker("http://h:7125", opener=FakeOpener(err))
            with self.assertRaises(moonraker.MoonrakerError) as cm:
                mr.query({"webhooks": None})
            msg = str(cm.exception)
            self.assertIn("/printer/objects/query", msg)
            self.assertNotIn("zzz", msg)
        mr = moonraker.Moonraker(
            "http://h:7125", opener=FakeOpener(urllib.error.HTTPError(
                "http://h", 503, "Busy", {}, None)))
        with self.assertRaises(moonraker.MoonrakerError) as cm:
            mr.get("/server/info")
        self.assertIn("503", str(cm.exception))
        mr = moonraker.Moonraker("http://h:7125", opener=FakeOpener(OSError("x")))
        with self.assertRaises(moonraker.MoonrakerError):
            mr.get_raw("/x")
        with self.assertRaises(moonraker.MoonrakerError):
            moonraker.Moonraker("http://h:7125", opener=FakeOpener(OSError())).post("/x")


if __name__ == "__main__":
    unittest.main()
