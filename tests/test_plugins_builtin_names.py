"""No plugin of ours has the name of a Klipper/Kalico extras module.

Kalico refuses to load a plugin that shadows klippy/extras/<name>.py (unless
[danger_options] allow_plugin_override, which we do not set), and shadowing
would also replace the stock module. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_plugins_builtin_names.py'
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# klippy/extras modules of Klipper/Kalico that a plugin name could plausibly
# collide with (not the full list)
BUILTIN_EXTRAS = frozenset("""
    bed_screws bed_tilt bed_mesh probe screws_tilt_adjust z_tilt
    axis_twist_compensation load_cell temperature_fan filament_switch_sensor
    gcode_macro save_variables idle_timeout pause_resume virtual_sdcard fan
    heater_fan quad_gantry_level z_thermal_adjust skew_correction
    gcode_move print_stats display_status exclude_object
""".split())


def plugins():
    with open(os.path.join(ROOT, "custom", "k1max-boot.sh")) as f:
        for line in f:
            m = re.match(r'^PLUGINS="([^"]*)"', line)
            if m:
                return m.group(1).split()
    raise AssertionError('custom/k1max-boot.sh has no PLUGINS="..." line')


class BuiltinNameTest(unittest.TestCase):
    def test_no_plugin_shadows_an_extras_module(self):
        names = plugins()
        self.assertIn("bed_screw_watch", names)
        listed = [n for n in names
                  if os.path.isfile(os.path.join(ROOT, "custom", n + ".py"))]
        self.assertEqual(listed, names)
        self.assertEqual(sorted(set(names) & BUILTIN_EXTRAS), [])

    def test_old_name_is_gone(self):
        self.assertNotIn("bed_screws", plugins())
        self.assertFalse(os.path.exists(
            os.path.join(ROOT, "custom", "bed_screws.py")))


if __name__ == "__main__":
    unittest.main()
