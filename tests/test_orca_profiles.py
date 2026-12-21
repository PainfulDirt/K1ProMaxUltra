"""Content of the generated OrcaSlicer presets. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_orca_*.py'
"""
import re
import unittest

from tests.orca_util import MP_SRC, README, filaments, machines, mp

P = mp.build_profiles(mp.load_base())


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


class TestFilaments(unittest.TestCase):
    def test_flow_ratio_is_one(self):
        for rel, d in filaments(P):
            self.assertEqual(d["filament_flow_ratio"], ["1"], rel)
        self.assertFalse(any("flow" in m for m in mp.MATERIALS.values()))


if __name__ == "__main__":
    unittest.main()
