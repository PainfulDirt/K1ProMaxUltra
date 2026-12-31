"""W2 integration in tuning.cfg (Task 15): [bed_screw_watch], [hotend_guard], the
bed tilt record after the mesh, bed screws and nozzle hours in
MAINTENANCE_STATUS, twist ON_FAIL=report, the keep_out comment and
NOZZLE_HOURS_ADD at the end of a print. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_w2_integration.py'
"""
import configparser
import unittest

from tests.jinja_render import (CFG_FILES, HAVE_JINJA, ROOT, index_of,
                                load_cfg, make_printer, render)
from tests.klippy_stub import FakeConfig, FakePrinter
from tests.test_plugins_fakes import (FakeBedMesh, FakeGCmd, ScriptedGCode,
                                      load)

cfg = load_cfg(*CFG_FILES)
TUNING = (ROOT / "tuning.cfg").read_text(encoding="utf-8")
MESH = "gcode_macro _START_PRINT_BED_MESH"
MAINT = "gcode_macro MAINTENANCE_STATUS"
END = "gcode_macro _CALIB_END_OF_PRINT"
TWIST = "gcode_macro _CALIB_TWIST_IF_DUE"


def tuning():
    t = configparser.RawConfigParser(strict=False,
                                     inline_comment_prefixes=(';', '#'))
    t.read_string(TUNING)
    return t


def section(name):
    t = tuning()
    return dict((o, t.get(name, o)) for o in t.options(name))


def lines(sec, printer, params=None):
    return render(cfg, sec, printer, params).lines


class SectionTests(unittest.TestCase):
    def test_bed_screw_watch_values(self):
        self.assertEqual(section("bed_screw_watch"), {
            "screw1": "19, 23", "screw1_name": "front left",
            "screw2": "278, 23", "screw2_name": "front right",
            "screw3": "248, 272", "screw3_name": "rear right",
            "screw4": "48, 272", "screw4_name": "rear left",
            "pitch": "0.7", "cw_raises": "False", "deadband": "0.02",
            "advise_above": "0.15", "min_prints": "3", "history": "30",
            "min_span": "120", "max_error": "0.05", "jump": "0.08",
            "touch_passes": "2", "touch_samples": "3",
            "touch_max_diff": "0.02", "touch_z": "3.0", "touch_tol": "0.02"})

    def test_bed_screw_watch_follows_screws_tilt_adjust(self):
        secs = tuning().sections()
        self.assertEqual(secs.index("bed_screw_watch"),
                         secs.index("screws_tilt_adjust") + 1)
        self.assertEqual(secs[secs.index("bed_screw_watch") + 1],
                         "gcode_macro PROBE_DOWN")

    def test_bed_screw_watch_same_screws_as_screws_tilt_adjust(self):
        bs, sta = section("bed_screw_watch"), section("screws_tilt_adjust")
        for i in range(1, 5):
            self.assertEqual(bs["screw%d" % i], sta["screw%d" % i])

    def test_hotend_guard_values_and_last(self):
        self.assertEqual(section("hotend_guard"), {
            "min_rpm": "4000", "bad_readings": "3", "poll_interval": "5.0",
            "nozzle_mcu_temp_max": "80", "mcu_temp_max": "80"})
        # right after [start_report]; W6's notification macros follow it
        secs = tuning().sections()
        i = secs.index("hotend_guard")
        self.assertEqual(secs[i - 1], "start_report")
        self.assertEqual(secs[i + 1:], [
            "gcode_macro _NOTIFY", "gcode_macro NOTIFY_ENABLE",
            "gcode_macro NOTIFY_TEST", "gcode_macro SET_ACTIVE_SPOOL",
            "gcode_macro CLEAR_ACTIVE_SPOOL"])

    def test_no_plugin_override(self):
        # the plugins have no stock module's name (bed_screw_watch, not
        # bed_screws), so Kalico needs no allow_plugin_override
        self.assertNotIn("allow_plugin_override", section("danger_options"))
        self.assertNotIn("allow_plugin_override", TUNING)
        self.assertNotIn("bed_screws]", TUNING)
        self.assertNotIn('printer["bed_screws"]', TUNING)

    def test_keep_out_comment(self):
        self.assertNotIn("# Every G-code move into or through a zone is "
                         "refused before anything moves.\n", TUNING)
        self.assertIn(
            "# Every G-code move into, through or along the edge of a zone"
            " is refused before anything\n"
            "# moves (zones are closed); a move that starts inside a zone"
            " may leave it towards the\n"
            "# front. Not checked: homing, FORCE_MOVE and Kalico's probe"
            " helpers (SCREWS_TILT_CALCULATE,\n"
            "# BED_MESH_CALIBRATE); our plugins check their own moves"
            " (keep_out check_segment).\n[keep_out]\n", TUNING)


