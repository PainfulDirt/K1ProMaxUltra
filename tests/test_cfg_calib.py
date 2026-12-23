"""Render tests of the forced-calibration macros in tuning.cfg (C1, C10, C11,
FG6, FG17): results stay pending until a saved printer.cfg confirms them.
Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_calib.py'
"""
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, index_of, literal_of,
                                load_cfg, make_printer, merged, render)

cfg = load_cfg(*CFG_FILES)


def lines(section, printer, params=None):
    return render(cfg, section, printer, params).lines


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class PendingTests(unittest.TestCase):
    def due_printer(self, pending=None, extra=None):
        # 400 print hours, shaper last calibrated at 100 h (every 200 h),
        # heater and twist not due; Forced_Calibration on (cfg value 1)
        p = make_printer(cfg, {
            "save_variables": {"variables": {
                "print_hours": 400.0, "cal_shaper_hours": 100.0,
                "cal_heater_hours": 390.0, "cal_twist_hours": 390.0}},
            "heater_bed": {"target": 60.0},
            # Pellcorp's (not in the repo)
            "gcode_macro _START_END_PARAMS": {"start_preheat_nozzle_temp": 150},
            "gcode_macro _LOAD_CELL_TOUCH_Z": {"touch_temp": 150}})
        if pending is not None:
            p = merged(p, {"gcode_macro _CALIB_STATE": {"pending": pending}})
        return merged(p, extra or {})

    def test_state_defaults(self):
        st = make_printer(cfg)["gcode_macro _CALIB_STATE"]
        self.assertEqual(st["pending"], {})
        self.assertEqual(st["sections"], {
            "heater": ["extruder", "heater_bed"],
            "shaper": ["input_shaper"],
            "twist": ["axis_twist_compensation"]})
        self.assertEqual(render(cfg, "gcode_macro _CALIB_STATE",
                                make_printer(cfg)).lines, [])

    def test_mark_pending_writes_pending_not_hours(self):
        p = make_printer(cfg, {
            "configfile": {"save_config_pending_items": {
                "input_shaper": {"shaper_type_x": "3hump_ei",
                                 "shaper_freq_x": "79.2"},
                "bed_mesh lidar": {"points": "\n0.1, 0.2"}}},
            "save_variables": {"variables": {"cal_pending": {
                "twist": {"hours": 100.0, "expect": {}}}}}})
        out = render(cfg, "gcode_macro _CALIB_MARK_PENDING", p,
                     {"KIND": "shaper", "HOURS": "190.4"})
        pend = literal_of(out.lines[index_of(
            out.lines, "SAVE_VARIABLE VARIABLE=cal_pending ")])
        self.assertEqual(pend, {
            "twist": {"hours": 100.0, "expect": {}},
            "shaper": {"hours": 190.4, "expect": {
                "input_shaper|shaper_type_x": "3hump_ei",
                "input_shaper|shaper_freq_x": "79.2"}}})
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_pending_save VALUE=1",
                      out.lines)
        self.assertEqual(literal_of(out.lines[index_of(
            out.lines, "SET_GCODE_VARIABLE MACRO=_CALIB_STATE")]),
            {"shaper": 190.4})
        self.assertFalse(any("cal_shaper_hours" in l for l in out.lines))

    def test_mark_pending_skips_unsafe_values(self):
        items = {"extruder": {"control": "mpc", "a": "x'y", "b": 'x"y',
                              "c": "x;y", "d": "1\n2", "e": "z" * 201,
                              "f": "  7.5  "},
                 "heater_bed": {"pid_kp": 70.1},
                 "input_shaper": {"shaper_freq_x": "50.0"}}
        p = make_printer(cfg, {"configfile": {
            "save_config_pending_items": items}})
        L = lines("gcode_macro _CALIB_MARK_PENDING", p,
                  {"KIND": "heater", "HOURS": "500"})
        pend = literal_of(L[index_of(L, "SAVE_VARIABLE VARIABLE=cal_pending ")])
        self.assertEqual(pend, {"heater": {"hours": 500.0, "expect": {
            "extruder|control": "mpc", "extruder|f": "7.5",
            "heater_bed|pid_kp": "70.1"}}})
        # every written value is a literal with no '"' or ';' inside
        for l in L:
            if l.startswith(("SAVE_VARIABLE", "SET_GCODE_VARIABLE")):
                value = l.split("VALUE=", 1)[1]
                self.assertNotIn(";", value)
                self.assertNotIn('"', value.strip('"'))

    def test_mark_pending_not_mapping_replaced(self):
        p = make_printer(cfg, {"save_variables": {"variables": {
            "cal_pending": "garbage"}}})
        L = lines("gcode_macro _CALIB_MARK_PENDING", p,
                  {"KIND": "twist", "HOURS": "12.5"})
        self.assertEqual(
            literal_of(L[index_of(L, "SAVE_VARIABLE VARIABLE=cal_pending ")]),
            {"twist": {"hours": 12.5, "expect": {}}})

    def test_mark_pending_merges_ram_state(self):
        p = make_printer(cfg, {"gcode_macro _CALIB_STATE": {
            "pending": {"heater": 10.0}}})
        L = lines("gcode_macro _CALIB_MARK_PENDING", p,
                  {"KIND": "twist", "HOURS": "12.5"})
        self.assertEqual(literal_of(L[index_of(
            L, "SET_GCODE_VARIABLE MACRO=_CALIB_STATE")]),
            {"heater": 10.0, "twist": 12.5})

    def test_shaper_due_marks_pending(self):
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28", self.due_printer())
        self.assertGreaterEqual(index_of(L, "SHAPER_CALIBRATE"), 0)
        self.assertGreater(
            index_of(L, "_CALIB_SHAPER_DONE HOURS=400"),
            index_of(L, "SHAPER_CALIBRATE BELTS=1 ON_FAIL=report"))
        # nothing that keeps a whole sweep in klippy's memory on the K1
        self.assertEqual(index_of(L, "TEST_RESONANCES"), -1)
        self.assertFalse(any("cal_shaper_hours" in l for l in L))
        self.assertFalse(any("cal_pending_save" in l for l in L))
        self.assertEqual(index_of(L, "MPC_CALIBRATE"), -1)

    def test_forced_with_few_print_hours(self):
        # CALIBRATE_NEXT_PRINT writes hours - every: negative on a printer
        # with fewer hours than the interval (2026-12-23: never ran)
        p = self.due_printer(extra={"save_variables": {"variables": {
            "print_hours": 247.321, "cal_heater_hours": -252.679,
            "cal_shaper_hours": 247.321, "cal_twist_hours": -52.679}}})
        L = lines("gcode_macro _CALIB_TWIST_IF_DUE", p)
        self.assertGreaterEqual(index_of(L, "AXIS_TWIST_TOUCH_CALIBRATE"), 0)
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28", p)
        self.assertGreaterEqual(index_of(L, "_CALIB_HEATER_RUN"), 0)
        self.assertEqual(index_of(L, "SHAPER_CALIBRATE"), -1)

    def test_shaper_done_only_when_applied(self):
        for applied in (True, False):
            p = make_printer(cfg, {"shaper_remote": {"applied": applied}})
            L = lines("gcode_macro _CALIB_SHAPER_DONE", p, {"HOURS": "400"})
            self.assertEqual(
                index_of(L, "_CALIB_MARK_PENDING KIND=shaper HOURS=400") >= 0,
                applied)

    def test_heater_due_marks_pending(self):
        # heater every 500 h: 600 print hours, last at 0
        p = self.due_printer(extra={"save_variables": {"variables": {
            "print_hours": 600.0, "cal_heater_hours": 0.0,
            "cal_shaper_hours": 590.0}}})
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28", p)
        self.assertGreaterEqual(
            index_of(L, "_CALIB_HEATER_RUN HOURS=600.0 "), 0, L)
        # the calibration macro, after a cool-down that finished
        p = merged(p, {"gcode_macro _CALIB_COOL_STEP": {"done": True}})
        L += lines("gcode_macro _CALIB_HEATER_RUN", p,
                   {"HOURS": "600.0", "PID_TARGET": "60.0"})
        self.assertGreater(
            index_of(L, "_CALIB_MARK_PENDING KIND=heater HOURS=600"),
            index_of(L, "PID_CALIBRATE"))
        self.assertFalse(any("cal_heater_hours" in l for l in L))
        self.assertFalse(any("cal_pending_save" in l for l in L))

    def test_not_due_when_pending_in_ram(self):
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28",
                  self.due_printer(pending={"shaper": 399.0}))
        self.assertEqual(index_of(L, "SHAPER_CALIBRATE"), -1)

    def test_heater_not_due_when_pending_in_ram(self):
        p = self.due_printer(pending={"heater": 599.0}, extra={
            "save_variables": {"variables": {
                "print_hours": 600.0, "cal_heater_hours": 0.0,
                "cal_shaper_hours": 590.0}}})
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28", p)
        self.assertEqual(index_of(L, "_CALIB_HEATER_RUN"), -1)
        p = merged(p, {"gcode_macro _CALIB_STATE": {"pending": {"heater": 99.0}}})
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28", p)
        self.assertGreaterEqual(index_of(L, "_CALIB_HEATER_RUN"), 0)

    def test_twist_due_rule(self):
        p = self.due_printer(extra={"save_variables": {"variables": {
            "cal_twist_hours": 0.0}}})
        L = lines("gcode_macro _CALIB_TWIST_IF_DUE", p)
        self.assertGreaterEqual(index_of(L, "AXIS_TWIST_TOUCH_CALIBRATE"), 0)
        self.assertIn("_CALIB_TWIST_DONE HOURS=400.0", L)
        p = merged(p, {"gcode_macro _CALIB_STATE": {"pending": {"twist": 399.0}}})
        L = lines("gcode_macro _CALIB_TWIST_IF_DUE", p)
        self.assertEqual(index_of(L, "AXIS_TWIST_TOUCH_CALIBRATE"), -1)

    def test_twist_done_marks_pending(self):
        p = make_printer(cfg, {"twist_touch": {"applied": True}})
        self.assertEqual(lines("gcode_macro _CALIB_TWIST_DONE", p,
                               {"HOURS": "400"}),
                         ["_CALIB_MARK_PENDING KIND=twist HOURS=400"])

    def test_twist_not_applied_marks_nothing(self):
        p = make_printer(cfg, {"twist_touch": {"applied": False}})
        L = lines("gcode_macro _CALIB_TWIST_DONE", p, {"HOURS": "400"})
        self.assertEqual(len(L), 1)
        self.assertTrue(L[0].startswith("RESPOND TYPE=error"))

    def test_next_print_drops_ram_and_persisted_pending(self):
        p = make_printer(cfg, {
            "gcode_macro _CALIB_STATE": {"pending": {"shaper": 399.0,
                                                     "twist": 398.0}},
            "save_variables": {"variables": {
                "print_hours": 400.0,
                "cal_pending": {"shaper": {"hours": 399.0, "expect": {}},
                                "twist": {"hours": 398.0, "expect": {}}}}}})
        L = lines("gcode_macro CALIBRATE_NEXT_PRINT", p, {"WHAT": "shaper"})
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_shaper_hours VALUE=200.0", L)
        self.assertEqual(literal_of(L[index_of(
            L, "SET_GCODE_VARIABLE MACRO=_CALIB_STATE")]), {"twist": 398.0})
        self.assertEqual(literal_of(L[index_of(
            L, "SAVE_VARIABLE VARIABLE=cal_pending ")]),
            {"twist": {"hours": 398.0, "expect": {}}})
        self.assertFalse(any("cal_twist_hours" in l for l in L))

        L = lines("gcode_macro CALIBRATE_NEXT_PRINT", p, {"WHAT": "all"})
        self.assertEqual(literal_of(L[index_of(
            L, "SET_GCODE_VARIABLE MACRO=_CALIB_STATE")]), {})
        self.assertEqual(literal_of(L[index_of(
            L, "SAVE_VARIABLE VARIABLE=cal_pending ")]), {})
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_heater_hours VALUE=-100.0", L)

    def test_next_print_message_when_switch_on(self):
        L = lines("gcode_macro CALIBRATE_NEXT_PRINT", make_printer(cfg),
                  {"WHAT": "twist"})
        self.assertTrue(any(l.startswith("RESPOND") and
                            "twist will run before the next print" in l
                            for l in L))

    def test_next_print_message_when_switch_off(self):   # C11
        p = make_printer(cfg, {"output_pin Forced_Calibration": {"value": 0.0}})
        L = lines("gcode_macro CALIBRATE_NEXT_PRINT", p, {"WHAT": "twist"})
        self.assertTrue(any(l.startswith("RESPOND") and
                            "Forced_Calibration switch is OFF" in l for l in L))
        self.assertIn(
            'RESPOND TYPE=command MSG="Forced calibration: twist is due, but '
            'the Forced_Calibration switch is OFF: it runs before a print '
            'only once the switch is on"', L)

    def test_status_shows_waiting(self):
        p = make_printer(cfg, {
            "gcode_macro _CALIB_STATE": {"pending": {"shaper": 400.0,
                                                     "heater": 400.0}},
            "save_variables": {"variables": {"print_hours": 400.0}}})
        L = lines("gcode_macro CALIBRATION_STATUS", p)
        self.assertTrue(L[-1].startswith("RESPOND TYPE=command"))
        self.assertIn("waiting for the automatic save: ", L[-1])
        self.assertIn("shaper", L[-1])
        self.assertIn("heater", L[-1])
        # pending results count as done: shaper not "due now"
        shaper = [l for l in L if "Input shaper" in l][0]
        self.assertIn("due in 200.0 h", shaper)

    def test_status_nothing_waiting(self):
        L = lines("gcode_macro CALIBRATION_STATUS", make_printer(cfg))
        self.assertFalse(any("waiting for the automatic save" in l for l in L))


