"""Tests of the smart plug CLI pi/k1pi/plug.py (k1-plug).

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_plug.py' -v
"""
import contextlib
import io
import os
import tempfile
import unittest

from tests.pi_util import FakeOpener
from k1pi import config, plug  # noqa: E402
from k1pi.moonraker import MoonrakerError  # noqa: E402

TASMOTA = {
    "K1PI_PLUG_ON_URL": "http://plug.test/cm?cmnd=Power%20On",
    "K1PI_PLUG_OFF_URL": "http://plug.test/cm?cmnd=Power%20Off",
    "K1PI_PLUG_STATUS_URL": "http://plug.test/cm?cmnd=Power",
    "K1PI_PLUG_CYCLE_URL": "http://plug.test/cm?cmnd=Backlog%20Power%20off"
                           "%3BDelay%20200%3BPower%20on",
}


class FakeClient:
    """Moonraker stand-in for printer_busy: a status dict or an exception."""

    def __init__(self, state="standby", extruder=25.0, error=None,
                 klippy="ready"):
        self.state = state
        self.extruder = extruder
        self.error = error
        self.klippy = klippy
        self.queries = []

    def query(self, objects):
        self.queries.append(objects)
        if self.error:
            raise self.error
        return {"webhooks": {"state": self.klippy},
                "print_stats": {"state": self.state},
                "extruder": {"temperature": self.extruder}}


def run_main(argv, client, opener, env=TASMOTA, fallback=None):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = plug.main(argv, environ=env, opener=opener, client=client,
                       fallback=fallback)
    return rc, out.getvalue()


class TestPlugConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = plug.PlugConfig.from_env({})
        self.assertFalse(cfg.configured)
        self.assertEqual(cfg.status_key, "POWER")
        self.assertEqual(cfg.on_value, "ON")
        self.assertTrue(plug.PlugConfig.from_env(TASMOTA).configured)

    def test_repr_hides_urls(self):
        env = dict(TASMOTA, K1PI_PLUG_ON_URL="http://u:pw-secret@plug/x")
        self.assertNotIn("pw-secret", repr(plug.PlugConfig.from_env(env)))


class TestPlugStatus(unittest.TestCase):
    def test_status_tasmota(self):
        op = FakeOpener(b'{"POWER":"ON"}', b'{"POWER":"OFF"}')
        p = plug.Plug(plug.PlugConfig.from_env(TASMOTA), op)
        self.assertIs(p.status(), True)
        self.assertIs(p.status(), False)
        self.assertEqual(op.calls[0][0], TASMOTA["K1PI_PLUG_STATUS_URL"])
        self.assertEqual(op.calls[0][1], "GET")

    def test_status_dotted_key(self):
        env = {"K1PI_PLUG_STATUS_URL": "http://plug.test/rpc/Switch.GetStatus?id=0",
               "K1PI_PLUG_STATUS_KEY": "a.b", "K1PI_PLUG_ON_VALUE": "true"}
        op = FakeOpener(b'{"a":{"b":true}}', b'{"a":{"b":false}}', b'{"a":{}}')
        p = plug.Plug(plug.PlugConfig.from_env(env), op)
        self.assertIs(p.status(), True)
        self.assertIs(p.status(), False)
        self.assertIsNone(p.status())

    def test_status_unconfigured_none(self):
        op = FakeOpener()
        p = plug.Plug(plug.PlugConfig.from_env({}), op)
        self.assertIsNone(p.status())
        self.assertFalse(p.on())
        self.assertEqual(op.calls, [])

    def test_status_bad_json_none(self):
        op = FakeOpener(b"<html>", b"[1]", OSError("down"))
        p = plug.Plug(plug.PlugConfig.from_env(TASMOTA), op)
        self.assertIsNone(p.status())
        self.assertIsNone(p.status())
        with self.assertLogs("k1pi.plug", "WARNING") as cm:
            self.assertIsNone(p.status())
        self.assertEqual(cm.output, ["WARNING:k1pi.plug:plug request failed: OSError"])

    def test_on_off_cycle_urls(self):
        op = FakeOpener()
        p = plug.Plug(plug.PlugConfig.from_env(TASMOTA), op)
        self.assertTrue(p.on())
        self.assertTrue(p.off())
        self.assertTrue(p.cycle())
        self.assertEqual([c[0] for c in op.calls],
                         [TASMOTA["K1PI_PLUG_ON_URL"], TASMOTA["K1PI_PLUG_OFF_URL"],
                          TASMOTA["K1PI_PLUG_CYCLE_URL"]])
        p = plug.Plug(plug.PlugConfig.from_env(TASMOTA), FakeOpener(OSError()))
        with self.assertLogs("k1pi.plug", "WARNING"):
            self.assertFalse(p.off())


