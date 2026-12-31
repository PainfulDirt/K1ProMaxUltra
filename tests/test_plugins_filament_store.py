"""filament_store: nozzle keys, clamps, export, nozzle hours (P14, FG2).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_filament_store.py
"""
import json
import os
import shlex
import shutil
import tempfile
import unittest
from unittest import mock

from tests.klippy_stub import (FakeConfig, FakePrinter, FakeSaveVariables,
                               command_error)
from tests.test_plugins_fakes import (FakeGCmd, FakePrintStats,
                                      FakeStartReport, ScriptedGCode, load)

LIVE = {  # today's variables.cfg values
    "fl_zoffset": {"PLA_@K1_Max_Tuned": 0.0152},
    "lidar_flow": {"PLA_Matte_@K1_Max_Tuned": {
        "f": 0.9615, "dfdh": 0.0, "z": 0.0, "t": "2026-11-08",
        "source": "bands_user"}},
}


class FakePin:
    def __init__(self, value):
        self.value = value

    def get_status(self, eventtime=None):
        return {"value": self.value}


class Rig:
    def __init__(self, variables=None, learn=None, state="standby",
                 filename=""):
        self.mod = load("filament_store")
        self.gcode = ScriptedGCode()
        self.printer = FakePrinter(gcode=self.gcode)
        self.sv = FakeSaveVariables(variables)
        self.printer.add_object("save_variables", self.sv)
        self.printer.add_object("print_stats",
                                FakePrintStats(state, filename))
        if learn is not None:
            self.printer.add_object("output_pin First_Layer_Learn",
                                    FakePin(learn))
        self.report = FakeStartReport()
        self.printer.add_object("start_report", self.report)
        self.fs = self.mod.load_config(
            FakeConfig({}, self.printer, name="filament_store"))
        self.gcode.on("SAVE_VARIABLE", self._save)

    def _save(self, line):
        params = dict(w.split("=", 1) for w in shlex.split(line)[1:])
        self.sv.cmd_SAVE_VARIABLE(FakeGCmd(params, self.gcode))

    def cmd(self, name, **params):
        self.gcode.commands[name](FakeGCmd(params, self.gcode))
        return self.gcode.responses

    def status(self):
        return self.fs.get_status(0.0)


class TestKeys(unittest.TestCase):
    def setUp(self):
        self.mod = load("filament_store")

    def test_split_key(self):
        sk = self.mod.split_key
        self.assertEqual(sk("PLA_@K1_Max_Tuned"), ("PLA_@K1_Max_Tuned", None))
        self.assertEqual(sk("PLA_@K1_Max_Tuned|0.6"),
                         ("PLA_@K1_Max_Tuned", 0.6))
        self.assertEqual(sk("A|B|0.6"), ("A|B", 0.6))
        self.assertEqual(sk("PETG|"), ("PETG|", None))
        self.assertEqual(sk("PETG|nan"), ("PETG|nan", None))
        self.assertEqual(sk("|0.4"), ("|0.4", None))

    def test_nozzle_text(self):
        self.assertEqual(self.mod.nozzle_text(0.4), "0.4")
        self.assertEqual(self.mod.nozzle_text(1), "1.0")
        self.assertEqual(self.mod.NOZZLE_SEP, "|")

    def test_key_appends_saved_nozzle(self):
        r = Rig({"nozzle_diameter": 0.6})
        self.assertEqual(r.fs.key("PLA @K1 Max Tuned"),
                         "PLA_@K1_Max_Tuned|0.6")
        r = Rig({})
        self.assertEqual(r.fs.key("PLA @K1 Max Tuned"),
                         "PLA_@K1_Max_Tuned|0.4")
        self.assertEqual(r.fs.key("", "PETG"), "PETG|0.4")
        self.assertEqual(r.fs.key("", ""), "unknown|0.4")

    def test_key_bad_saved_nozzle(self):
        for bad in ("abc", 0.0, 5.0, None, [0.4]):
            r = Rig({"nozzle_diameter": bad})
            self.assertEqual(r.fs.key("PLA"), "PLA|0.4", bad)

    def test_key_idempotent(self):
        r = Rig({"nozzle_diameter": 0.4})
        self.assertEqual(r.fs.key("PLA|0.6"), "PLA|0.6")
        self.assertEqual(r.fs.key(r.fs.key("PLA @K1 Max Tuned")),
                         "PLA_@K1_Max_Tuned|0.4")

    def test_key_prefers_applied_nozzle(self):
        r = Rig({"nozzle_diameter": 0.4})
        r.cmd("FILAMENT_APPLY", NAME="PLA", NOZZLE="0.6")
        self.assertEqual(r.fs.key("PETG"), "PETG|0.6")
        r.cmd("FILAMENT_APPLY", CLEAR="1")
        self.assertEqual(r.fs.key("PETG"), "PETG|0.4")

    def test_filament_key_unchanged(self):
        # W5's orcaslicer/make_profiles.py mirrors this normalisation
        self.assertEqual(self.mod.filament_key('My "best" PLA'), "My_best_PLA")
        self.assertEqual((self.mod.FLOW_MIN, self.mod.FLOW_MAX), (0.8, 1.2))


