"""Reading the printer's filament_store export into the OrcaSlicer presets
(FG19). Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_orca_*.py'

The export format is the master plan's contract: {"version": 1, "exported":
"<ISO date>", "filaments": {"<store key>|<nozzle %.1f>": {"pa", "flow",
"z_offset", "shrink_pct"}}}; old keys without "|" mean the 0.4 nozzle.
"""
import contextlib
import io
import os
import shutil
import tempfile
import unittest

from tests import klippy_stub
from tests.orca_util import ROOT, filaments, mp, preset

BASE = mp.load_base()
PLAIN = mp.build_profiles(BASE, None)

KEY = "PETG_Rapid_@K1_Max_Tuned"


def export(filaments, **extra):
    d = {"version": 1, "exported": "2026-12-20T18:00:00", "filaments": filaments}
    d.update(extra)
    return d


class TestKeys(unittest.TestCase):
    def test_split_key_new(self):
        self.assertEqual(mp.split_key("PLA_@K1_Max_Tuned|0.4"), ("PLA_@K1_Max_Tuned", 0.4))

    def test_split_key_old_with_at_in_name(self):
        self.assertEqual(mp.split_key("PLA_@K1_Max_Tuned"), ("PLA_@K1_Max_Tuned", 0.4))

    def test_split_key_formats(self):
        self.assertEqual(mp.split_key("PETG|1"), ("PETG", 1.0))
        self.assertEqual(mp.split_key("PETG|1.0"), ("PETG", 1.0))
        self.assertEqual(mp.split_key("PETG|0.40"), ("PETG", 0.4))
        self.assertEqual(mp.split_key("PETG|"), ("PETG|", 0.4))
        self.assertEqual(mp.split_key("PETG|nan"), ("PETG|nan", 0.4))
        self.assertEqual(mp.split_key("PETG|inf"), ("PETG|inf", 0.4))
        self.assertEqual(mp.split_key("A|B|0.6"), ("A|B", 0.6))
        self.assertEqual(mp.split_key("PLA_@K1_Max_Tuned@0.6"), ("PLA_@K1_Max_Tuned@0.6", 0.4))

    def test_store_key_matches_printer(self):
        fs = klippy_stub.load_plugin(os.path.join(ROOT, "custom/filament_store.py"))
        for mat in mp.MATERIALS:
            n = f"{mat} @{mp.BRAND}"
            self.assertEqual(mp.store_key(n), fs.filament_key(n))
        for n in ('My "best" PLA', "Bob's PETG", "PLA+ Lithophane @K1 Max Tuned"):
            self.assertEqual(mp.store_key(n), fs.filament_key(n))

    def test_ranges_mirror_the_printer(self):
        self.assertEqual(mp.PA_RANGE, (0.0, 0.2))
        self.assertEqual(mp.FLOW_RANGE, (0.8, 1.2))
        fs = klippy_stub.load_plugin(os.path.join(ROOT, "custom/filament_store.py"))
        self.assertEqual(mp.FLOW_RANGE, (fs.FLOW_MIN, fs.FLOW_MAX))


