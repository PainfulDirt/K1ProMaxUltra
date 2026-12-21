"""Tests of the spool <-> filament_store link (pi/k1pi/spool_link.py, FG20).

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_spool_link.py' -v
"""
import contextlib
import io
import json
import logging
import unittest
from unittest import mock

from tests.pi_util import FakeOpener
from k1pi import config, spool_link, watch  # noqa: E402
from k1pi.moonraker import MoonrakerError  # noqa: E402


def setUpModule():
    logging.getLogger("k1pi.spool_link").setLevel(logging.CRITICAL)


def tearDownModule():
    logging.getLogger("k1pi.spool_link").setLevel(logging.NOTSET)


def spool(sid=7, name="PLA Matte", extra=None):
    fil = {"id": 3, "name": name}
    if extra is not None:
        fil["extra"] = extra
    return {"id": sid, "filament": fil}


EXPORT = {"version": 1, "exported": "2026-12-21",
          "filaments": {"PLA_Matte_@K1_Max_Tuned|0.4": {"pa": 0.03},
                        "PLA_Matte|0.6": {"pa": 0.02},
                        "PETG|0.4": {"pa": 0.05},
                        "PLA_Matte|abc": {}}}


class FakeClient:
    def __init__(self, spool_id=7, export=EXPORT, error=None):
        self.spool_id = spool_id
        self.export = export
        self.error = error
        self.calls = []

    def get(self, path, params=None):
        self.calls.append(("get", path))
        if self.error:
            raise self.error
        if path == "/server/spoolman/spool_id":
            return {"spool_id": self.spool_id}
        raise MoonrakerError(path + ": HTTP 404")

    def get_raw(self, path):
        self.calls.append(("get_raw", path))
        if self.error:
            raise self.error
        if path == "/server/files/config/filament_store_export.json" and \
                self.export is not None:
            return json.dumps(self.export).encode()
        raise MoonrakerError(path + ": HTTP 404")


def settings(**kw):
    env = {"K1PI_SPOOLMAN_URL": "http://127.0.0.1:7912"}
    env.update(kw)
    return config.Settings.from_env(env)


class TestNames(unittest.TestCase):
    def test_store_name(self):
        self.assertEqual(spool_link.store_name("PLA Matte"), "PLA_Matte")
        self.assertEqual(spool_link.store_name('PETG "HF"'), "PETG_HF")
        self.assertEqual(spool_link.store_name("it's"), "its")
        # idempotent
        self.assertEqual(spool_link.store_name("PLA_Matte"), "PLA_Matte")

    def test_split_key(self):
        self.assertEqual(spool_link.split_key("PLA_Matte|0.6"), ("PLA_Matte", 0.6))
        self.assertEqual(spool_link.split_key("PLA_Matte"), ("PLA_Matte", 0.4))
        self.assertEqual(spool_link.split_key("PLA @K1 Max Tuned|0.4"),
                         ("PLA @K1 Max Tuned", 0.4))
        self.assertEqual(spool_link.split_key("X|abc"), ("X", None))
        self.assertEqual(spool_link.split_key("a|b|0.8"), ("a|b", 0.8))

    def test_same_filament(self):
        self.assertTrue(spool_link.same_filament("PLA Matte", "PLA Matte @K1 Max Tuned"))
        self.assertTrue(spool_link.same_filament("PLA Matte", "PLA_Matte_@K1_Max_Tuned"))
        self.assertFalse(spool_link.same_filament("PLA", "PLA Matte @K1 Max Tuned"))
        self.assertFalse(spool_link.same_filament("PETG", "PLA"))
        self.assertTrue(spool_link.same_filament("PLA_Matte", "PLA Matte"))
        self.assertFalse(spool_link.same_filament("", "PLA"))

    def test_spool_extra_field_wins(self):
        s = spool(name="Matte PLA (Vendor X)",
                  extra={"k1_filament": "\"PLA Matte\""})
        self.assertEqual(spool_link.spool_filament_name(s), "PLA Matte")
        self.assertEqual(spool_link.spool_filament_name(
            spool(name="PLA", extra={"k1_filament": "\"\""})), "PLA")
        self.assertEqual(spool_link.spool_filament_name(
            spool(name="PLA", extra={"other": "1"})), "PLA")
        self.assertEqual(spool_link.spool_filament_name({"id": 1}), "")

    def test_export_keys(self):
        self.assertEqual(spool_link.export_keys(
            {"version": 1, "filaments": {"PLA|0.4": {}}}), ["PLA|0.4"])
        self.assertEqual(spool_link.export_keys({"version": 1}), [])
        self.assertEqual(spool_link.export_keys({"filaments": []}), [])
        self.assertEqual(spool_link.export_keys([]), [])


