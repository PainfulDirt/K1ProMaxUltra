"""Content of the generated OrcaSlicer presets. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_orca_*.py'
"""
import re
import unittest

from tests.orca_util import MP_SRC, README, filaments, machines, mp

P = mp.build_profiles(mp.load_base())

# the START_PRINT parameters of the master plan's contract, in this order
CONTRACT = ["EXTRUDER_TEMP", "BED_TEMP", "CHAMBER_TEMP", "PROFILE", "FILAMENT_NAME", "FILAMENT_TYPE",
            "FIRST_LAYER_HEIGHT", "PRINT_MIN", "PRINT_MAX", "NOZZLE", "PLATE"]


class TestMachines(unittest.TestCase):
    def test_print_host_single_constant(self):
        self.assertEqual(mp.PRINT_HOST, "10.0.1.28:7125")
        for rel, d in machines(P):
            self.assertEqual(d["print_host"], mp.PRINT_HOST, rel)
        with open(MP_SRC, encoding="utf-8") as f:
            self.assertEqual(f.read().count("10.0.1."), 1)

    def test_readme_names_the_host(self):
        with open(README, encoding="utf-8") as f:
            t = f.read()
        self.assertIn(mp.PRINT_HOST, t)
        self.assertNotIn("10.0.1.129", t)

    def test_printer_variant_matches_nozzle(self):
        want = {"0.2": "0.2", "0.4": "0.4", "0.6": "0.6", "0.8": "0.8", "1.0": "1.0"}
        seen = set()
        for rel, d in machines(P):
            x = re.match(r"^machine/K1 Max Tuned \((\d\.\d) nozzle\)\.json$", rel).group(1)
            seen.add(x)
            self.assertEqual(d["printer_variant"], want[x], rel)
            self.assertEqual(d["nozzle_diameter"], [mp.fmt(float(x))], rel)
        self.assertEqual(seen, set(want))


class TestStartPrint(unittest.TestCase):
    def test_start_print_has_contract_params(self):
        p = mp.parse_start_print(mp.START_GCODE)
        self.assertEqual(list(p), CONTRACT)
        self.assertEqual(p["EXTRUDER_TEMP"], "[nozzle_temperature_initial_layer]")
        self.assertEqual(p["BED_TEMP"], "[bed_temperature_initial_layer_single]")
        self.assertEqual(p["CHAMBER_TEMP"], "[overall_chamber_temperature]")
        self.assertEqual(p["NOZZLE"], "[nozzle_diameter]")
        self.assertEqual(p["PLATE"], '"{curr_bed_type}"')
        self.assertEqual(p["FILAMENT_NAME"], '"{filament_settings_id[initial_tool]}"')
        self.assertEqual(p["FILAMENT_TYPE"], '"{filament_type[initial_tool]}"')
        self.assertEqual(p["FIRST_LAYER_HEIGHT"], "[initial_layer_print_height]")
        self.assertEqual(p["PRINT_MIN"], "{first_layer_print_min[0]},{first_layer_print_min[1]}")
        self.assertEqual(p["PRINT_MAX"], "{first_layer_print_max[0]},{first_layer_print_max[1]}")
        # quoted like the other string parameters (contract "START_PRINT quoting")
        self.assertRegex(mp.PRESET_DATE, r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(p["PROFILE"], '"%s"' % mp.PRESET_DATE)
        self.assertEqual(dict(p), mp.START_PARAMS)

    def test_start_print_is_one_line_without_comment(self):
        lines = [l for l in mp.START_GCODE.split("\n") if l.startswith("START_PRINT")]
        self.assertEqual(len(lines), 1)
        self.assertNotIn(";", lines[0])

    def test_start_gcode_exact(self):
        self.assertEqual(mp.START_GCODE, (
            "; START_PRINT: chamber heat soak (ABS/ASA), adaptive glass soak, hot Z\n"
            "; re-home, adaptive mesh, nozzle deep clean, true zero touch, line purge\n"
            "SET_PRINT_STATS_INFO TOTAL_LAYER=[total_layer_count]\n"
            "START_PRINT EXTRUDER_TEMP=[nozzle_temperature_initial_layer] BED_TEMP=[bed_temperature_initial_layer_single]"
            ' CHAMBER_TEMP=[overall_chamber_temperature] PROFILE="2026-12-21"'
            ' FILAMENT_NAME="{filament_settings_id[initial_tool]}" FILAMENT_TYPE="{filament_type[initial_tool]}"'
            " FIRST_LAYER_HEIGHT=[initial_layer_print_height]"
            " PRINT_MIN={first_layer_print_min[0]},{first_layer_print_min[1]}"
            " PRINT_MAX={first_layer_print_max[0]},{first_layer_print_max[1]}"
            ' NOZZLE=[nozzle_diameter] PLATE="{curr_bed_type}"\n'
            "M83\n"
            "G92 E0"))

    def test_parse_start_print_quoted_values_with_spaces(self):
        p = mp.parse_start_print('M83\nSTART_PRINT A=1 PLATE="Textured PEI Plate" B=x,y\nG92 E0')
        self.assertEqual(p, {"A": "1", "PLATE": '"Textured PEI Plate"', "B": "x,y"})

    def test_placeholders_balanced(self):
        for g in (mp.START_GCODE, mp.LAYER_GCODE):
            self.assertEqual(g.count("{"), g.count("}"), g)
            self.assertEqual(g.count("["), g.count("]"), g)

    def test_layer_gcode_calls_first_layer_after_at_layer_2(self):
        self.assertTrue(mp.LAYER_GCODE.endswith("{if layer_num == 1}_FIRST_LAYER_AFTER{endif}"))
        self.assertEqual(mp.LAYER_GCODE.count("_FIRST_LAYER_AFTER"), 1)
        self.assertIn("SET_PRINT_STATS_INFO CURRENT_LAYER={layer_num + 1}", mp.LAYER_GCODE)
        self.assertEqual(mp.LAYER_GCODE, ";AFTER_LAYER_CHANGE\n;[layer_z]\nG92 E0\n"
                         "SET_PRINT_STATS_INFO CURRENT_LAYER={layer_num + 1}\n"
                         "{if layer_num == 1}_FIRST_LAYER_AFTER{endif}")

    def test_every_machine_uses_them(self):
        for rel, d in machines(P):
            self.assertEqual(d["machine_start_gcode"], mp.START_GCODE, rel)
            self.assertEqual(d["layer_change_gcode"], mp.LAYER_GCODE, rel)


class TestFilaments(unittest.TestCase):
    def test_flow_ratio_is_one(self):
        for rel, d in filaments(P):
            self.assertEqual(d["filament_flow_ratio"], ["1"], rel)
        self.assertFalse(any("flow" in m for m in mp.MATERIALS.values()))


if __name__ == "__main__":
    unittest.main()