BACKUP = {"configfile": {"config": {
    "gcode_shell_command backup_printer_cfg": {"command": "x"}}}}
COMMIT = "gcode_macro _CALIB_SAVE_DO"
SAVES = ("delayed_gcode _CALIB_SAVE", COMMIT)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class SaveTests(unittest.TestCase):
    def idle_pending(self, pending=None, extra=None):
        # idle, cold, no heater target, shaper results waiting in RAM
        p = make_printer(cfg, {
            "gcode_macro _CALIB_STATE": {"pending": (
                {"shaper": 400.0} if pending is None else pending)},
            "save_variables": {"variables": {"cal_pending_save": 1}}})
        return merged(p, extra or {})

    def test_save_order_backup_then_commit(self):
        L = lines("delayed_gcode _CALIB_SAVE", self.idle_pending(extra=BACKUP))
        arm = index_of(L, "UPDATE_DELAYED_GCODE ID=_CALIB_SAVE_COMMIT DURATION=1")
        self.assertGreaterEqual(arm, 0)
        self.assertLess(arm, index_of(L, "RUN_SHELL_COMMAND CMD=backup_printer_cfg"))
        self.assertEqual(index_of(L, "SAVE_CONFIG"), -1)
        self.assertLess(index_of(L, "RESPOND TYPE=command MSG='Forced calibration: "
                                    "backing up printer.cfg, then saving "
                                    "(Klipper restarts)'"), arm)

    def test_commit_armed_before_belt_graph(self):
        # review fix: RUN_SHELL_COMMAND can raise (a missing script), which
        # ends the rest of the script. The commit timer and the backup come
        # first, so a failing belt graph can't keep the results unsaved
        p = merged(self.idle_pending(extra=BACKUP), {"save_variables": {
            "variables": {"cal_belts_pending": 1}}})
        L = lines("delayed_gcode _CALIB_SAVE", p)
        arm = index_of(L, "UPDATE_DELAYED_GCODE ID=_CALIB_SAVE_COMMIT")
        backup = index_of(L, "RUN_SHELL_COMMAND CMD=backup_printer_cfg")
        graph = index_of(L, "RUN_SHELL_COMMAND CMD=k1_graph_belts")
        self.assertTrue(0 <= arm < backup < graph, L)

    def test_save_without_backup_section(self):
        # tuning.cfg has the section since W4 Task 11: drop it to test the guard
        p = self.idle_pending()
        p["configfile"]["config"].pop("gcode_shell_command backup_printer_cfg",
                                      None)
        L = lines("delayed_gcode _CALIB_SAVE", p)
        self.assertGreaterEqual(
            index_of(L, "UPDATE_DELAYED_GCODE ID=_CALIB_SAVE_COMMIT DURATION=1"), 0)
        self.assertFalse(any("backup_printer_cfg" in l for l in L))
        self.assertEqual(index_of(L, "SAVE_CONFIG"), -1)

    def test_flag_never_cleared_by_save_path(self):
        p = self.idle_pending(extra=BACKUP)
        for sec in SAVES:
            with self.subTest(section=sec):
                L = lines(sec, p)
                self.assertFalse(any(
                    l.startswith("SAVE_VARIABLE VARIABLE=cal_pending")
                    for l in L))

    def test_commit_rearms_retry_then_saves(self):
        L = lines(COMMIT, self.idle_pending())
        self.assertEqual(L[-1], "SAVE_CONFIG")
        self.assertIn("UPDATE_DELAYED_GCODE ID=_CALIB_SAVE DURATION=1800",
                      L[:-1])

    def test_commit_checks_busy_under_the_mutex(self):
        # review fix: a delayed_gcode renders its template before it takes
        # the G-code mutex, so its busy check would be stale (a print started
        # meanwhile runs first). The timer only calls a macro, which is
        # rendered when it runs, under the mutex
        for ov in ({}, {"print_stats": {"state": "printing"}},
                   {"heater_bed": {"target": 60.0}}):
            p = merged(self.idle_pending(), ov)
            self.assertEqual(lines("delayed_gcode _CALIB_SAVE_COMMIT", p),
                             ["_CALIB_SAVE_DO"])
        self.assertIn(COMMIT, cfg.sections())

    def test_commit_has_no_initial_duration(self):
        self.assertFalse(cfg.has_option("delayed_gcode _CALIB_SAVE_COMMIT",
                                        "initial_duration"))

    def test_busy_defers(self):     # C10
        for ov in ({"print_stats": {"state": "paused"}},
                   {"print_stats": {"state": "printing"}},
                   {"idle_timeout": {"state": "Printing"}},
                   {"extruder": {"temperature": 61.0}},
                   {"extruder": {"target": 200.0}},
                   {"heater_bed": {"target": 60.0}}):
            for sec in SAVES:
                with self.subTest(override=ov, section=sec):
                    p = merged(self.idle_pending(extra=BACKUP), ov)
                    p = merged(p, {"save_variables": {"variables": {
                        "cal_belts_pending": 1}}})
                    self.assertEqual(
                        lines(sec, p),
                        ["UPDATE_DELAYED_GCODE ID=_CALIB_SAVE DURATION=300"])

    def test_ready_is_idle(self):
        p = self.idle_pending(extra={"idle_timeout": {"state": "Ready"},
                                     "extruder": {"temperature": 60.0}})
        self.assertEqual(lines(COMMIT, p)[-1], "SAVE_CONFIG")

    def test_no_ram_pending_no_save(self):
        p = self.idle_pending(pending={}, extra=BACKUP)
        L = lines("delayed_gcode _CALIB_SAVE", p)
        self.assertEqual(index_of(L, "SAVE_CONFIG"), -1)
        self.assertEqual(index_of(L, "UPDATE_DELAYED_GCODE ID=_CALIB_SAVE_COMMIT"), -1)
        self.assertEqual(index_of(L, "RUN_SHELL_COMMAND CMD=backup_printer_cfg"), -1)
        self.assertEqual(lines(COMMIT, p), [])

    def test_belts_graph_kept(self):
        p = self.idle_pending(pending={}, extra={"save_variables": {
            "variables": {"cal_belts_pending": 1}}})
        L = lines("delayed_gcode _CALIB_SAVE", p)
        self.assertLess(index_of(L, "SAVE_VARIABLE VARIABLE=cal_belts_pending VALUE=0"),
                        index_of(L, "RUN_SHELL_COMMAND CMD=k1_graph_belts"))

    def test_end_of_print_arms_save(self):
        for key in ("cal_pending_save", "cal_belts_pending"):
            with self.subTest(key=key):
                p = make_printer(cfg, {"save_variables": {"variables": {key: 1}}})
                self.assertIn("UPDATE_DELAYED_GCODE ID=_CALIB_SAVE DURATION=300",
                              lines("gcode_macro _CALIB_END_OF_PRINT", p))
        self.assertEqual(index_of(lines("gcode_macro _CALIB_END_OF_PRINT",
                                        make_printer(cfg)),
                                  "UPDATE_DELAYED_GCODE"), -1)