class PluginLoadTests(unittest.TestCase):
    """Each plugin loads with the exact section from tuning.cfg and reads
    every option in it (Kalico error_on_unused_config_options)."""

    def everything(self):
        t = tuning()
        return dict((s, dict((o, t.get(s, o)) for o in t.options(s)))
                    for s in t.sections())

    def load(self, name):
        config = FakeConfig(section(name), FakePrinter(), name=name,
                            sections=self.everything())
        obj = load(name).load_config(config)
        self.assertEqual(config.get_unread_options(), set())
        return obj

    def test_bed_screw_watch_loads(self):
        bs = self.load("bed_screw_watch")
        self.assertEqual(bs.names, ["front left", "front right",
                                    "rear right", "rear left"])
        self.assertEqual([tuple(s) for s in bs.screws],
                         [(19.0, 23.0), (278.0, 23.0), (248.0, 272.0),
                          (48.0, 272.0)])
        self.assertEqual((bs.pitch, bs.cw_raises, bs.advise_above,
                          bs.touch_z), (0.7, False, 0.15, 3.0))
        self.assertIsNone(bs.z_screws)

    def test_hotend_guard_loads(self):
        hg = self.load("hotend_guard")
        self.assertEqual((hg.min_rpm, hg.bad_readings, hg.poll_interval),
                         (4000.0, 3, 5.0))
        self.assertEqual(hg.limits, {"nozzle_mcu_temp": 80.0,
                                     "mcu_temp": 80.0})


class BrokenMesh(FakeBedMesh):
    def get_mesh(self):
        raise RuntimeError("mesh gone")


class RecordNeverRaisesTest(unittest.TestCase):
    def test_record_with_broken_mesh_only_reports(self):
        # BED_SCREWS_RECORD runs inside START_PRINT: it must never abort it
        gcode = ScriptedGCode()
        printer = FakePrinter(gcode=gcode)
        printer.add_object("bed_mesh", BrokenMesh())
        config = FakeConfig(section("bed_screw_watch"), printer, name="bed_screw_watch",
                            sections={})
        load("bed_screw_watch").load_config(config)
        printer.send_event("klippy:ready")
        gcode.commands["BED_SCREWS_RECORD"](FakeGCmd({}, gcode))
        self.assertTrue(any("not recorded" in r for r in gcode.responses),
                        gcode.responses)


def mesh_printer(lidar=0.0, bed_screw_watch=True):
    over = {
        "output_pin LiDAR_Mesh": {"value": lidar},
        "gcode_macro _START_END_PARAMS": {
            "full_bed_mesh_above_percentage_full": 0},
        "gcode_macro LIDAR_MESH": {"print_level": 1},
        "start_report": {}}
    if bed_screw_watch:
        over["bed_screw_watch"] = {"advice": ""}
    return make_printer(cfg, over)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class MeshRecordTests(unittest.TestCase):
    def test_record_after_probe_mesh(self):
        L = lines(MESH, mesh_printer())
        i = index_of(L, "BED_SCREWS_RECORD")
        self.assertGreater(i, index_of(L, "START_REPORT STEP=mesh"), L)
        self.assertLess(i, index_of(L, "_SAF_START_PRINT_AFTER_BED_MESH"), L)
        self.assertEqual(L[i], "BED_SCREWS_RECORD")

    def test_record_after_lidar_mesh(self):
        L = lines(MESH, mesh_printer(lidar=1.0))
        i = index_of(L, "BED_SCREWS_RECORD")
        self.assertGreater(i, index_of(L, "LIDAR_BED_MESH"), L)
        self.assertLess(i, index_of(L, "_SAF_START_PRINT_AFTER_BED_MESH"), L)

    def test_no_record_without_plugin(self):
        L = lines(MESH, mesh_printer(bed_screw_watch=False))
        self.assertEqual(index_of(L, "BED_SCREWS_RECORD"), -1, L)
        self.assertGreaterEqual(index_of(L, "BED_MESH_CALIBRATE"), 0, L)

    def test_no_record_for_loaded_profile(self):
        L = lines(MESH, mesh_printer(), {"BED_MESH_PROFILE": "default"})
        self.assertEqual(index_of(L, "BED_SCREWS_RECORD"), -1, L)