class TestResolve(unittest.TestCase):
    def setUp(self):
        self.resolve = load("filament_store").resolve

    def test_resolve_exact(self):
        self.assertEqual(self.resolve({"PLA|0.6": 1, "PLA": 2}, "PLA|0.6", {}),
                         (1, "PLA|0.6", "exact"))

    def test_resolve_legacy_04(self):
        t = {"PLA_@K1_Max_Tuned": 0.0152}
        self.assertEqual(self.resolve(t, "PLA_@K1_Max_Tuned|0.4", {}),
                         (0.0152, "PLA_@K1_Max_Tuned", "legacy"))
        self.assertEqual(self.resolve(t, "PLA_@K1_Max_Tuned|0.6", {}),
                         (None, None, None))

    def test_resolve_new_key_beats_legacy(self):
        t = {"PLA": 1, "PLA|0.4": 2}
        self.assertEqual(self.resolve(t, "PLA|0.4", {}), (2, "PLA|0.4",
                                                           "exact"))

    def test_resolve_version_and_alias(self):
        self.assertEqual(self.resolve({"PLA_Matte|0.4": 1},
                                      "PLA_Matte_v2|0.4", {}),
                         (1, "PLA_Matte|0.4", "version"))
        self.assertEqual(self.resolve({"PLA|0.6": 2}, "Silk|0.6",
                                      {"Silk": "PLA"}),
                         (2, "PLA|0.6", "alias"))
        self.assertEqual(self.resolve({"PLA_Matte_@K1_Max_Tuned": 3},
                                      "PLA_Matte_@K1_Max_Tuned_v2|0.4", {}),
                         (3, "PLA_Matte_@K1_Max_Tuned", "legacy"))
        # an alias to a legacy key, on the 0.4 nozzle only
        self.assertEqual(self.resolve({"PLA": 4}, "Silk|0.4",
                                      {"Silk": "PLA"}),
                         (4, "PLA", "legacy"))
        self.assertEqual(self.resolve({"PLA": 4}, "Silk|0.6",
                                      {"Silk": "PLA"}),
                         (None, None, None))

    def test_resolve_key_without_nozzle_is_04(self):
        self.assertEqual(self.resolve({"PLA|0.4": 5}, "PLA", {}),
                         (5, "PLA|0.4", "exact"))
        self.assertEqual(self.resolve({"PLA": 6}, "PLA", {}),
                         (6, "PLA", "legacy"))

    def test_resolve_bad_tables(self):
        self.assertEqual(self.resolve(None, "PLA|0.4", {}), (None, None, None))
        self.assertEqual(self.resolve({"PLA|0.4": 1}, "PLA|0.4", None),
                         (1, "PLA|0.4", "exact"))