BOOT = "delayed_gcode _CALIB_BOOT"
TREND = "gcode_macro _SHAPER_TREND"
NOTIFY = {"gcode_macro _NOTIFY": {}}


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class BootTests(unittest.TestCase):
    def boot_printer(self, expect=None, config=None, extra=None):
        v = {"cal_pending_save": 1, "cal_pending": {"shaper": {
            "hours": 400.0,
            "expect": ({"input_shaper|shaper_freq_y": "44.0"}
                       if expect is None else expect)}}}
        p = make_printer(cfg, {"save_variables": {"variables": v}})
        # tuning.cfg defines _NOTIFY since W6 Task 10: tests add it back (extra)
        p.pop("gcode_macro _NOTIFY", None)
        # configfile.config as the restarted Klipper loaded it
        p["configfile"]["config"].pop("input_shaper", None)
        p = merged(p, {"configfile": {"config": (
            {"input_shaper": {"shaper_freq_y": "44.0"}}
            if config is None else config)}})
        return merged(p, extra or {})

    def assert_flags_cleared(self, L):
        self.assertIn('SAVE_VARIABLE VARIABLE=cal_pending VALUE="{}"', L)
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_pending_save VALUE=0", L)

    def test_boot_initial_duration(self):
        self.assertEqual(cfg.get(BOOT, "initial_duration"), "3")

    def test_boot_commits_verified(self):
        L = lines(BOOT, self.boot_printer())
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_shaper_hours VALUE=400.0", L)
        self.assertGreater(
            index_of(L, "SAVE_VARIABLE VARIABLE=cal_pending_save VALUE=0"),
            index_of(L, "SAVE_VARIABLE VARIABLE=cal_shaper_hours"))
        self.assertGreater(
            index_of(L, "SAVE_VARIABLE VARIABLE=cal_pending "),
            index_of(L, "SAVE_VARIABLE VARIABLE=cal_shaper_hours"))
        self.assert_flags_cleared(L)
        self.assertFalse(any(l.startswith("RESPOND TYPE=error") for l in L))
        self.assertEqual(L[-1], "_SHAPER_TREND")

    def test_boot_commits_after_manual_save(self):
        # Review Focus 2: the user ran SAVE_CONFIG by hand before the
        # automatic save. The expect dict came from _CALIB_MARK_PENDING, no
        # _CALIB_SAVE involved: the values are in printer.cfg -> committed,
        # no false "lost" alarm
        p = make_printer(cfg, {"configfile": {"save_config_pending_items": {
            "input_shaper": {"shaper_freq_y": "44.0",
                             "shaper_type_y": "mzv"}}}})
        M = lines("gcode_macro _CALIB_MARK_PENDING", p,
                  {"KIND": "shaper", "HOURS": "400"})
        cp = literal_of(M[index_of(M, "SAVE_VARIABLE VARIABLE=cal_pending ")])
        p = make_printer(cfg, {"save_variables": {"variables": {
            "cal_pending_save": 1, "cal_pending": cp}}})
        p = merged(p, {"configfile": {"config": {"input_shaper": {
            "shaper_freq_y": "44.0", "shaper_type_y": "mzv"}}}})
        L = lines(BOOT, p)
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_shaper_hours VALUE=400.0", L)
        self.assertFalse(any(l.startswith("RESPOND TYPE=error") for l in L))
        self.assert_flags_cleared(L)

    def test_boot_option_names_case_insensitive(self):
        # review fix: Klipper's PID_CALIBRATE pends "pid_Kp" (configfile.set
        # keeps the case), configfile.config holds what configparser read
        # back: "pid_kp". The keys compare case-insensitively
        items = {"heater_bed": {"pid_Kp": "70.1", "pid_Ki": "1.2",
                                "pid_Kd": "900.0"}}
        p = make_printer(cfg, {"configfile": {
            "save_config_pending_items": items}})
        M = lines("gcode_macro _CALIB_MARK_PENDING", p,
                  {"KIND": "heater", "HOURS": "390"})
        cp = literal_of(M[index_of(M, "SAVE_VARIABLE VARIABLE=cal_pending ")])
        loaded = {"heater_bed": {"pid_kp": "70.1", "pid_ki": "1.2",
                                 "pid_kd": "900.0"}}
        for rec in (cp, {"heater": {"hours": 390.0, "expect": {
                "heater_bed|pid_Kp": "70.1"}}}):
            p = make_printer(cfg, {"save_variables": {"variables": {
                "cal_pending_save": 1, "cal_pending": rec}}})
            p["configfile"]["config"].pop("heater_bed", None)
            p = merged(p, {"configfile": {"config": loaded}})
            L = lines(BOOT, p)
            self.assertIn(
                "SAVE_VARIABLE VARIABLE=cal_heater_hours VALUE=390.0", L)
            self.assertFalse(any(l.startswith("RESPOND TYPE=error")
                                 for l in L), L)
        # a different value is still caught
        p = make_printer(cfg, {"save_variables": {"variables": {
            "cal_pending_save": 1, "cal_pending": cp}}})
        p["configfile"]["config"].pop("heater_bed", None)
        p = merged(p, {"configfile": {"config": {"heater_bed": {
            "pid_kp": "71.0", "pid_ki": "1.2", "pid_kd": "900.0"}}}})
        self.assertFalse(any("cal_heater_hours" in l
                             for l in lines(BOOT, p)))

    def test_boot_value_trimmed(self):
        L = lines(BOOT, self.boot_printer(config={"input_shaper": {
            "shaper_freq_y": " 44.0 "}}))
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_shaper_hours VALUE=400.0", L)

    def test_boot_lost_when_config_differs(self):
        # Review Focus 1
        L = lines(BOOT, self.boot_printer(config={"input_shaper": {
            "shaper_freq_y": "52.0"}}))
        self.assertFalse(any("cal_shaper_hours" in l for l in L))
        err = [l for l in L if l.startswith("RESPOND TYPE=error")]
        self.assertEqual(len(err), 1)
        self.assertIn("the shaper results were not saved", err[0])
        self.assertIn("it runs again before the next print", err[0])
        self.assertNotIn(";", err[0])
        self.assert_flags_cleared(L)
        self.assertEqual(L[-1], "_SHAPER_TREND")

    def test_boot_lost_when_power_off_before_save(self):
        # Review Focus 1: printer.cfg has no input_shaper section at all
        L = lines(BOOT, self.boot_printer(config={}))
        self.assertFalse(any("cal_shaper_hours" in l for l in L))
        self.assertEqual(len([l for l in L if l.startswith("RESPOND TYPE=error")]), 1)
        self.assert_flags_cleared(L)

    def test_boot_lost_when_option_missing(self):
        L = lines(BOOT, self.boot_printer(config={"input_shaper": {
            "shaper_freq_x": "44.0"}}))
        self.assertFalse(any("cal_shaper_hours" in l for l in L))

    def test_boot_unverifiable_commits(self):
        L = lines(BOOT, self.boot_printer(expect={}))
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_shaper_hours VALUE=400.0", L)
        self.assertTrue(any(l.startswith("RESPOND") and "not verified" in l
                            for l in L))
        self.assertFalse(any(l.startswith("RESPOND TYPE=error") for l in L))
        self.assert_flags_cleared(L)

    def test_boot_two_kinds(self):
        v = {"cal_pending": {
            "shaper": {"hours": 400.0, "expect": {
                "input_shaper|shaper_freq_y": "44.0"}},
            "heater": {"hours": 390.0, "expect": {
                "heater_bed|pid_kp": "70.1"}}}}
        p = merged(self.boot_printer(), {"save_variables": {"variables": v}})
        L = lines(BOOT, p)
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_shaper_hours VALUE=400.0", L)
        self.assertFalse(any("cal_heater_hours" in l for l in L))
        err = [l for l in L if l.startswith("RESPOND TYPE=error")]
        self.assertEqual(len(err), 1)
        self.assertIn("the heater results were not saved", err[0])

    def test_boot_notify_only_when_defined(self):
        bad = {"input_shaper": {"shaper_freq_y": "52.0"}}
        L = lines(BOOT, self.boot_printer(config=bad, extra=NOTIFY))
        self.assertGreaterEqual(index_of(L, "_NOTIFY LEVEL=warn"), 0)
        self.assertNotIn(";", L[index_of(L, "_NOTIFY LEVEL=warn")])
        L = lines(BOOT, self.boot_printer(config=bad))
        self.assertFalse(any(l.startswith("_NOTIFY") for l in L))
        # a verified commit notifies nothing
        L = lines(BOOT, self.boot_printer(extra=NOTIFY))
        self.assertFalse(any(l.startswith("_NOTIFY") for l in L))

    def test_boot_notifies_last(self):
        # FOLLOWUPS M4: 3 s after a restart Moonraker may not have registered
        # "notify"; _NOTIFY then raises and stops the macro. The cleanup and
        # the shaper trend must already have run by then
        bad = {"input_shaper": {"shaper_freq_y": "52.0"}}
        L = lines(BOOT, self.boot_printer(config=bad, extra=NOTIFY))
        n = index_of(L, "_NOTIFY LEVEL=warn")
        self.assert_flags_cleared(L)
        self.assertGreater(n, index_of(L, "SAVE_VARIABLE VARIABLE=cal_pending "))
        self.assertGreater(n, index_of(L, "SAVE_VARIABLE VARIABLE=cal_pending_save"))
        self.assertGreater(n, index_of(L, "_SHAPER_TREND"))
        self.assertTrue(all(l.startswith("_NOTIFY") for l in L[n:]))

    def test_boot_rearms_belts(self):
        p = make_printer(cfg, {"save_variables": {"variables": {
            "cal_belts_pending": 1}}})
        self.assertEqual(lines(BOOT, p), [
            "UPDATE_DELAYED_GCODE ID=_CALIB_SAVE DURATION=300", "_SHAPER_TREND"])

    def test_boot_flag_only_cleared(self):
        p = make_printer(cfg, {"save_variables": {"variables": {
            "cal_pending_save": 1}}})
        L = lines(BOOT, p)
        self.assert_flags_cleared(L)
        self.assertEqual(L[-1], "_SHAPER_TREND")

    def test_boot_garbage_pending_cleared(self):
        p = make_printer(cfg, {"save_variables": {"variables": {
            "cal_pending": "garbage", "cal_pending_save": 0}}})
        L = lines(BOOT, p)
        self.assert_flags_cleared(L)
        self.assertFalse(any("_hours" in l for l in L))

    def test_boot_nothing_pending_writes_nothing(self):
        self.assertEqual(lines(BOOT, make_printer(cfg)), ["_SHAPER_TREND"])
        p = make_printer(cfg, {"save_variables": {"variables": {
            "cal_pending": {}, "cal_pending_save": 0}}})
        self.assertEqual(lines(BOOT, p), ["_SHAPER_TREND"])


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class ShaperTrendTests(unittest.TestCase):
    S = {"input_shaper": {"shaper_type_x": "3hump_ei", "shaper_freq_x": 79.2,
                          "shaper_type_y": "mzv", "shaper_freq_y": 44.0}}

    def trend_printer(self, hist, extra=None):
        p = make_printer(cfg, {"configfile": {"settings": self.S},
                               "save_variables": {"variables": {
                                   "shaper_history": hist}},
                               "start_report": {"today": "2026-12-21"}})
        # tuning.cfg defines _NOTIFY since W6 Task 10: tests add it back (extra)
        p.pop("gcode_macro _NOTIFY", None)
        return merged(p, extra or {})

    def saved(self, L):
        return literal_of(L[index_of(L, "SAVE_VARIABLE VARIABLE=shaper_history")])

    def test_trend_seeds_and_warns(self):
        hist = [["2026-10-01", "3hump_ei", 77.6, "mzv", 52.0]]
        L = lines(TREND, self.trend_printer(hist))
        self.assertEqual(self.saved(L), [
            ["2026-10-01", "3hump_ei", 77.6, "mzv", 52.0],
            ["2026-12-21", "3hump_ei", 79.2, "mzv", 44.0]])
        err = [l for l in L if l.startswith("RESPOND TYPE=error")
               and "Shaper trend: Y" in l]
        self.assertEqual(err, [
            'RESPOND TYPE=error MSG="Shaper trend: Y 52.0 -> 44.0 Hz '
            '(-15.4 %) since 2026-10-01: check the belt tension '
            '(BELTS_SHAPER_CALIBRATION)"'])
        self.assertFalse(any("Shaper trend: X" in l for l in L))  # X: 2.1 %
        self.assertFalse(any(l.startswith("_NOTIFY") for l in L))

    def test_trend_notify_when_defined(self):
        hist = [["2026-10-01", "3hump_ei", 77.6, "mzv", 52.0]]
        L = lines(TREND, self.trend_printer(hist, NOTIFY))
        n = [l for l in L if l.startswith("_NOTIFY LEVEL=warn")]
        self.assertEqual(len(n), 1)
        self.assertIn("Shaper trend: Y", n[0])

    def test_trend_seeds_empty(self):
        for hist in ([], "garbage", {"a": 1}, None):
            with self.subTest(hist=hist):
                p = self.trend_printer(hist)
                if hist is None:
                    p["save_variables"]["variables"].pop("shaper_history")
                L = lines(TREND, p)
                self.assertEqual(self.saved(L), [
                    ["2026-12-21", "3hump_ei", 79.2, "mzv", 44.0]])
                self.assertFalse(any(l.startswith("RESPOND") for l in L))

    def test_trend_unchanged_writes_nothing(self):
        hist = [["2026-10-01", "3hump_ei", 79.2, "mzv", 44.04]]
        self.assertEqual(lines(TREND, self.trend_printer(hist)), [])

    def test_trend_type_change_appends_without_warning(self):
        hist = [["2026-10-01", "ei", 79.2, "mzv", 44.0]]
        L = lines(TREND, self.trend_printer(hist))
        self.assertEqual(len(self.saved(L)), 2)
        self.assertFalse(any(l.startswith("RESPOND") for l in L))

    def test_trend_small_shift_appends_without_warning(self):
        hist = [["2026-10-01", "3hump_ei", 79.2, "mzv", 43.0]]   # 2.3 %
        L = lines(TREND, self.trend_printer(hist))
        self.assertEqual(len(self.saved(L)), 2)
        self.assertFalse(any(l.startswith("RESPOND") for l in L))

    def test_trend_caps_at_20(self):
        hist = [["2026-01-%02d" % (i + 1), "3hump_ei", 79.2, "mzv", 40.0 + i * 0.1]
                for i in range(20)]
        L = lines(TREND, self.trend_printer(hist))
        new = self.saved(L)
        self.assertEqual(len(new), 20)
        self.assertEqual(new[0], hist[1])
        self.assertEqual(new[-1], ["2026-12-21", "3hump_ei", 79.2, "mzv", 44.0])

    def test_trend_without_start_report_date_empty(self):
        p = self.trend_printer([])
        del p["start_report"]
        L = lines(TREND, p)
        self.assertEqual(self.saved(L), [["", "3hump_ei", 79.2, "mzv", 44.0]])

    def test_trend_without_shaper_section(self):
        p = make_printer(cfg, {"save_variables": {"variables": {
            "shaper_history": []}}})
        p["configfile"]["settings"].pop("input_shaper", None)
        self.assertEqual(lines(TREND, p), [])


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class HeaterCalTests(unittest.TestCase):
    """C3: the forced MPC + bed PID start from a cold hotend and bed."""
    AFTER = "gcode_macro _SAF_START_PRINT_AFTER_G28"

    def due(self, chamber=22.0, extra=None):
        # heater due (600 h, last at 0), shaper not due; hot after a print
        p = make_printer(cfg, {
            "save_variables": {"variables": {
                "print_hours": 600.0, "cal_heater_hours": 0.0,
                "cal_shaper_hours": 590.0, "cal_twist_hours": 590.0}},
            "extruder": {"temperature": 220.0, "target": 0.0},
            "heater_bed": {"temperature": 100.0, "target": 60.0},
            "temperature_sensor chamber_temp": {"temperature": chamber},
            "gcode_macro _START_END_PARAMS": {"start_preheat_nozzle_temp": 150},
            "gcode_macro _LOAD_CELL_TOUCH_Z": {"touch_temp": 150}})
        return merged(p, extra or {})

    STEP = "gcode_macro _CALIB_COOL_STEP"
    RUN = "gcode_macro _CALIB_HEATER_RUN"

    def test_heater_cal_cold_order(self):
        L = lines(self.AFTER, self.due(), {"BED_TEMP": "60"})
        order = ["M140 S0", "M104 S0", "G90", "G0 Z50", "M106 S255",
                 "SET_GCODE_VARIABLE MACRO=_CALIB_COOL_STEP VARIABLE=floor VALUE=40",
                 "SET_GCODE_VARIABLE MACRO=_CALIB_COOL_STEP VARIABLE=done VALUE=False",
                 "_CALIB_COOL_STEP N=1", "_CALIB_COOL_STEP N=120", "M107",
                 "_CALIB_HEATER_RUN HOURS=600.0 PID_TARGET=60",
                 "M140 S60", "M104 S150"]
        idx = [index_of(L, s) for s in order]
        self.assertNotIn(-1, idx, L)
        self.assertEqual(idx, sorted(idx), L)
        self.assertIn("G0 Z50 F%s" % make_printer(cfg)[
            "gcode_macro _TRAVEL"]["z"], L)
        # the calibration itself runs in its own macro, after the wait
        for s in ("TEMPERATURE_WAIT", "MPC_CALIBRATE", "PID_CALIBRATE",
                  "_CALIB_MARK_PENDING"):
            self.assertEqual(index_of(L, s), -1, s)
        resp = L[index_of(L, "RESPOND")]
        self.assertIn("about 25 minutes plus the cool-down", resp)
        self.assertIn("at most 20 min", resp)
        self.assertNotIn(";", resp)

    def test_heater_cal_wait_limited_20_min(self):
        L = lines(self.AFTER, self.due(), {"BED_TEMP": "60"})
        steps = [l for l in L if l.startswith("_CALIB_COOL_STEP")]
        st = make_printer(cfg)[self.STEP]
        self.assertEqual(st["max_minutes"], 20)
        self.assertEqual(len(steps) * st["step_seconds"], 20 * 60)
        self.assertEqual(steps, ["_CALIB_COOL_STEP N=%d" % (i + 1)
                                 for i in range(len(steps))])
        # one step waits step_seconds at most
        hot = self.due(extra={self.STEP: {"floor": 40, "done": False}})
        self.assertIn("G4 P%d" % (st["step_seconds"] * 1000),
                      lines(self.STEP, hot, {"N": "1"}))

    def test_heater_cal_waits_cold_floor_40(self):
        for chamber, floor in ((35.0, 45), (10.0, 40), (30.0, 40),
                               (30.6, 40), (31.5, 41)):
            with self.subTest(chamber=chamber):
                L = lines(self.AFTER, self.due(chamber), {"BED_TEMP": "60"})
                sets = [l for l in L if l.startswith(
                    "SET_GCODE_VARIABLE MACRO=_CALIB_COOL_STEP VARIABLE=floor")]
                self.assertEqual(len(sets), 1, L)
                self.assertEqual(literal_of(sets[0]), floor)
                self.assertGreaterEqual(literal_of(sets[0]), 40)

    def test_cool_step_hot_waits(self):
        p = self.due(extra={self.STEP: {"floor": 40, "done": False}})
        L = lines(self.STEP, p, {"N": "1"})
        self.assertEqual(L, ["G4 P10000"])

    def test_cool_step_cold_marks_done(self):
        for e, b in ((40.0, 40.0), (25.0, 39.0)):
            with self.subTest(e=e, b=b):
                p = self.due(extra={
                    self.STEP: {"floor": 40, "done": False},
                    "extruder": {"temperature": e},
                    "heater_bed": {"temperature": b}})
                self.assertEqual(lines(self.STEP, p, {"N": "7"}), [
                    "SET_GCODE_VARIABLE MACRO=_CALIB_COOL_STEP "
                    "VARIABLE=done VALUE=True"])

    def test_cool_step_one_still_hot_waits(self):
        p = self.due(extra={self.STEP: {"floor": 40, "done": False},
                            "extruder": {"temperature": 30.0},
                            "heater_bed": {"temperature": 41.0}})
        self.assertEqual(lines(self.STEP, p, {"N": "2"}), ["G4 P10000"])

    def test_cool_step_done_is_noop(self):
        p = self.due(extra={self.STEP: {"floor": 40, "done": True}})
        self.assertEqual(lines(self.STEP, p, {"N": "5"}), [])

    def test_cool_step_reports_every_5_min(self):
        p = self.due(extra={self.STEP: {"floor": 40, "done": False}})
        L = lines(self.STEP, p, {"N": "30"})
        self.assertEqual(len(L), 2, L)
        self.assertTrue(L[0].startswith("RESPOND"), L)
        self.assertIn("5 min", L[0])
        self.assertNotIn(";", L[0])
        self.assertEqual(L[1], "G4 P10000")

    def test_heater_run_after_cooling(self):
        p = self.due(extra={self.STEP: {"floor": 40, "done": True}})
        L = lines(self.RUN, p, {"HOURS": "600.0", "PID_TARGET": "60.0"})
        self.assertEqual(L, [
            "MPC_CALIBRATE HEATER=extruder FAN_BREAKPOINTS=7 USE_DELTA=1",
            "PID_CALIBRATE HEATER=heater_bed TARGET=60.0",
            "_CALIB_MARK_PENDING KIND=heater HOURS=600.0"])

    def test_heater_run_cold_at_last_check(self):
        # the last step's wait ran out, but the final reading is cold
        p = self.due(extra={self.STEP: {"floor": 40, "done": False},
                            "extruder": {"temperature": 39.0},
                            "heater_bed": {"temperature": 40.0}})
        L = lines(self.RUN, p, {"HOURS": "600.0", "PID_TARGET": "80"})
        self.assertGreaterEqual(index_of(L, "MPC_CALIBRATE"), 0, L)
        self.assertGreaterEqual(index_of(L, "_CALIB_MARK_PENDING"), 0, L)

    def test_heater_run_timeout_skips_and_stays_due(self):
        p = self.due(extra={self.STEP: {"floor": 45, "done": False},
                            "extruder": {"temperature": 44.0},
                            "heater_bed": {"temperature": 52.0}})
        L = lines(self.RUN, p, {"HOURS": "600.0", "PID_TARGET": "60.0"})
        self.assertEqual(len(L), 1, L)
        self.assertTrue(L[0].startswith("RESPOND"), L)
        for s in ("20 min", "45C", "skipped", "later print"):
            self.assertIn(s, L[0])
        self.assertNotIn(";", L[0])
        for s in ("MPC_CALIBRATE", "PID_CALIBRATE", "_CALIB_MARK_PENDING",
                  "SAVE_VARIABLE", "SET_GCODE_VARIABLE", "action_raise"):
            self.assertEqual(index_of(L, s), -1, s)
        # nothing was marked, so the next start finds it due again
        L2 = lines(self.AFTER, self.due(), {"BED_TEMP": "60"})
        self.assertGreaterEqual(index_of(L2, "_CALIB_HEATER_RUN"), 0)

    def test_heater_cal_bed_target_default_80(self):
        p = self.due(extra={"heater_bed": {"target": 0.0}})
        L = lines(self.AFTER, p)
        i = index_of(L, "_CALIB_HEATER_RUN")
        self.assertGreaterEqual(i, 0, L)
        self.assertTrue(L[i].endswith("PID_TARGET=80"), L[i])
        self.assertIn("M140 S0.0", L[i:])

    def test_heater_cal_dry_run(self):
        L = lines(self.AFTER, self.due(), {"BED_TEMP": "60", "DRY_RUN": "1"})
        self.assertEqual(len(L), 1, L)
        self.assertTrue(L[0].startswith("RESPOND"))
        self.assertIn("MPC + bed PID due", L[0])

    def test_not_due_no_cooling(self):
        p = self.due(extra={"save_variables": {"variables": {
            "cal_heater_hours": 590.0}}})
        L = lines(self.AFTER, p, {"BED_TEMP": "60"})
        for s in ("M140", "M104", "G0 Z50", "M106", "_CALIB_COOL_STEP",
                  "_CALIB_HEATER_RUN", "MPC_CALIBRATE"):
            self.assertEqual(index_of(L, s), -1, s)


if __name__ == "__main__":
    unittest.main()