class TestCheck(unittest.TestCase):
    keys = list(EXPORT["filaments"])

    def test_check_mismatch_warns(self):
        warnings = spool_link.check(spool(7, "PETG"),
                                    "PLA_Matte_@K1_Max_Tuned|0.4", self.keys)
        self.assertEqual(warnings, ["Active spool #7 is 'PETG', but this print "
                                    "uses 'PLA_Matte_@K1_Max_Tuned'"])

    def test_check_match_silent(self):
        for key in ("PLA_Matte_@K1_Max_Tuned|0.4", "PLA Matte @K1 Max Tuned|0.4",
                    "PLA_Matte|0.6", "PLA_Matte"):
            self.assertEqual(spool_link.check(spool(7, "PLA Matte"), key,
                                              self.keys), [], key)

    def test_check_no_spool_silent(self):
        self.assertEqual(spool_link.check(None, "PLA|0.4", self.keys), [])

    def test_report(self):
        text = spool_link.report([spool(7, "PLA Matte"), spool(8, "ABS")],
                                 self.keys)
        self.assertEqual(text.splitlines(),
                         ["#7 PLA_Matte: learned values for nozzle 0.4, 0.6",
                          "#8 ABS: no learned values"])


class TestHook(unittest.TestCase):
    def run_hook(self, client, opener, action=None, s=None):
        action = action or watch.Action("filament_key",
                                        data={"key": "PLA_Matte|0.4"})
        with mock.patch.object(spool_link, "CLIENT_FACTORY",
                               lambda st: client), \
                mock.patch.object(spool_link, "OPENER", opener):
            return spool_link.hook(action, s or settings())

    def test_hook_mismatch_returns_warn_action(self):
        opener = FakeOpener(json.dumps(spool(7, "PETG")).encode())
        acts = self.run_hook(FakeClient(), opener)
        self.assertEqual([(a.kind, a.level) for a in acts], [("notify", "warn")])
        self.assertEqual(acts[0].message, "Active spool #7 is 'PETG', but this "
                         "print uses 'PLA_Matte'")
        self.assertEqual(opener.calls[0][0], "http://127.0.0.1:7912/api/v1/spool/7")

    def test_hook_match_and_no_spool(self):
        opener = FakeOpener(json.dumps(spool(7, "PLA Matte")).encode())
        self.assertEqual(self.run_hook(FakeClient(), opener), [])
        opener = FakeOpener()
        self.assertEqual(self.run_hook(FakeClient(spool_id=None), opener), [])
        self.assertEqual(opener.calls, [])

    def test_hook_without_export_still_checks(self):
        opener = FakeOpener(json.dumps(spool(7, "PETG")).encode())
        acts = self.run_hook(FakeClient(export=None), opener)
        self.assertEqual(len(acts), 1)

    def test_hook_errors_return_empty(self):
        client = FakeClient(error=MoonrakerError("/server/spoolman/spool_id: HTTP 404"))
        self.assertEqual(self.run_hook(client, FakeOpener()), [])
        # Spoolman down, or a reply that is not a spool
        for reply in (OSError("x"), b"not json", b"[]"):
            self.assertEqual(self.run_hook(FakeClient(), FakeOpener(reply)), [],
                             reply)

    def test_hook_ignores_other_actions(self):
        opener = FakeOpener()
        client = FakeClient()
        acts = self.run_hook(client, opener, watch.Action("print_started"))
        self.assertEqual(acts, [])
        self.assertEqual((client.calls, opener.calls), ([], []))


class TestWatchRegistration(unittest.TestCase):
    def setUp(self):
        self._hooks = list(watch.HOOKS)

    def tearDown(self):
        watch.HOOKS[:] = self._hooks

    def test_watch_registers_hook_only_with_url(self):
        watch.HOOKS[:] = []
        watch.register_hooks(config.Settings.from_env({}))
        self.assertEqual(watch.HOOKS, [])
        watch.register_hooks(settings())
        watch.register_hooks(settings())
        self.assertEqual(watch.HOOKS, [spool_link.hook])

    def test_settings_spoolman_url(self):
        self.assertEqual(config.Settings.from_env({}).spoolman_url, "")
        self.assertEqual(settings().spoolman_url, "http://127.0.0.1:7912")

    def test_watch_main_registers(self):
        watch.HOOKS[:] = []
        out = io.StringIO()
        with mock.patch.object(watch, "FACTORY") as factory, \
                contextlib.redirect_stdout(out):
            factory.return_value = watch.Clients(
                mock.Mock(**{"query.side_effect": MoonrakerError("x"),
                             "get.side_effect": MoonrakerError("x")}),
                None, None, mock.Mock())
            watch.main(["--once"], {"K1PI_SPOOLMAN_URL": "http://127.0.0.1:7912"})
        self.assertEqual(watch.HOOKS, [spool_link.hook])


class TestReportCli(unittest.TestCase):
    def test_report_cli(self):
        spools = [spool(7, "PLA Matte")]
        out = io.StringIO()
        with mock.patch.object(spool_link, "CLIENT_FACTORY",
                               lambda st: FakeClient()), \
                mock.patch.object(spool_link, "OPENER",
                                  FakeOpener(json.dumps(spools).encode())), \
                contextlib.redirect_stdout(out):
            rc = spool_link.main(["report"], {"K1PI_SPOOLMAN_URL": "http://h:7912"})
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(),
                         "#7 PLA_Matte: learned values for nozzle 0.4, 0.6")

    def test_report_needs_url(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(spool_link.main(["report"], {}), 1)
        self.assertIn("K1PI_SPOOLMAN_URL", err.getvalue())


if __name__ == "__main__":
    unittest.main()