class TestApply(unittest.TestCase):
    def test_apply_nozzle_param(self):
        r = Rig({})
        r.cmd("FILAMENT_APPLY", NAME="PLA", NOZZLE="0.6")
        self.assertEqual(r.fs.cur_key, "PLA|0.6")
        self.assertEqual(r.status()["key"], "PLA|0.6")
        self.assertEqual(r.status()["nozzle"], 0.6)
        self.assertIn(
            "SAVE_VARIABLE VARIABLE=last_filament_name VALUE=\"'PLA|0.6'\"",
            r.gcode.lines)
        self.assertEqual(r.sv.allVariables["last_filament_name"], "PLA|0.6")

    def test_apply_bad_nozzle(self):
        for bad in ("abc", "0.05", "3", "nan"):
            r = Rig({})
            r.cmd("FILAMENT_APPLY", NAME="PLA", NOZZLE=bad)
            self.assertEqual(r.fs.cur_key, "PLA|0.4", bad)
            self.assertIn("!! Filament: NOZZLE=%s not understood, using 0.4"
                          % bad, r.gcode.responses)

    def test_apply_bad_nozzle_uses_saved(self):
        r = Rig({"nozzle_diameter": 0.6})
        r.cmd("FILAMENT_APPLY", NAME="PLA", NOZZLE="abc")
        self.assertEqual(r.fs.cur_key, "PLA|0.6")
        self.assertIn("!! Filament: NOZZLE=abc not understood, using 0.6",
                      r.gcode.responses)

    def test_apply_empty_nozzle_uses_saved(self):
        r = Rig({"nozzle_diameter": 0.6})
        r.cmd("FILAMENT_APPLY", NAME="PLA", NOZZLE="")
        self.assertEqual(r.fs.cur_key, "PLA|0.6")
        r = Rig({})
        r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertEqual(r.fs.cur_key, "PLA|0.4")

    def test_apply_legacy_values_on_04(self):
        r = Rig(dict(LIVE, filament_pa={"PLA_@K1_Max_Tuned": 0.04}), learn=1)
        r.cmd("FILAMENT_APPLY", NAME="PLA @K1 Max Tuned", NOZZLE="0.4")
        self.assertIn("SET_GCODE_OFFSET Z=0.015", r.gcode.lines)
        self.assertIn("SET_PRESSURE_ADVANCE ADVANCE=0.0400 FORCE=1",
                      r.gcode.lines)
        self.assertEqual(r.status()["pa_source"], "PLA_@K1_Max_Tuned")
        r = Rig(dict(LIVE, filament_pa={"PLA_@K1_Max_Tuned": 0.04}), learn=1)
        r.cmd("FILAMENT_APPLY", NAME="PLA @K1 Max Tuned", NOZZLE="0.6")
        self.assertIn("SET_GCODE_OFFSET Z=0.000", r.gcode.lines)
        self.assertEqual(r.gcode.lines_starting("SET_PRESSURE_ADVANCE"), [])

    def test_flow_clamped(self):
        r = Rig({"lidar_flow": {"PLA|0.4": 0.5}})
        r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertIn("M221 S125.0", r.gcode.lines)
        self.assertTrue(any("clamped" in m for m in r.gcode.responses),
                        r.gcode.responses)
        r = Rig({"lidar_flow": {"PLA|0.4": 2.0}})
        r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertIn("M221 S83.3", r.gcode.lines)
        self.assertTrue(any("(clamped from 2.000)" in m
                            for m in r.gcode.responses), r.gcode.responses)

    def test_flow_not_clamped_says_nothing(self):
        r = Rig({"lidar_flow": {"PLA|0.4": 0.96}})
        r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertIn("M221 S104.2", r.gcode.lines)
        self.assertFalse(any("clamped" in m for m in r.gcode.responses))

    def test_flow_unusable(self):
        for bad in (-1.0, 0.0, "abc", float("nan")):
            r = Rig({"lidar_flow": {"PLA|0.4": bad}})
            r.cmd("FILAMENT_APPLY", NAME="PLA")
            self.assertIn("M221 S100.0", r.gcode.lines, bad)

    def test_flow_factor_clamps_numbers(self):
        mod = load("filament_store")
        self.assertEqual(mod.flow_factor(0.5, 0.0), 0.8)
        self.assertEqual(mod.flow_factor(2.0, 0.0), 1.2)
        self.assertEqual(mod.flow_factor({"f": 2.0}, 0.0), 1.2)
        self.assertEqual(mod.flow_factor(0.97, 0.0), 0.97)

    def test_zoffset_clamped(self):
        r = Rig({"fl_zoffset": {"PLA|0.4": 0.5}}, learn=1)
        r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertIn("SET_GCODE_OFFSET Z=0.150", r.gcode.lines)
        self.assertTrue(any("(clamped from +0.500)" in m
                            for m in r.gcode.responses), r.gcode.responses)
        r = Rig({"fl_zoffset": {"PLA|0.4": -0.5}}, learn=1)
        r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertIn("SET_GCODE_OFFSET Z=-0.150", r.gcode.lines)
        self.assertEqual(r.report.steps[-1][1]["z_offset"], -0.15)

    def test_failed_m221_reported(self):
        r = Rig({})

        def fail(line):
            raise command_error("M221 refused")
        r.gcode.on("M221", fail)
        with mock.patch.object(r.mod.logging, "exception"):
            r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertIn("!! Filament: M221 S100.0 failed: M221 refused",
                      r.gcode.responses)
        name, kw = r.report.steps[-1]
        self.assertEqual(name, "filament")
        self.assertEqual(kw["failed"], ["M221 S100.0"])
        # the rest still ran
        self.assertIn("SET_GCODE_OFFSET Z=0.000", r.gcode.lines)

    def test_no_failed_when_all_ran(self):
        r = Rig({})
        r.cmd("FILAMENT_APPLY", NAME="PLA")
        self.assertNotIn("failed", r.report.steps[-1][1])

    def test_lidar_shrink_dataset(self):
        r = Rig({"lidar_shrink": {"PLA|0.4": {"x_pct": 0.2, "y_pct": None,
                                              "date": "2026-12-20"}}})
        v, src, how = r.fs.lookup("lidar_shrink", "PLA|0.4")
        self.assertEqual(src, "PLA|0.4")
        self.assertEqual(r.fs.lookup("lidar_shrink", "PETG|0.4"),
                         (None, None, None))