ADVICE = "turn rear left 1/4 turn CW (0.18 mm)"


def maint_printer(advice="", hours=None):
    over = {"save_variables": {"variables": {
        "print_hours": 10.0, "maint_hours": {
            "belts": 10.0, "rods": 10.0, "pei": 10.0,
            "phase": 10.0},
        "cal_shaper_hours": 10.0, "cal_twist_hours": 10.0,
        "cal_heater_hours": 10.0}},
        "bed_screw_watch": {"advice": advice}}
    if hours is not None:
        over["filament_store"] = {"nozzle_hours": hours}
    return make_printer(cfg, over)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class MaintenanceTests(unittest.TestCase):
    def test_nothing_due(self):
        L = lines(MAINT, maint_printer(), {"DUE_ONLY": "1"})
        self.assertEqual(L, [])
        L = lines(MAINT, maint_printer(), {"REPORT": "1"})
        self.assertEqual(L, ['START_REPORT STEP=maintenance DUE=""'])

    def test_advice_in_full_listing(self):
        L = lines(MAINT, maint_printer(ADVICE))
        self.assertIn('RESPOND TYPE=command MSG="  Bed screws: %s"' % ADVICE,
                      L)

    def test_advice_due_only(self):
        L = lines(MAINT, maint_printer(ADVICE), {"DUE_ONLY": "1"})
        self.assertEqual(L, ['RESPOND TYPE=command MSG="Maintenance due: '
                             'Bed screws: %s"' % ADVICE])

    def test_advice_in_report(self):
        L = lines(MAINT, maint_printer(ADVICE),
                  {"DUE_ONLY": "1", "REPORT": "1"})
        self.assertEqual(L, ['START_REPORT STEP=maintenance '
                             'DUE="Bed screws"'])

    def test_nozzle_hours_in_full_listing_only(self):
        hours = {"0.4": 190.4, "0.6": 2.5}
        L = lines(MAINT, maint_printer(hours=hours))
        self.assertEqual(L[-1], 'RESPOND TYPE=command MSG="  Print hours per '
                                'nozzle: 0.4 mm: 190.4 h, 0.6 mm: 2.5 h"')
        self.assertEqual(lines(MAINT, maint_printer(hours=hours),
                               {"DUE_ONLY": "1"}), [])
        L = lines(MAINT, maint_printer(hours={}))
        self.assertFalse(any("per nozzle" in l for l in L), L)

    def test_without_plugins(self):
        p = maint_printer()
        del p["bed_screw_watch"]
        L = lines(MAINT, p)
        self.assertFalse(any("Bed screws" in l or "per nozzle" in l
                             for l in L), L)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class TwistTests(unittest.TestCase):
    def test_twist_reports_instead_of_failing(self):
        p = make_printer(cfg, {
            "save_variables": {"variables": {
                "print_hours": 400.0, "cal_twist_hours": 0.0}},
            "gcode_macro _LOAD_CELL_TOUCH_Z": {"touch_temp": 150}})
        L = lines(TWIST, p)
        self.assertIn("AXIS_TWIST_TOUCH_CALIBRATE ON_FAIL=report", L)


def end_printer(state="printing", duration=1800.0, store=True):
    over = {"print_stats": {"state": state, "print_duration": duration},
            "save_variables": {"variables": {"print_hours": 10.0}}}
    if store:
        over["filament_store"] = {"nozzle_hours": {}}
    return make_printer(cfg, over)


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class NozzleHoursTests(unittest.TestCase):
    def test_hours_added_after_print_hours(self):
        L = lines(END, end_printer())
        i = index_of(L, "NOZZLE_HOURS_ADD")
        self.assertEqual(L[i], "NOZZLE_HOURS_ADD HOURS=0.5000")
        self.assertEqual(i, index_of(
            L, "SAVE_VARIABLE VARIABLE=print_hours VALUE=10.500") + 1)

    def test_no_hours_when_not_printing_or_no_plugin(self):
        for p in (end_printer(state="standby"), end_printer(duration=0.0),
                  end_printer(store=False)):
            self.assertEqual(index_of(lines(END, p), "NOZZLE_HOURS_ADD"), -1)


if __name__ == "__main__":
    unittest.main()
