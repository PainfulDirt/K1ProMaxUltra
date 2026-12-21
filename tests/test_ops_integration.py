"""W4 Wave 2 integration in tuning.cfg (Task 11) and printer.cfg (Task 12):
the phase-correction include (O9), the backup_printer_cfg shell command
(FG17), the background update check (O7), PRINTER_CLEANUP and
SECURITY_STATUS (FG18, FG4), and the gated driver_TBL override (O10).
Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_integration.py'
"""
import configparser
import os
import re
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, ROOT, load_cfg,
                                make_printer, render)

TUNING = (ROOT / "tuning.cfg").read_text(encoding="utf-8")
PRINTER = (ROOT / "printer.cfg").read_text(encoding="utf-8")
OVERRIDES = "/usr/data/pellcorp-overrides/"
INCLUDE = "[include /usr/data/k1max/phase_correction*.cfg]"


def parse(text):
    c = configparser.RawConfigParser(strict=False,
                                     inline_comment_prefixes=(';', '#'))
    c.read_string(text)
    return c


def headers(text):
    """Section headers in file order, with their line index."""
    out = []
    for i, line in enumerate(text.split("\n")):
        m = re.match(r"^\[([^]]+)\]", line)
        if m:
            out.append((m.group(1), i))
    return out


def line_of(text, needle):
    for i, line in enumerate(text.split("\n")):
        if line.startswith(needle):
            return i
    return -1


class PhaseCorrectionInclude(unittest.TestCase):     # O9
    def test_section_moved_out(self):
        self.assertNotIn("phase_correction", [h for h, _ in headers(TUNING)])

    def test_include_present(self):
        self.assertEqual(TUNING.count(INCLUDE), 1)
        self.assertIn(
            "# [phase_correction] itself is in custom/phase_correction.cfg. "
            "k1max-boot.sh links it to\n"
            "# /usr/data/k1max/ only when the plugin and Kalico's "
            "motion_queuing are installed; an\n"
            "# include glob that matches nothing is skipped, so a printer "
            "without it still starts.\n" + INCLUDE + "\n", TUNING)

    def test_comment_block_kept_and_reworded(self):
        self.assertIn("PHASE_CORRECTION_VERIFY (~7 min). local/kalico-switch.sh "
                      "aug2026 is not needed any\n# more: the include is "
                      "skipped when the plugin is missing.\n# [phase_correction]",
                      TUNING)
        self.assertNotIn("comments this out", TUNING)

    def test_moved_section_has_the_old_values(self):
        c = parse((ROOT / "custom" / "phase_correction.cfg").read_text())
        self.assertEqual(c.get("phase_correction", "steppers"),
                         "stepper_x, stepper_y")
        self.assertEqual(c.get("phase_correction", "compression_error"),
                         "0.00001")