class TestNozzleGrowth(unittest.TestCase):
    """the first layer's Z for a hotter nozzle (custom/nozzle_growth.py)"""
    GROWTH = {"nozzle_growth": {"k": 0.6, "ref": 220.0, "t": "2026-12-31"}}

    def offset(self, variables, learn=1, **params):
        r = Rig(variables, learn=learn)
        text = "\n".join(r.cmd("FILAMENT_APPLY", NAME="PETG", NOZZLE="0.4",
                               **params))
        self.assertEqual(len(r.gcode.lines_starting("SET_GCODE_OFFSET")), 1)
        z = float(r.gcode.lines_starting("SET_GCODE_OFFSET")[0]
                  .split("Z=")[1])
        self.assertEqual(r.report.steps[-1][1]["z_offset"], z)
        return z, text

    def test_a_hotter_first_layer_is_lifted(self):
        for learn in (0, 1):
            z, text = self.offset(self.GROWTH, learn, TEMP="250")
            self.assertEqual(z, 0.018)
            self.assertIn("+0.018 for 250C", text)

    def test_never_closer_to_the_plate(self):
        for temp in ("190", "220", "0", ""):
            self.assertEqual(self.offset(self.GROWTH, TEMP=temp)[0], 0.0,
                             temp)
        self.assertEqual(self.offset(self.GROWTH)[0], 0.0)

    def test_a_learned_offset_already_has_it(self):
        v = dict(self.GROWTH, fl_zoffset={"PETG|0.4": 0.01})
        self.assertEqual(self.offset(v, 1, TEMP="250")[0], 0.01)
        # Learn off: the learned value isn't used, the growth is
        self.assertEqual(self.offset(v, 0, TEMP="250")[0], 0.018)

    def test_nothing_or_nonsense_saved(self):
        for g in (None, {}, {"k": "x", "ref": 220.0}, {"k": 0.6}, 5,
                  {"k": -3.0, "ref": 220.0}, {"k": 99.0, "ref": 220.0}):
            with self.subTest(g=g):
                self.assertEqual(self.offset({"nozzle_growth": g},
                                             TEMP="250")[0], 0.0)

    def test_at_most_50_um(self):
        g = {"nozzle_growth": {"k": 2.0, "ref": 220.0}}
        self.assertEqual(self.offset(g, TEMP="300")[0], 0.05)