class TestParseExport(unittest.TestCase):
    def test_parse_valid(self):
        l, w = mp.parse_export(export({KEY + "|0.6": {"pa": 0.052, "flow": 0.97,
                                                      "z_offset": 0.01, "shrink_pct": None}}))
        self.assertEqual(l, {KEY: {0.6: {"pa": 0.052, "flow": 0.97}}})
        self.assertEqual(w, [])

    def test_parse_old_key_is_0_4(self):
        l, w = mp.parse_export(export({"PLA_@K1_Max_Tuned": {"pa": 0.04, "flow": None}}))
        self.assertEqual(l, {"PLA_@K1_Max_Tuned": {0.4: {"pa": 0.04, "flow": None}}})
        self.assertEqual(w, [])

    def test_parse_int_values_and_snapped_nozzle(self):
        l, w = mp.parse_export(export({"X|1": {"pa": 0, "flow": 1}, "X|0.205": {"pa": 0.02}}))
        self.assertEqual(l, {"X": {1.0: {"pa": 0.0, "flow": 1.0}, 0.2: {"pa": 0.02, "flow": None}}})
        self.assertEqual(w, [])

    def test_parse_keeps_the_export_date(self):
        l, w = mp.parse_export(export({}))
        self.assertEqual(l, {})
        self.assertEqual(l.exported, "2026-12-20T18:00:00")
        self.assertEqual(w, [])
        l, w = mp.parse_export(export({}, exported=None))
        self.assertEqual((l.exported, w), ("", []))
        for bad in (5, "x" * 80, "2026-12-20\nPA 0.9", "2026-12-20\n", "<b>"):
            l, w = mp.parse_export(export({}, exported=bad))
            self.assertEqual(l.exported, "", bad)
            self.assertEqual(len(w), 1, bad)

    def test_parse_rejects_wrong_format(self):
        for bad in ({"version": 2, "filaments": {}}, [], None, "x",
                    {"filaments": {}}, {"version": True, "filaments": {}},
                    {"version": "1", "filaments": {}},
                    {"version": 1, "filaments": []}, {"version": 1}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                mp.parse_export(bad)

    def test_parse_drops_bad_values(self):
        bad = {"A|0.4": {"pa": "0.04"}, "B|0.4": {"pa": True}, "C|0.4": {"pa": float("nan")},
               "D|0.4": {"pa": 0.5}, "E|0.4": {"flow": 1.5}, "F|0.4": {"flow": -1},
               "G|0.4": {"pa": -0.01}, "H|0.4": {"flow": float("inf")}, "I|0.4": {"flow": [1]},
               "J|0.4": {"pa": 10 ** 400}, "K|0.4": {"flow": "1.0"}}
        l, w = mp.parse_export(export(bad))
        self.assertEqual(l, {})
        self.assertEqual(len(w), len(bad), w)
        for k in bad:
            self.assertEqual(sum(1 for x in w if x.startswith(k + ":")), 1, (k, w))

    def test_parse_keeps_the_good_half(self):
        l, w = mp.parse_export(export({"A|0.6": {"pa": 0.5, "flow": 0.95}}))
        self.assertEqual(l, {"A": {0.6: {"pa": None, "flow": 0.95}}})
        self.assertEqual(len(w), 1)

    def test_parse_skips_empty_and_odd_entries(self):
        l, w = mp.parse_export(export({"A|0.4": {"pa": None, "flow": None}, "B|0.4": {},
                                       "C|0.4": [0.04], "D|0.4": None}))
        self.assertEqual(l, {})
        self.assertEqual(len(w), 2, w)          # C and D are not objects
        self.assertTrue(any(x.startswith("C|0.4:") for x in w))
        self.assertTrue(any(x.startswith("D|0.4:") for x in w))

    def test_parse_unknown_nozzle(self):
        l, w = mp.parse_export(export({KEY + "|0.5": {"pa": 0.04}, KEY + "|0.4": {"pa": 0.05}}))
        self.assertEqual(l, {KEY: {0.4: {"pa": 0.05, "flow": None}}})
        self.assertEqual(len(w), 1)
        self.assertIn("0.5", w[0])
        self.assertIn(KEY, w[0])

    def test_parse_new_key_wins(self):
        for order in (("X", "X|0.4"), ("X|0.4", "X")):
            data = {"X": {"pa": .04, "flow": 0.9}, "X|0.4": {"pa": .05}}
            l, w = mp.parse_export(export({k: data[k] for k in order}))
            self.assertEqual(l["X"][0.4], {"pa": .05, "flow": None})
            self.assertEqual(len(w), 1, w)


class TestLoadLearned(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def write(self, text):
        p = os.path.join(self.tmp, "filament_store_export.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def test_load_learned_missing_is_none(self):
        self.assertIsNone(mp.load_learned(os.path.join(self.tmp, "nope.json")))
        self.assertEqual(mp.learned_input(os.path.join(self.tmp, "nope.json")), (None, []))

    def test_load_learned_bad_json_raises(self):
        p = self.write("{")
        with self.assertRaises(ValueError) as cm:
            mp.load_learned(p)
        self.assertIn(p, str(cm.exception))

    def test_load_learned_is_unvalidated(self):
        self.assertEqual(mp.load_learned(self.write('{"version": 7}')), {"version": 7})

    def test_learned_input_validates(self):
        with self.assertRaises(ValueError) as cm:
            mp.learned_input(self.write('{"version": 7, "filaments": {}}'))
        self.assertIn("filament_store_export.json", str(cm.exception))
        l, w = mp.learned_input(self.write(
            '{"version": 1, "filaments": {"A|0.6": {"pa": 0.05, "flow": 9}}}'))
        self.assertEqual(l, {"A": {0.6: {"pa": 0.05, "flow": None}}})
        self.assertEqual(len(w), 1)

    def test_default_path(self):
        self.assertEqual(mp.LEARNED_FILE,
                         os.path.join(ROOT, "orcaslicer", "learned", "filament_store_export.json"))



class TestPaGcode(unittest.TestCase):
    def test_pa_gcode_plain(self):
        self.assertEqual(mp.pa_gcode(0.046, {}), "SET_PRESSURE_ADVANCE ADVANCE=0.046")

    def test_pa_gcode_per_nozzle(self):
        self.assertEqual(mp.pa_gcode(0.046, {0.8: 0.03, 0.6: 0.052}),
                         "SET_PRESSURE_ADVANCE ADVANCE={if nozzle_diameter[0]==0.6}0.052"
                         "{elsif nozzle_diameter[0]==0.8}0.03{else}0.046{endif}")

    def test_pa_gcode_skips_the_default(self):
        self.assertEqual(mp.pa_gcode(0.046, {0.6: 0.046, 1.0: 0.02}),
                         "SET_PRESSURE_ADVANCE ADVANCE={if nozzle_diameter[0]==1.0}0.02{else}0.046{endif}")

    def test_fmt_pa(self):
        self.assertEqual(mp.fmt_pa(0.0465), "0.0465")
        self.assertEqual(mp.fmt_pa(0.04), "0.04")
        self.assertEqual(mp.fmt_pa(0.1), "0.1")
        self.assertEqual(mp.fmt_pa(0.0), "0")

    def test_notes_text(self):
        t = mp.notes_text({0.6: {"pa": None, "flow": 0.9615}, 0.4: {"pa": 0.05, "flow": 0.96}},
                          "2026-12-20T18:00:00")
        self.assertEqual(t, "Learned on the printer (filament_store export 2026-12-20T18:00:00):\n"
                            "0.4 nozzle: PA 0.05, flow 0.96 (printer applies M221 S104.2)\n"
                            "0.6 nozzle: flow 0.9615 (printer applies M221 S104.0)")


class TestMerge(unittest.TestCase):
    def test_without_export_one_pa_source(self):
        for rel, d in filaments(PLAIN):
            self.assertEqual(d["enable_pressure_advance"], ["0"], rel)
            g = d["filament_start_gcode"][0]
            self.assertEqual(g.count("SET_PRESSURE_ADVANCE"), 1, rel)
            self.assertTrue(g.endswith("\nSET_PRESSURE_ADVANCE ADVANCE=" + d["pressure_advance"][0]), rel)
            self.assertNotIn("filament_notes", d, rel)
            self.assertEqual(d["filament_flow_ratio"], ["1"], rel)
        d = preset(PLAIN, "PETG Rapid @K1 Max Tuned")
        self.assertEqual(d["pressure_advance"], ["0.046"])

    def test_merge_pa_and_flow(self):
        L = {"PETG_Rapid_@K1_Max_Tuned": {0.4: {"pa": 0.05, "flow": 0.96}, 0.6: {"pa": 0.06, "flow": None}}}
        d = preset(mp.build_profiles(BASE, L), "PETG Rapid @K1 Max Tuned")
        self.assertEqual(d["pressure_advance"], ["0.05"])
        self.assertEqual(d["enable_pressure_advance"], ["0"])
        g = d["filament_start_gcode"][0]
        self.assertTrue(g.endswith(
            "\nSET_PRESSURE_ADVANCE ADVANCE={if nozzle_diameter[0]==0.6}0.06{else}0.05{endif}"))
        self.assertEqual(g.count("SET_PRESSURE_ADVANCE"), 1)
        self.assertEqual(d["filament_flow_ratio"], ["1"])
        self.assertEqual(len(d["filament_notes"]), 1)
        self.assertIn("0.4 nozzle: PA 0.05, flow 0.96 (printer applies M221 S104.2)", d["filament_notes"][0])
        self.assertIn("0.6 nozzle: PA 0.06\n", d["filament_notes"][0] + "\n")

    def test_merge_without_0_4_keeps_the_table_pa(self):
        L = {"PLA_@K1_Max_Tuned": {0.8: {"pa": 0.02, "flow": None}}}
        d = preset(mp.build_profiles(BASE, L), "PLA @K1 Max Tuned")
        self.assertEqual(d["pressure_advance"], ["0.04"])
        self.assertTrue(d["filament_start_gcode"][0].endswith(
            "SET_PRESSURE_ADVANCE ADVANCE={if nozzle_diameter[0]==0.8}0.02{else}0.04{endif}"))

    def test_merge_flow_only(self):
        L = {"PLA_@K1_Max_Tuned": {0.4: {"pa": None, "flow": 1.02}}}
        d = preset(mp.build_profiles(BASE, L), "PLA @K1 Max Tuned")
        self.assertTrue(d["filament_start_gcode"][0].endswith("SET_PRESSURE_ADVANCE ADVANCE=0.04"))
        self.assertEqual(d["filament_flow_ratio"], ["1"])
        self.assertIn("0.4 nozzle: flow 1.02 (printer applies M221 S98.0)", d["filament_notes"][0])

    def test_merge_uses_the_export_date(self):
        l, _ = mp.parse_export({"version": 1, "exported": "2026-12-20T18:00:00",
                                "filaments": {"PLA_@K1_Max_Tuned|0.4": {"pa": 0.035}}})
        d = preset(mp.build_profiles(BASE, l), "PLA @K1 Max Tuned")
        self.assertTrue(d["filament_notes"][0].startswith(
            "Learned on the printer (filament_store export 2026-12-20T18:00:00):\n"))

    def test_merge_leaves_other_presets_alone(self):
        L = {"PETG_Rapid_@K1_Max_Tuned": {0.4: {"pa": 0.05, "flow": 0.96}}}
        merged = mp.build_profiles(BASE, L)
        self.assertEqual(sorted(merged), sorted(PLAIN))
        for rel in PLAIN:
            if rel != "filament/PETG Rapid @K1 Max Tuned.json":
                self.assertEqual(merged[rel], PLAIN[rel], rel)
        self.assertNotEqual(merged["filament/PETG Rapid @K1 Max Tuned.json"],
                            PLAIN["filament/PETG Rapid @K1 Max Tuned.json"])

    def test_unmatched_name_warns(self):
        w = []
        got = mp.build_profiles(BASE, {"PLA+_Lithophane_@K1_Max_Tuned": {0.4: {"pa": 0.03, "flow": None}},
                                       "PLA+_@K1_Max_Tuned": {0.4: {"pa": 0.03, "flow": None}}}, w)
        self.assertEqual(w, ["PLA+_Lithophane_@K1_Max_Tuned: no generated preset, not merged"])
        self.assertEqual(sorted(got), sorted(PLAIN))
        self.assertEqual(preset(got, "PLA+ @K1 Max Tuned")["pressure_advance"], ["0.03"])

    def test_build_does_not_change_the_tables(self):
        before = repr(mp.MATERIALS)
        mp.build_profiles(BASE, {"PLA_@K1_Max_Tuned": {0.4: {"pa": 0.01, "flow": 0.9}}})
        self.assertEqual(repr(mp.MATERIALS), before)


class TestMain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out = os.path.join(self.tmp, "out")
        os.mkdir(self.out)

    def run_main(self, *argv):
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            rc = mp.main(list(argv))
        return rc, o.getvalue(), e.getvalue()

    def learned(self, text):
        p = os.path.join(self.tmp, "export.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def test_main_bad_export_writes_nothing(self):
        for text in ("{", "[]", '{"version": 2, "filaments": {}}'):
            rc, out, err = self.run_main("--learned", self.learned(text), self.out)
            self.assertEqual(rc, 1, text)
            self.assertEqual(os.listdir(self.out), [], text)
            self.assertIn("export.json", err)

    def test_main_merges_and_reports(self):
        p = self.learned('{"version": 1, "exported": "2026-12-20", "filaments": {'
                         '"PETG_Rapid_@K1_Max_Tuned|0.4": {"pa": 0.05, "flow": 0.96},'
                         '"PETG_Rapid_@K1_Max_Tuned|0.6": {"pa": 0.5},'
                         '"Mine|0.4": {"pa": 0.03}}}')
        rc, out, err = self.run_main("--learned", p, self.out)
        self.assertEqual(rc, 0)
        self.assertIn("PETG_Rapid_@K1_Max_Tuned|0.6: pa", err)
        self.assertIn("Mine: no generated preset, not merged", err)
        self.assertIn("learned: 2 values merged into 1 presets", out)
        path = os.path.join(self.out, "filament", "PETG Rapid @K1 Max Tuned.json")
        with open(path, encoding="utf-8") as f:
            self.assertIn("M221 S104.2", f.read())

    def test_main_without_export(self):
        rc, out, err = self.run_main("--learned", os.path.join(self.tmp, "none.json"), self.out)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertIn("learned: 0 values merged into 0 presets", out)


if __name__ == "__main__":
    unittest.main()
