"""Static checks of the repo's Klipper config (FG3, C5, FG25, FG5). configparser
only, no jinja2. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_cfg_static.py'
"""
import configparser
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def read(name):
    """RawConfigParser of a repo .cfg the way Klipper reads it, or None."""
    path = ROOT / name
    if not path.is_file():
        return None
    cfg = configparser.RawConfigParser(strict=False,
                                       inline_comment_prefixes=(';', '#'))
    with open(str(path), encoding="utf-8") as f:
        cfg.read_file(f, str(path))
    return cfg


def floats(text):
    return [float(x) for x in text.split(",")]


tuning = read("tuning.cfg")


class LogTests(unittest.TestCase):
    def test_log_statistics_off(self):
        self.assertEqual(tuning.get("danger_options", "log_statistics"),
                         "False")


class MicroprobeTests(unittest.TestCase):
    def test_tuning_wins_over_microprobe(self):
        """The printer's backup (config-overrides.sh) writes microprobe.cfg
        anew every time, with options tuning.cfg overrides. That is harmless
        as long as tuning.cfg sets each of them: an option only in
        microprobe.cfg would be a live setting nobody looks for there."""
        self.assertIn("include tuning.cfg", read("printer.cfg").sections())
        micro = read("microprobe.cfg")
        if micro is None:
            return
        only_micro = [(sec, opt) for sec in micro.sections()
                      for opt in micro.options(sec)
                      if not tuning.has_option(sec, opt)]
        self.assertEqual(only_micro, [])

    def test_twist_live_values_kept(self):
        self.assertEqual(tuning.get("axis_twist_compensation",
                                    "calibrate_start_x"), "10")
        self.assertEqual(tuning.get("axis_twist_compensation",
                                    "calibrate_y"), "153")
        self.assertEqual(tuning.get("axis_twist_compensation",
                                    "calibrate_end_x"), "290")


class ScrewPositionTests(unittest.TestCase):
    """FG25: SCREWS_TILT_CALCULATE moves the nozzle (manual moves that
    keep_out.py does not check) to screw - probe offset."""
    EXPECTED = [(19.0, 2.7), (278.0, 2.7), (248.0, 251.7), (48.0, 251.7)]

    def nozzle_points(self):
        sec = "screws_tilt_adjust"
        self.assertEqual(tuning.get(sec, "use_probe_xy_offsets"), "True")
        dx = float(tuning.get("probe", "x_offset"))
        dy = float(tuning.get("probe", "y_offset"))
        pts = []
        for i in range(1, 5):
            x, y = floats(tuning.get(sec, "screw%d" % i))
            pts.append((x - dx, y - dy))
        return pts

    def zones(self):
        out = []
        for opt in tuning.options("keep_out"):
            if opt.startswith("zone"):
                x0, y0, x1, y1 = floats(tuning.get("keep_out", opt))
                out.append((opt, min(x0, x1), min(y0, y1), max(x0, x1),
                            max(y0, y1)))
        self.assertGreaterEqual(len(out), 4)
        return out

    def test_screw_nozzle_positions(self):
        for got, want in zip(self.nozzle_points(), self.EXPECTED):
            self.assertAlmostEqual(got[0], want[0], delta=0.01)
            self.assertAlmostEqual(got[1], want[1], delta=0.01)

    def test_screw_nozzle_positions_clear_of_keep_out(self):
        pts = self.nozzle_points()
        zones = self.zones()
        samples = []
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            n = max(1, int(max(abs(x1 - x0), abs(y1 - y0))))
            samples += [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n)
                        for k in range(n + 1)]
        for x, y in samples:
            self.assertTrue(-2.0 <= x <= 300.0 and -2.0 <= y <= 300.0,
                            (x, y))
            for name, zx0, zy0, zx1, zy1 in zones:
                # closed rectangles: an edge counts as inside
                self.assertFalse(zx0 <= x <= zx1 and zy0 <= y <= zy1,
                                 "%s: (%.1f, %.1f)" % (name, x, y))


class Fg5Tests(unittest.TestCase):
    def test_fg5_block_commented(self):
        text = (ROOT / "tuning.cfg").read_text(encoding="utf-8")
        live = [l for l in text.splitlines()
                if "runout_distance" in l and not l.lstrip().startswith("#")]
        self.assertEqual(live, [])
        self.assertIn("#runout_distance: <length>", text)
        self.assertIn("#[filament_switch_sensor", text)
        # only the DXC extruder's own sensor; the rear one's block stays commented
        self.assertEqual([s for s in tuning.sections()
                          if s.startswith("filament_switch_sensor")],
                         ["filament_switch_sensor dxc"])


if __name__ == "__main__":
    unittest.main()