class TestStatusCommands(unittest.TestCase):
    def test_status_lists_nozzles(self):
        r = Rig(dict(LIVE, filament_pa={"PETG|0.6": 0.05}))
        r.cmd("FILAMENT_STATUS")
        out = "\n".join(r.gcode.responses)
        self.assertIn("PLA_@K1_Max_Tuned (0.4, old key): Z offset +0.015", out)
        self.assertIn("PETG (0.6): PA 0.0500", out)

    def test_status_nozzle_filter(self):
        r = Rig(dict(LIVE, filament_pa={"PETG|0.6": 0.05}))
        r.cmd("FILAMENT_STATUS", NOZZLE="0.6")
        out = "\n".join(r.gcode.responses)
        self.assertIn("PETG (0.6)", out)
        self.assertNotIn("PLA_@K1_Max_Tuned", out)

    def test_status_one(self):
        r = Rig({"filament_pa": {"PETG|0.6": 0.05}})
        r.cmd("FILAMENT_STATUS", NAME="PETG", NOZZLE="0.6")
        out = "\n".join(r.gcode.responses)
        self.assertIn("Filament PETG (0.6): START_PRINT would use", out)
        self.assertIn("Pressure advance 0.0500", out)

    def test_alias_strips_nozzle(self):
        r = Rig({})
        r.cmd("FILAMENT_ALIAS", NAME="Silk|0.6", TO="PLA|0.6")
        self.assertEqual(r.sv.allVariables["filament_alias"], {"Silk": "PLA"})


