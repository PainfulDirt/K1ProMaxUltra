"""Render tests of the Klipper Jinja macros (tests/jinja_render.py) and a lint
of every gcode_macro / delayed_gcode template. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_render.py'
"""
import unittest

from tests.jinja_render import (CFG_FILES, ENV, HAVE_JINJA, MacroError,
                                index_of, literal_of, load_cfg, macro_vars,
                                make_printer, merged, render, typed)

cfg = load_cfg(*CFG_FILES)


class TestTemplateLint(unittest.TestCase):
    @unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
    def test_all_templates_parse(self):
        # every gcode_macro/delayed_gcode that HAS a gcode option (option-only
        # merges like _HOMING_PARAMS, _CLIENT_VARIABLE have none) parses, and
        # every variable_* literal-evals -> catches Jinja syntax errors from
        # any Wave 2 edit
        n = 0
        for sec in cfg.sections():
            if (sec.split()[0] in ("gcode_macro", "delayed_gcode")
                    and cfg.has_option(sec, "gcode")):
                with self.subTest(section=sec):
                    ENV.parse(cfg.get(sec, "gcode"))    # no exception
                    macro_vars(cfg, sec)                # no exception
                    n += 1
        self.assertGreater(n, 50)


class TestRender(unittest.TestCase):
    @unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
    def test_render_chamber_soak_steps(self):
        p = make_printer(cfg)       # Chamber_Heat_Soak pin value 1 from cfg
        out = render(cfg, "gcode_macro _CHAMBER_HEAT_SOAK", p, {"TEMP": "45"})
        self.assertEqual(out.lines[0], "M141 S45.0")
        self.assertEqual(sum(l.startswith("_CHAMBER_HEAT_SOAK_STEP N=")
                             for l in out.lines), 30)
        self.assertEqual(out.lines[-1], "_CHAMBER_HEAT_SOAK_REPORT")

    @unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
    def test_render_area_purge_wrapper(self):
        out = render(cfg, "gcode_macro _SAF_LINE_PURGE", make_printer(cfg),
                     {"PRINT_MIN": "10,10", "PRINT_MAX": "50,50"})
        self.assertEqual(
            out.lines,
            ["_AREA_PURGE MODE=purge PRINT_MIN=10,10 PRINT_MAX=50,50"])

    @unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
    def test_raise_error_becomes_macro_error(self):
        p = make_printer(cfg, {"save_variables": {"variables":
                                                  {"filament_loaded": 0}},
                               "start_report": {}})
        with self.assertRaises(MacroError) as cm:
            render(cfg, "gcode_macro _SAF_START_PRINT_START", p)
        self.assertIn("Filament was unloaded", str(cm.exception))

    def test_typed_settings(self):
        s = make_printer(cfg)["configfile"]["settings"]
        self.assertEqual(s["bed_mesh"]["zero_reference_position"],
                         [153.0, 173.3])
        self.assertEqual(s["probe"]["y_offset"], 20.3)


class TestHelpers(unittest.TestCase):
    """The helper's own small pieces, so later tasks can rely on them."""

    def test_typed(self):
        self.assertIs(typed("True"), True)
        self.assertIs(typed("False"), False)
        self.assertEqual(typed("2"), 2.0)
        self.assertEqual(typed("5, 20"), [5.0, 20.0])
        self.assertEqual(typed("virtual_pin:x"), "virtual_pin:x")

    def test_merged_is_deep_and_copies(self):
        p = make_printer(cfg)
        q = merged(p, {"extruder": {"target": 220.0}, "lidar": 5})
        self.assertEqual(q["extruder"]["target"], 220.0)
        self.assertEqual(q["extruder"]["temperature"], 25.0)
        self.assertEqual(q["lidar"], 5)
        self.assertEqual(p["extruder"]["target"], 0.0)

    def test_macro_state_override_counts(self):
        p = make_printer(cfg)
        self.assertEqual(p["gcode_macro _CHAMBER_HEAT_SOAK"]["max_minutes"], 30)
        self.assertEqual(p["output_pin Chamber_Heat_Soak"]["value"], 1.0)

    @unittest.skipUnless(HAVE_JINJA, "jinja2 missing")
    def test_macro_override_used_in_render(self):
        p = make_printer(cfg, {"gcode_macro _CHAMBER_HEAT_SOAK":
                               {"max_minutes": 2}})
        out = render(cfg, "gcode_macro _CHAMBER_HEAT_SOAK", p, {"TEMP": "45"})
        self.assertEqual(sum(l.startswith("_CHAMBER_HEAT_SOAK_STEP N=")
                             for l in out.lines), 2)

    def test_index_of(self):
        lines = ["M141 S45.0", "M106 S0", "M106 S255"]
        self.assertEqual(index_of(lines, "M106"), 1)
        self.assertEqual(index_of(lines, "G28"), -1)

    def test_literal_of(self):
        self.assertEqual(literal_of(
            "SAVE_VARIABLE VARIABLE=cal_pending VALUE=\"{'shaper': 1}\""),
            {"shaper": 1})
        self.assertIs(literal_of(
            "SET_GCODE_VARIABLE MACRO=_X VARIABLE=done VALUE=False"), False)
        self.assertEqual(literal_of(
            "SAVE_VARIABLE VARIABLE=nozzle_diameter VALUE=0.4"), 0.4)


if __name__ == "__main__":
    unittest.main()
