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
            index_of(L, "_CALIB_MARK_PENDING KIND=shaper HOURS=400"),
            index_of(L, "SHAPER_CALIBRATE"))
        self.assertIn("SAVE_VARIABLE VARIABLE=cal_belts_pending VALUE=1", L)
        self.assertFalse(any("cal_shaper_hours" in l for l in L))
        self.assertFalse(any("cal_pending_save" in l for l in L))
        self.assertEqual(index_of(L, "MPC_CALIBRATE"), -1)

    def test_heater_due_marks_pending(self):
        # heater every 500 h: 600 print hours, last at 0
        p = self.due_printer(extra={"save_variables": {"variables": {
            "print_hours": 600.0, "cal_heater_hours": 0.0,
            "cal_shaper_hours": 590.0}}})
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28", p)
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
        self.assertEqual(index_of(L, "MPC_CALIBRATE"), -1)
        p = merged(p, {"gcode_macro _CALIB_STATE": {"pending": {"heater": 99.0}}})
        L = lines("gcode_macro _SAF_START_PRINT_AFTER_G28", p)
        self.assertGreaterEqual(index_of(L, "MPC_CALIBRATE"), 0)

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


if __name__ == "__main__":
    unittest.main()
