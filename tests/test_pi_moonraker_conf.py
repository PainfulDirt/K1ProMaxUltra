"""Tests of the Moonraker snippets in pi/moonraker/ and the secret scan of the
whole pi/ tree.

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_moonraker_conf.py' -v
"""
import configparser
import os
import re
import unittest

from tests.pi_util import PI_DIR

MOONRAKER_DIR = os.path.join(PI_DIR, "moonraker")

SECRET_PATTERNS = [re.compile(p) for p in (
    r"ntfys?://[A-Za-z0-9_-]{6,}",
    r"ntfy\.sh/[A-Za-z0-9_-]{6,}",
    r"bot\d{6,}:[A-Za-z0-9_-]{20,}",
    r"tgram://\d",
    r"tskey-",
    r"X-Api-Key:\s*\S{8,}",
)]
# placeholders such as <topic> or <bot_token> are allowed
PLACEHOLDER = re.compile(r"<[^<>\n]*>")


def load(name):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    with open(os.path.join(MOONRAKER_DIR, name), encoding="utf-8") as f:
        cp.read_file(f)
    return cp


def events(cp, section):
    return {e.strip() for e in cp.get(section, "events").split(",") if e.strip()}


class TestNotifierConf(unittest.TestCase):
    def setUp(self):
        self.cp = load("notifier.conf")

    def test_notifier_sections(self):
        self.assertEqual(self.cp.sections(),
                         ["notifier k1max", "notifier k1max_alert"])

    def test_urls_from_secrets(self):
        for section in self.cp.sections():
            self.assertRegex(self.cp.get(section, "url"),
                             r"^\{secrets\.k1max_notify\.(url|alert_url)\}$")
        self.assertEqual(self.cp.get("notifier k1max", "url"),
                         "{secrets.k1max_notify.url}")
        self.assertEqual(self.cp.get("notifier k1max_alert", "url"),
                         "{secrets.k1max_notify.alert_url}")

    def test_events(self):
        self.assertEqual(events(self.cp, "notifier k1max"), {"complete", "cancelled"})
        self.assertEqual(events(self.cp, "notifier k1max_alert"), {"error", "paused"})

    def test_body_uses_event_message(self):
        for section in self.cp.sections():
            self.assertIn("{event_message}", self.cp.get(section, "body"))


class TestPowerConf(unittest.TestCase):
    SECTION = "power _printer_plug"

    def test_power_conf(self):
        cp = load("power.conf")
        # the leading underscore hides the device from the UI's power menu:
        # Moonraker can't check the hotend temperature before "off"
        self.assertEqual(cp.sections(), [self.SECTION])
        sec = cp[self.SECTION]
        self.assertEqual(sec.get("type"), "tasmota")
        self.assertEqual(sec.get("address"), "{secrets.k1max_plug.address}")
        self.assertIs(cp.getboolean(self.SECTION, "locked_while_printing"), True)
        self.assertIs(cp.getboolean(self.SECTION, "off_when_shutdown"), False)
        self.assertIs(cp.getboolean(self.SECTION,
                                    "restart_klipper_when_powered"), False)

    def test_power_conf_documents_the_hot_check(self):
        with open(os.path.join(MOONRAKER_DIR, "power.conf"),
                  encoding="utf-8") as f:
            text = f.read()
        self.assertIn("no temperature check", text)
        self.assertIn("k1-plug off", text)
        self.assertIn("50", text)

    def test_watch_and_env_use_the_device(self):
        from tests.pi_util import PI_DIR as pi
        with open(os.path.join(pi, "k1-pi.env.example"), encoding="utf-8") as f:
            self.assertIn("K1PI_PLUG_DEVICE=_printer_plug\n", f.read())
        from k1pi import watch
        self.assertEqual(watch.WatchConfig().plug_device, "_printer_plug")


class TestSpoolmanConf(unittest.TestCase):
    def test_spoolman_conf(self):
        cp = load("spoolman.conf")
        self.assertEqual(cp.sections(), ["spoolman"])
        self.assertEqual(cp.get("spoolman", "server"), "http://192.168.50.1:7912")
        self.assertEqual(cp.getint("spoolman", "sync_rate"), 5)

    def test_spoolman_dropin_limits(self):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.optionxform = str
        with open(os.path.join(PI_DIR, "systemd", "spoolman-limits.conf"),
                  encoding="utf-8") as f:
            cp.read_file(f)
        self.assertEqual(cp.sections(), ["Service"])
        svc = cp["Service"]
        self.assertEqual(svc.get("MemoryMax"), "200M")
        self.assertEqual(svc.get("MemoryHigh"), "150M")
        self.assertGreaterEqual(int(svc.get("OOMScoreAdjust")), 300)
        self.assertEqual((svc.get("Nice"), svc.get("CPUWeight"),
                          svc.get("IOSchedulingClass")), ("10", "30", "idle"))


class TestSecretScan(unittest.TestCase):
    def test_no_secret_literals_in_pi_tree(self):
        scanned = 0
        hits = []
        for dirpath, dirnames, filenames in os.walk(PI_DIR):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for name in filenames:
                path = os.path.join(dirpath, name)
                with open(path, "rb") as f:
                    text = f.read().decode("utf-8", "replace")
                scanned += 1
                text = PLACEHOLDER.sub("<>", text)
                for pat in SECRET_PATTERNS:
                    if pat.search(text):
                        # name the file and the pattern, never the match
                        hits.append("%s: %s" % (os.path.relpath(path, PI_DIR),
                                                pat.pattern))
        self.assertGreater(scanned, 0)
        self.assertEqual(hits, [])

    def test_scan_patterns_catch_examples(self):
        # made-up shapes, built at run time so this file holds no literal
        samples = ["ntfys://" + "abcdef12", "https://ntfy.sh/" + "mytopic9",
                   "bot" + "1234567:" + "A" * 24, "tgram://" + "1",
                   "tskey" + "-auth", "X-Api-Key: " + "x" * 10]
        for sample in samples:
            self.assertTrue(any(p.search(sample) for p in SECRET_PATTERNS), sample)
        self.assertFalse(any(p.search(PLACEHOLDER.sub("<>", "ntfys://<topic>"))
                             for p in SECRET_PATTERNS))


if __name__ == "__main__":
    unittest.main()