class TestExport(unittest.TestCase):
    def setUp(self):
        self.mod = load("filament_store")

    def test_export_payload(self):
        v = dict(LIVE, filament_pa={"PETG|0.6": 0.05},
                 lidar_shrink={"PETG|0.6": {"pct": 0.2}})
        p = self.mod.export_payload(v, now=0.0)
        self.assertEqual(p["version"], 1)
        self.assertRegex(p["exported"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
        f = p["filaments"]
        self.assertEqual(f["PLA_@K1_Max_Tuned|0.4"]["z_offset"], 0.0152)
        self.assertEqual(f["PLA_Matte_@K1_Max_Tuned|0.4"]["flow"], 0.9615)
        self.assertEqual(f["PETG|0.6"], {"pa": 0.05, "flow": None,
                                         "z_offset": None, "shrink_pct": 0.2})
        self.assertEqual(sorted(f), ["PETG|0.6", "PLA_@K1_Max_Tuned|0.4",
                                     "PLA_Matte_@K1_Max_Tuned|0.4"])

    def test_export_new_key_wins(self):
        v = {"filament_pa": {"PLA": 0.03, "PLA|0.4": 0.05},
             "lidar_flow": {"PLA": 0.95}}
        f = self.mod.export_payload(v)["filaments"]
        self.assertEqual(f, {"PLA|0.4": {"pa": 0.05, "flow": 0.95,
                                         "z_offset": None,
                                         "shrink_pct": None}})

    def test_export_values(self):
        v = {"lidar_flow": {"A|0.4": 2.0, "B|0.4": "x",
                            "C|0.4": {"f": 1.0, "dfdh": 1.0, "z": 0.0}},
             "fl_zoffset": {"C|0.4": 0.05, "D|0.4": 0.5},
             "filament_pa": {"A|0.4": "bad"},
             "lidar_shrink": {"A|0.4": {"x_pct": 0.2, "y_pct": 0.4,
                                        "date": "2026-12-20"},
                              "B|0.4": {"x_pct": 0.3, "y_pct": None},
                              "C|0.4": "?", "D|0.4": 0.1}}
        f = self.mod.export_payload(v)["filaments"]
        self.assertEqual(f["A|0.4"]["flow"], 1.2)
        self.assertIsNone(f["A|0.4"]["pa"])
        self.assertAlmostEqual(f["A|0.4"]["shrink_pct"], 0.3)
        self.assertIsNone(f["B|0.4"]["flow"])
        self.assertEqual(f["B|0.4"]["shrink_pct"], 0.3)
        # corrected to the filament's own Z offset: 1.0 + 1.0 * (0 - 0.05)
        self.assertAlmostEqual(f["C|0.4"]["flow"], 0.95)
        self.assertIsNone(f["C|0.4"]["shrink_pct"])
        self.assertEqual(f["D|0.4"]["z_offset"], 0.15)
        self.assertEqual(f["D|0.4"]["shrink_pct"], 0.1)

    def test_export_ignores_corrupt_tables(self):
        p = self.mod.export_payload({"filament_pa": "oops", "lidar_flow": None})
        self.assertEqual(p["filaments"], {})
        self.assertEqual(self.mod.export_payload(None)["filaments"], {})

    def test_export_writes_atomically(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        r = Rig(dict(LIVE))
        self.assertEqual(r.fs.export_path, self.mod.EXPORT_PATH)
        r.fs.export_path = os.path.join(tmp, "filament_store_export.json")
        r.cmd("FILAMENT_STORE_EXPORT")
        with open(r.fs.export_path) as f:
            data = json.load(f)
        self.assertEqual(data["version"], 1)
        self.assertEqual(len(data["filaments"]), 2)
        self.assertEqual(os.listdir(tmp), ["filament_store_export.json"])
        self.assertTrue(any(r.fs.export_path in m and "2 filament" in m
                            for m in r.gcode.responses), r.gcode.responses)

    def test_export_write_failure_is_command_error(self):
        r = Rig(dict(LIVE))
        r.fs.export_path = "/nonexistent-dir/x/export.json"
        with mock.patch.object(r.mod.logging, "exception"):
            with self.assertRaises(command_error):
                r.cmd("FILAMENT_STORE_EXPORT")


class TestNozzleHours(unittest.TestCase):
    def test_nozzle_hours_add(self):
        r = Rig({"nozzle_diameter": 0.6, "nozzle_hours": {"0.4": 190.4}})
        r.cmd("NOZZLE_HOURS_ADD", HOURS="1.5")
        self.assertIn('SAVE_VARIABLE VARIABLE=nozzle_hours '
                      'VALUE="{\'0.4\':190.4,\'0.6\':1.5}"', r.gcode.lines)
        self.assertEqual(r.status()["nozzle_hours"]["0.6"], 1.5)
        r.cmd("NOZZLE_HOURS_ADD", HOURS="0.25")
        self.assertEqual(r.status()["nozzle_hours"], {"0.4": 190.4,
                                                      "0.6": 1.75})

    def test_nozzle_hours_default_nozzle_and_rounding(self):
        r = Rig({})
        r.cmd("NOZZLE_HOURS_ADD", HOURS="0.33333")
        self.assertEqual(r.sv.allVariables["nozzle_hours"], {"0.4": 0.333})

    def test_nozzle_hours_corrupt_reset(self):
        for bad in ("garbage", [1, 2], 5):
            r = Rig({"nozzle_hours": bad})
            with mock.patch.object(r.mod.logging, "warning"):
                r.cmd("NOZZLE_HOURS_ADD", HOURS="2")
            self.assertEqual(r.sv.allVariables["nozzle_hours"], {"0.4": 2.0},
                             bad)
            self.assertTrue(any("reset" in m for m in r.gcode.responses))

    def test_nozzle_hours_bad_entry_dropped(self):
        r = Rig({"nozzle_hours": {"0.4": "x", "0.6": 3.0}})
        with mock.patch.object(r.mod.logging, "warning"):
            r.cmd("NOZZLE_HOURS_ADD", HOURS="1")
        self.assertEqual(r.sv.allVariables["nozzle_hours"], {"0.4": 1.0,
                                                             "0.6": 3.0})

    def test_nozzle_hours_refused_values(self):
        for bad in ("-1", "101", "abc", "", "nan"):
            r = Rig({"nozzle_hours": {"0.4": 1.0}})
            params = {"HOURS": bad} if bad else {}
            r.cmd("NOZZLE_HOURS_ADD", **params)
            self.assertEqual(r.gcode.lines_starting("SAVE_VARIABLE"), [], bad)
            self.assertEqual(r.sv.allVariables["nozzle_hours"], {"0.4": 1.0})

    def test_nozzle_hours_save_failure_never_raises(self):
        r = Rig({})

        def fail(line):
            raise command_error("disk full")
        r.gcode.handlers = []
        r.gcode.on("SAVE_VARIABLE", fail)
        with mock.patch.object(r.mod.logging, "exception") as lex:
            r.cmd("NOZZLE_HOURS_ADD", HOURS="1")
        self.assertTrue(lex.called)
        self.assertTrue(any("disk full" in m for m in r.gcode.responses))

    def test_status_nozzle_hours_corrupt(self):
        r = Rig({"nozzle_hours": "garbage"})
        self.assertEqual(r.status()["nozzle_hours"], {})
        self.assertEqual(r.status()["nozzle"], 0.4)


if __name__ == "__main__":
    unittest.main()
