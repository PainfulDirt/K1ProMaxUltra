"""W6 Wave 2 integration in tuning.cfg (Task 10): _NOTIFY (a no-op while
notify_enabled is 0, never raises), NOTIFY_ENABLE / NOTIFY_TEST and the
Spoolman macros, plus the _NOTIFY callers of W1/W3. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_pi_integration.py'
"""
import configparser
import glob
import os
import re
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, ROOT, load_cfg,
                                make_printer, render)

NOTIFY = "gcode_macro _NOTIFY"
MACROS = ("_NOTIFY", "NOTIFY_ENABLE", "NOTIFY_TEST", "SET_ACTIVE_SPOOL",
          "CLEAR_ACTIVE_SPOOL")
LEVELS = ("info", "warn", "error")


def tuning():
    c = configparser.ConfigParser(strict=False, interpolation=None)
    c.read(str(ROOT / "tuning.cfg"), encoding="utf-8")
    return c


def repo_cfgs():
    """The repo's Klipper config files: the root *.cfg and custom/*.cfg."""
    return sorted(glob.glob(str(ROOT / "*.cfg"))
                  + glob.glob(str(ROOT / "custom" / "*.cfg")))


def gcode(section):
    return tuning().get(section, "gcode")


class StaticTests(unittest.TestCase):
    def test_notify_macro_present(self):
        g = gcode(NOTIFY)
        self.assertIn('action_call_remote_method("notify"', g)
        self.assertIn("notify_enabled", g)
        self.assertIn("k1max_alert", g)

    def test_notifier_names_match_conf(self):
        conf = configparser.ConfigParser(strict=False, interpolation=None)
        conf.read(str(ROOT / "pi" / "moonraker" / "notifier.conf"),
                  encoding="utf-8")
        names = re.findall(r'name=\("([^"]+)" if .*? else "([^"]+)"\)', gcode(NOTIFY))
        self.assertEqual(len(names), 1, gcode(NOTIFY))
        for name in names[0]:
            self.assertIn("notifier " + name, conf.sections())
        self.assertEqual(names[0], ("k1max", "k1max_alert"))

    def test_notify_callers_valid(self):
        # every G-code call of _NOTIFY (W1, W3, W6) passes MSG="..." with no
        # inner '"' and a LEVEL Klipper's parser keeps whole; Klipper cuts
        # an argument list at ; # *, so a literal message has none of them
        calls = 0
        for path in repo_cfgs():
            with open(path, encoding="utf-8") as f:
                for no, line in enumerate(f, 1):
                    s = line.strip()
                    if not (s == "_NOTIFY" or s.startswith("_NOTIFY ")):
                        continue
                    calls += 1
                    where = "%s:%d" % (os.path.basename(path), no)
                    m = re.search(r'\bMSG="([^"]*)"', s)
                    self.assertIsNotNone(m, where)
                    rest = s[:m.start()] + s[m.end():]
                    self.assertNotIn('"', rest, where)
                    literal = re.sub(r"\{[^}]*\}", "", m.group(1))
                    self.assertNotRegex(literal, r"[;#*]", where)
                    lv = re.search(r"\bLEVEL=(\S+)", rest)
                    if lv:
                        self.assertTrue(lv.group(1) in LEVELS
                                        or lv.group(1).startswith("{"),
                                        where)
        self.assertGreaterEqual(calls, 3)       # W1's two and NOTIFY_TEST

    def test_spool_macros_present(self):
        g = gcode("gcode_macro SET_ACTIVE_SPOOL")
        self.assertIn('action_call_remote_method("spoolman_set_active_spool"',
                      g)
        self.assertIn("params.ID", g)
        self.assertIn("spool_id=None", gcode("gcode_macro CLEAR_ACTIVE_SPOOL"))

    def test_no_duplicate_macro_names(self):
        for name in MACROS:
            n = 0
            for path in repo_cfgs():
                with open(path, encoding="utf-8") as f:
                    n += sum(1 for l in f
                             if l.strip() == "[gcode_macro %s]" % name)
            self.assertEqual(n, 1, name)

    def test_appended_at_the_end(self):
        text = (ROOT / "tuning.cfg").read_text(encoding="utf-8")
        i = text.index("# --- Notifications and Spoolman (pi/, W6) ---")
        self.assertLess(text.index("[start_report]"), i)
        self.assertLess(text.index("[hotend_guard]"), i)
        self.assertTrue(text.rstrip("\n").endswith(
            "{action_call_remote_method(\"spoolman_set_active_spool\", "
            "spool_id=None)}"))


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class RenderTests(unittest.TestCase):
    cfg = load_cfg(*CFG_FILES)

    def run_macro(self, name, variables=None, params=None):
        p = make_printer(self.cfg, {"save_variables": {
            "variables": dict(variables or {})}})
        return render(self.cfg, "gcode_macro " + name, p, params)

    def test_notify_off_is_a_no_op(self):
        for variables in ({}, {"notify_enabled": 0}, {"notify_enabled": "x"},
                          {"notify_enabled": None}):
            with self.subTest(variables=variables):
                r = self.run_macro("_NOTIFY", variables,
                                   {"MSG": "hello", "LEVEL": "error"})
                self.assertEqual(r.lines, [])
                self.assertEqual(r.remote_calls, [])

    def test_notify_on_levels(self):
        on = {"notify_enabled": 1}
        for level, name in (("info", "k1max"), ("WARN", "k1max_alert"),
                            ("error", "k1max_alert"), ("bogus", "k1max")):
            with self.subTest(level=level):
                r = self.run_macro("_NOTIFY", on, {"MSG": "Bed hot",
                                                   "LEVEL": level})
                want = level.lower() if level.lower() in LEVELS else "info"
                self.assertEqual(r.remote_calls, [("notify", {
                    "name": name, "message": "[%s] Bed hot" % want})])
                self.assertEqual(r.lines, [])

    def test_notify_defaults_and_cap(self):
        on = {"notify_enabled": 1}
        r = self.run_macro("_NOTIFY", on)
        self.assertEqual(r.remote_calls, [("notify", {
            "name": "k1max", "message": "[info] (no message)"})])
        r = self.run_macro("_NOTIFY", on, {"MSG": "x" * 700})
        self.assertEqual(r.remote_calls[0][1]["message"],
                         "[info] " + "x" * 500)

    def test_notify_enable(self):
        for params, value, word in (({}, 1, "on"), ({"ENABLE": "1"}, 1, "on"),
                                    ({"ENABLE": "0"}, 0, "off"),
                                    ({"ENABLE": "7"}, 0, "off")):
            with self.subTest(params=params):
                r = self.run_macro("NOTIFY_ENABLE", params=params)
                self.assertEqual(r.lines, [
                    "SAVE_VARIABLE VARIABLE=notify_enabled VALUE=%d" % value,
                    'RESPOND TYPE=command MSG="Notifications %s"' % word])

    def test_notify_test(self):
        r = self.run_macro("NOTIFY_TEST")
        self.assertEqual(r.lines, ['RESPOND TYPE=command MSG="Notifications '
                                   'are off: NOTIFY_ENABLE ENABLE=1"'])
        r = self.run_macro("NOTIFY_TEST", {"notify_enabled": 1},
                           {"LEVEL": "warn"})
        self.assertEqual(r.lines[0],
                         '_NOTIFY MSG="Test from the K1 Max" LEVEL=warn')

    def test_spool_macros(self):
        r = self.run_macro("SET_ACTIVE_SPOOL", params={"ID": "12"})
        self.assertEqual(r.remote_calls,
                         [("spoolman_set_active_spool", {"spool_id": 12})])
        r = self.run_macro("SET_ACTIVE_SPOOL")
        self.assertEqual(r.remote_calls, [])
        self.assertEqual(r.lines, ['RESPOND TYPE=error MSG="SET_ACTIVE_SPOOL '
                                   'needs ID="'])
        r = self.run_macro("CLEAR_ACTIVE_SPOOL")
        self.assertEqual(r.remote_calls,
                         [("spoolman_set_active_spool", {"spool_id": None})])


if __name__ == "__main__":
    unittest.main()