class ShellCommands(unittest.TestCase):
    def setUp(self):
        self.c = parse(TUNING)

    def check_cmd(self, name, script, timeout):
        sec = "gcode_shell_command " + name
        self.assertEqual(self.c.get(sec, "command"), OVERRIDES + script)
        self.assertEqual(self.c.get(sec, "timeout"), timeout)
        self.assertEqual(self.c.get(sec, "verbose"), "True")
        self.assertTrue(os.path.isfile(str(ROOT / script)), script)

    def test_backup_printer_cfg(self):     # FG17
        self.check_cmd("backup_printer_cfg", "custom/backup-printer-cfg.sh",
                       "60")

    def test_backup_between_belts_and_calib_save(self):
        order = [h for h, _ in headers(TUNING)]
        i = order.index("gcode_shell_command backup_printer_cfg")
        self.assertEqual(order[i - 1], "gcode_shell_command k1_graph_belts")
        self.assertEqual(order[i + 1], "delayed_gcode _CALIB_SAVE")
        self.assertIn("# copies printer.cfg and variables.cfg to "
                      "/usr/data/backups/printer-cfg and to the Pi\n"
                      "# (custom/backup-printer-cfg.sh); always exits 0 within "
                      "60 s. _CALIB_SAVE runs it before SAVE_CONFIG\n"
                      "[gcode_shell_command backup_printer_cfg]\n", TUNING)

    def test_cleanup_and_security(self):     # FG18, FG4
        self.check_cmd("k1_cleanup", "custom/cleanup.sh", "120")
        self.check_cmd("k1_security_check", "custom/security-check.sh", "30")

    def test_new_blocks_before_switches(self):
        order = [h for h, _ in headers(TUNING)]
        i = order.index("gcode_macro PRINTER_UPDATE_KALICO")
        self.assertEqual(order[i + 1:i + 5], [
            "gcode_shell_command k1_cleanup", "gcode_macro PRINTER_CLEANUP",
            "gcode_shell_command k1_security_check",
            "gcode_macro SECURITY_STATUS"])
        sec_line = dict(headers(TUNING))["gcode_macro SECURITY_STATUS"]
        self.assertLess(sec_line, line_of(TUNING, "# --- Switches and buttons"))

    def test_descriptions(self):
        self.assertEqual(
            self.c.get("gcode_macro PRINTER_CHECK_UPDATES", "description"),
            "Check Pellcorp and Kalico for updates in the background "
            "(result in UPDATES.md)")
        self.assertEqual(
            self.c.get("gcode_macro PRINTER_CLEANUP", "description"),
            "Free space (old logs, old backups, then old G-code files when "
            "space is low). Lists only; APPLY=1 deletes")
        self.assertEqual(
            self.c.get("gcode_macro SECURITY_STATUS", "description"),
            "Show SSH and Moonraker access (password login, trusted clients, "
            "open ports)")


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class Macros(unittest.TestCase):
    cfg = load_cfg(*CFG_FILES)

    def lines(self, sec, overrides=None, params=None):
        return render(self.cfg, sec, make_printer(self.cfg, overrides),
                      params).lines

    def test_check_updates_in_background(self):     # O7
        self.assertEqual(self.lines("gcode_macro PRINTER_CHECK_UPDATES"),
                         ['RUN_SHELL_COMMAND CMD=k1_check_updates PARAMS="--bg"'])

    def test_cleanup_dry_run_by_default(self):
        self.assertEqual(self.lines("gcode_macro PRINTER_CLEANUP"),
                         ['RUN_SHELL_COMMAND CMD=k1_cleanup PARAMS="--dry-run"'])
        self.assertEqual(self.lines("gcode_macro PRINTER_CLEANUP",
                                    params={"APPLY": "0"}),
                         ['RUN_SHELL_COMMAND CMD=k1_cleanup PARAMS="--dry-run"'])

    def test_cleanup_apply(self):
        self.assertEqual(self.lines("gcode_macro PRINTER_CLEANUP",
                                    params={"APPLY": "1"}),
                         ["RUN_SHELL_COMMAND CMD=k1_cleanup"])

    def test_cleanup_refused_while_printing(self):
        for state in ("printing", "paused"):
            with self.subTest(state=state):
                L = self.lines("gcode_macro PRINTER_CLEANUP",
                               {"print_stats": {"state": state}},
                               {"APPLY": "1"})
                self.assertEqual(
                    L, ["RESPOND TYPE=error MSG='Not available while printing'"])

    def test_security_status(self):
        self.assertEqual(self.lines("gcode_macro SECURITY_STATUS"),
                         ["RUN_SHELL_COMMAND CMD=k1_security_check"])

    def test_calib_save_runs_the_backup(self):
        # the section now exists, so _CALIB_SAVE's guard lets it run (W1)
        L = self.lines("delayed_gcode _CALIB_SAVE", {
            "gcode_macro _CALIB_STATE": {"pending": {"shaper": 400.0}},
            "save_variables": {"variables": {"cal_pending_save": 1}}})
        self.assertIn("RUN_SHELL_COMMAND CMD=backup_printer_cfg", L)



class DriverTBL(unittest.TestCase):     # O10, own commit, gated by P9
    def test_tbl_override_at_the_end(self):
        c = parse(PRINTER)
        for axis in ("stepper_x", "stepper_y"):
            with self.subTest(axis=axis):
                sec = "tmc2209 " + axis
                self.assertEqual(c.options(sec), ["driver_tbl"])
                self.assertEqual(c.get(sec, "driver_TBL"), "2")
        order = [h for h, _ in headers(PRINTER)]
        self.assertEqual(order[-3:], ["heater_bed", "tmc2209 stepper_x",
                                      "tmc2209 stepper_y"])

    def test_gate_comment(self):
        self.assertIn(
            '# Kalico warns "TOFF=1 with TBL=0" at every start; TBL 2 is the '
            "datasheet minimum for TOFF 1.\n"
            "# Applied only after the phase-correction profile check "
            "(W4 printer test P9).\n", PRINTER)
        self.assertIn("git revert", PRINTER)

if __name__ == "__main__":
    unittest.main()
