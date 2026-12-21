"""Cross-plan contract of the Orca presets (W5) with the printer's config (W1)
and filament_store's export (W2, CR-1): every START_PRINT parameter the
presets send is read by tuning.cfg's START_PRINT hooks, quoted strings with
spaces arrive whole, the layer-2 hook exists, and the export round-trips into
make_profiles.parse_export. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_orca_contract.py'
"""
import re
import shlex
import unittest

from tests import klippy_stub
from tests.jinja_render import (CFG_FILES, HAVE_JINJA, ROOT, MacroError,
                                load_cfg, make_printer, render)
from tests.orca_util import mp


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


# Orca's values for the START_PRINT placeholders, as one real 0.6 mm PETG
# print on the textured plate would fill them in (names with spaces and "@")
FILL = {
    "[nozzle_temperature_initial_layer]": "245",
    "[bed_temperature_initial_layer_single]": "80",
    "[overall_chamber_temperature]": "0",
    "{filament_settings_id[initial_tool]}": "PETG Rapid @K1 Max Tuned@0.6",
    "{filament_type[initial_tool]}": "PETG",
    "[initial_layer_print_height]": "0.3",
    "{first_layer_print_min[0]}": "120.5",
    "{first_layer_print_min[1]}": "98.25",
    "{first_layer_print_max[0]}": "180.75",
    "{first_layer_print_max[1]}": "201",
    "[nozzle_diameter]": "0.6",
    "{curr_bed_type}": "Textured PEI Plate",
}

# klippy/gcode.py: an extended command's arguments, cut at ; # *, then
# shlex.split (which removes the double quotes), KEY upper-cased
EXTENDED_RE = re.compile(r'^\s*(?:N[0-9]+\s*)?'
                         r'(?P<cmd>[a-zA-Z_][a-zA-Z0-9_]+)(?:\s+|$)'
                         r'(?P<args>[^#*;]*?)'
                         r'\s*(?:[#*;].*)?$')


def klippy_params(line):
    """(command, params, rawparams) of a G-code line, as Klipper parses it."""
    m = EXTENDED_RE.match(line)
    params = {}
    for arg in shlex.split(m.group("args")):
        key, _, value = arg.partition("=")
        params[key.upper()] = value
    return m.group("cmd").upper(), params, m.group("args")


def start_print_line():
    """The presets' START_PRINT line with Orca's placeholders filled in."""
    lines = [l for l in mp.START_GCODE.split("\n")
             if l.startswith("START_PRINT ")]
    line = lines[0]
    for placeholder, value in FILL.items():
        line = line.replace(placeholder, value)
    return line


# the START_PRINT hooks in tuning.cfg that read the slicer's parameters
# (Pellcorp's START_PRINT hands each of them its own parameters)
HOOKS = ("gcode_macro _SAF_START_PRINT_START",
         "gcode_macro _SAF_START_PRINT_BEFORE_BED_MESH",
         "gcode_macro _SAF_START_PRINT_AFTER_BED_MESH")


class ContractTests(unittest.TestCase):
    def test_every_start_print_param_is_read_by_the_config(self):
        cfg = read("tuning.cfg") + read("start_end.cfg")
        for name in mp.parse_start_print(mp.START_GCODE):
            self.assertRegex(cfg, r"params\.%s\b" % name, name)  # NOZZLE, PLATE: W1

    def test_contract_params_sent(self):
        # the contract table (master plan) plus the ones the user's presets
        # already sent before Wave 2
        sent = mp.parse_start_print(mp.START_GCODE)
        for name in ("EXTRUDER_TEMP", "BED_TEMP", "CHAMBER_TEMP", "PROFILE",
                     "FILAMENT_NAME", "FILAMENT_TYPE", "FIRST_LAYER_HEIGHT",
                     "PRINT_MIN", "PRINT_MAX", "NOZZLE", "PLATE"):
            self.assertIn(name, sent)
        for name in ("PROFILE", "FILAMENT_NAME", "FILAMENT_TYPE", "PLATE"):
            with self.subTest(param=name):
                self.assertRegex(sent[name], r'^"[^"]*"$')

    def test_first_layer_after_macro_exists(self):
        self.assertIn("[gcode_macro _FIRST_LAYER_AFTER]", read("tuning.cfg"))
        self.assertIn("{if layer_num == 1}_FIRST_LAYER_AFTER{endif}",
                      mp.LAYER_GCODE)

    def test_every_placeholder_filled(self):
        line = start_print_line()
        self.assertNotRegex(line, r"[\[\]{}]", line)

    def test_export_roundtrip(self):
        fs = klippy_stub.load_plugin("custom/filament_store.py")
        v = {"filament_pa": {"PETG_Rapid_@K1_Max_Tuned@0.6": 0.052,
                             "PLA_@K1_Max_Tuned": 0.04},
             "lidar_flow": {"PLA_Matte_@K1_Max_Tuned": {
                 "f": 0.9615, "dfdh": 0.0, "z": 0.0, "t": "2026-11-08"}}}
        learned, warnings = mp.parse_export(fs.export_payload(v))
        self.assertEqual(learned["PETG_Rapid_@K1_Max_Tuned@0.6"][0.4]["pa"],
                         0.052)
        self.assertEqual(learned["PLA_@K1_Max_Tuned"][0.4]["pa"], 0.04)  # old key -> 0.4 (CR-2)
        self.assertAlmostEqual(
            learned["PLA_Matte_@K1_Max_Tuned"][0.4]["flow"], 0.9615, places=4)
        self.assertEqual(warnings, [])

    def test_export_roundtrip_nozzle_key(self):
        fs = klippy_stub.load_plugin("custom/filament_store.py")
        v = {"filament_pa": {"PETG_Rapid_@K1_Max_Tuned|0.6": 0.052}}
        learned, warnings = mp.parse_export(fs.export_payload(v))
        self.assertEqual(learned["PETG_Rapid_@K1_Max_Tuned"][0.6]["pa"], 0.052)
        self.assertEqual(warnings, [])


@unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
class StartPrintAcceptsPresetTests(unittest.TestCase):
    """tuning.cfg's START_PRINT hooks, fed the presets' START_PRINT line as
    Klipper parses it: quoted names with spaces arrive whole and are passed
    on quoted, NOZZLE and PLATE are checked, nothing raises."""
    cfg = load_cfg(*CFG_FILES)

    def setUp(self):
        cmd, self.params, self.raw = klippy_params(start_print_line())
        self.assertEqual(cmd, "START_PRINT")

    def printer(self, nozzle=0.6, plate="textured_pei"):
        return make_printer(self.cfg, {
            "save_variables": {"variables": {"nozzle_diameter": nozzle,
                                             "lidar_plate": plate}},
            "start_report": {"soak_memory": None, "today": ""}})

    def render_hooks(self, p):
        out = []
        for hook in HOOKS:
            out.extend(render(self.cfg, hook, p, self.params, self.raw).lines)
        return out

    def test_quoted_values_arrive_whole(self):
        self.assertEqual(self.params["FILAMENT_NAME"],
                         "PETG Rapid @K1 Max Tuned@0.6")
        self.assertEqual(self.params["PLATE"], "Textured PEI Plate")
        self.assertEqual(self.params["PROFILE"], mp.PRESET_DATE)
        self.assertEqual(self.params["NOZZLE"], "0.6")
        self.assertEqual(self.params["PRINT_MIN"], "120.5,98.25")
        self.assertEqual(self.params["PRINT_MAX"], "180.75,201")

    def test_hooks_accept_the_preset_line(self):
        lines = self.render_hooks(self.printer())
        self.assertTrue(lines)
        # no nozzle warning (NOZZLE given and equal), no plate hint (match)
        self.assertFalse([l for l in lines if "no NOZZLE=" in l], lines)
        self.assertFalse([l for l in lines if l.startswith("RESPOND")
                          and "Plate:" in l], lines)

    def test_emitted_lines_keep_names_whole(self):
        # every line the hooks emit parses like Klipper would parse it, and
        # a name with spaces is passed on as one quoted value
        lines = self.render_hooks(self.printer())
        seen = {}
        for line in lines:
            if line.startswith("{") or line.startswith("#"):
                continue
            cmd, params, _ = klippy_params(line)
            for key in ("NAME", "FILAMENT_NAME", "PROFILE", "PLATE",
                        "FILAMENT", "TYPE"):
                if key in params:
                    seen.setdefault((cmd, key), params[key])
        self.assertEqual(seen.get(("FILAMENT_APPLY", "NAME")),
                         "PETG Rapid @K1 Max Tuned@0.6")
        self.assertEqual(seen.get(("FILAMENT_APPLY", "TYPE")), "PETG")
        self.assertEqual(seen.get(("START_REPORT", "PROFILE")),
                         mp.PRESET_DATE)
        self.assertEqual(seen.get(("START_REPORT", "FILAMENT")),
                         "PETG Rapid @K1 Max Tuned@0.6")

    def test_nozzle_mismatch_refused(self):
        with self.assertRaises(MacroError) as cm:
            self.render_hooks(self.printer(nozzle=0.4))
        self.assertIn("0.6 mm nozzle", str(cm.exception))

    def test_plate_mismatch_is_a_hint(self):
        lines = self.render_hooks(self.printer(plate="smooth_pei"))
        hint = [l for l in lines if "Plate:" in l]
        self.assertEqual(len(hint), 1, lines)
        self.assertIn("Textured PEI Plate", hint[0])

    def test_old_line_without_nozzle_and_plate_warns_only(self):
        old = start_print_line()
        old = re.sub(r' NOZZLE=\S+', "", old)
        old = re.sub(r' PLATE="[^"]*"', "", old)
        _, self.params, self.raw = klippy_params(old)
        self.assertNotIn("NOZZLE", self.params)
        lines = self.render_hooks(self.printer(nozzle=0.4))
        self.assertTrue([l for l in lines if "no NOZZLE=" in l], lines)


if __name__ == "__main__":
    unittest.main()