class TestPrinterBusy(unittest.TestCase):
    def test_reasons(self):
        self.assertEqual(plug.printer_busy(FakeClient("printing")), "printing")
        self.assertEqual(plug.printer_busy(FakeClient("paused")), "printing")
        self.assertEqual(plug.printer_busy(FakeClient("complete", 51.0)), "hot")
        self.assertIsNone(plug.printer_busy(FakeClient("complete", 50.0)))
        self.assertEqual(plug.printer_busy(
            FakeClient(error=MoonrakerError("/printer/objects/query: HTTP 503"))),
            "unreachable")

    def test_klipper_down(self):
        # after a shutdown the readings are stale: the last hotend reading
        # decides, and print_stats no longer means a print runs
        self.assertEqual(plug.printer_busy(
            FakeClient("printing", 240.0, klippy="shutdown")), "klipper_down")
        self.assertEqual(plug.printer_busy(
            FakeClient("error", 51.0, klippy="error")), "klipper_down")
        self.assertIsNone(plug.printer_busy(
            FakeClient("printing", 40.0, klippy="shutdown")))
        self.assertEqual(FakeClient().query(None).keys(),
                         {"webhooks", "print_stats", "extruder"})
        client = FakeClient()
        plug.printer_busy(client)
        self.assertEqual(client.queries[0]["webhooks"], ["state"])

    def test_missing_temperature_is_unreachable(self):
        class Partial(FakeClient):
            def query(self, objects):
                return {"print_stats": {"state": "standby"}}
        self.assertEqual(plug.printer_busy(Partial()), "unreachable")


class TestMain(unittest.TestCase):
    def test_off_refused_while_printing(self):
        op = FakeOpener()
        rc, out = run_main(["off"], FakeClient("printing"), op)
        self.assertEqual(rc, 2)
        self.assertIn("printing", out)
        self.assertEqual(op.calls, [])

    def test_off_refused_hot(self):
        op = FakeOpener()
        rc, out = run_main(["off"], FakeClient("complete", 120.0), op)
        self.assertEqual(rc, 2)
        self.assertIn("hot", out)
        self.assertEqual(op.calls, [])

    def test_force_only_overrides_unreachable(self):
        op = FakeOpener()
        for client in (FakeClient("printing"), FakeClient("standby", 200.0)):
            rc, _ = run_main(["off", "--force"], client, op)
            self.assertEqual(rc, 2)
            rc, _ = run_main(["cycle", "--force"], client, op)
            self.assertEqual(rc, 2)
        self.assertEqual(op.calls, [])
        down = FakeClient(error=MoonrakerError("/printer/objects/query: OSError"))
        rc, _ = run_main(["off"], down, op)
        self.assertEqual(rc, 2)
        self.assertEqual(op.calls, [])
        rc, _ = run_main(["off", "--force"], down, op)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in op.calls], [TASMOTA["K1PI_PLUG_OFF_URL"]])

    def test_force_after_klipper_shutdown(self):
        op = FakeOpener()
        down_hot = FakeClient("printing", 240.0, klippy="shutdown")
        rc, out = run_main(["cycle"], down_hot, op)
        self.assertEqual(rc, 2)
        self.assertIn("Klipper is down", out)
        self.assertIn("--force", out)
        self.assertEqual(op.calls, [])
        rc, _ = run_main(["cycle", "--force"], down_hot, op)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in op.calls], [TASMOTA["K1PI_PLUG_CYCLE_URL"]])

    def test_fallback_client_answers(self):
        op = FakeOpener()
        down = FakeClient(error=MoonrakerError("/printer/objects/query: OSError"))
        rc, out = run_main(["off"], down, op, fallback=FakeClient("printing"))
        self.assertEqual(rc, 2)
        self.assertIn("printing", out)
        rc, _ = run_main(["off"], down, op, fallback=FakeClient("standby"))
        self.assertEqual(rc, 0)

    def test_cycle_calls_cycle_url(self):
        op = FakeOpener()
        rc, _ = run_main(["cycle"], FakeClient("standby"), op)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in op.calls], [TASMOTA["K1PI_PLUG_CYCLE_URL"]])

    def test_on_and_status_need_no_printer(self):
        op = FakeOpener(b"{}", b'{"POWER":"ON"}')
        client = FakeClient("printing")
        rc, _ = run_main(["on"], client, op)
        self.assertEqual(rc, 0)
        rc, out = run_main(["status"], client, op)
        self.assertEqual(rc, 0)
        self.assertIn("on", out)
        self.assertEqual(client.queries, [])

    def test_unconfigured_fails(self):
        op = FakeOpener()
        rc, out = run_main(["on"], FakeClient(), op, env={})
        self.assertEqual(rc, 1)
        self.assertIn("K1PI_PLUG_ON_URL", out)
        self.assertEqual(op.calls, [])

    def test_output_never_shows_urls(self):
        op = FakeOpener(OSError(TASMOTA["K1PI_PLUG_OFF_URL"]))
        rc, out = run_main(["off"], FakeClient(), op)
        self.assertEqual(rc, 1)
        self.assertNotIn("plug.test", out)


class TestLoadEnv(unittest.TestCase):
    def test_file_then_environ(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "k1-pi.env")
            with open(path, "w") as f:
                f.write("# comment\n\nK1PI_A=1\nK1PI_B=\"two words\"\n"
                        "K1PI_C=http://x/rpc?id=0&on=false\nbad line\n")
            env = config.load_env(path, {"K1PI_A": "9", "OTHER": "o"})
        self.assertEqual(env["K1PI_A"], "9")
        self.assertEqual(env["K1PI_B"], "two words")
        self.assertEqual(env["K1PI_C"], "http://x/rpc?id=0&on=false")
        self.assertEqual(env["OTHER"], "o")

    def test_missing_file_is_environ(self):
        self.assertEqual(config.load_env("/nonexistent/k1-pi.env", {"X": "1"}),
                         {"X": "1"})


if __name__ == "__main__":
    unittest.main()
