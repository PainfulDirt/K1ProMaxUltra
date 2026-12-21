"""keep_out: closed zones, leaving a zone, check_segment (P2, P12, P3 helper).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_keep_out.py
"""
import unittest

from tests.klippy_stub import FakeConfig, FakePrinter, command_error
from tests.test_plugins_fakes import FakeGCodeMove, load

# tuning.cfg [keep_out]
ZONES = {"zone1": "130, 293, 170, 330", "zone2": "-10, 292, 19, 330",
         "zone3": "266, 302, 286, 330", "zone4": "286, 287, 330, 330"}


class _Next:
    """The next move transform: records what keep_out passes on."""

    def __init__(self, pos):
        self.pos = list(pos)
        self.moves = []

    def get_position(self):
        return list(self.pos)

    def move(self, newpos, speed):
        self.moves.append(list(newpos))
        self.pos = list(newpos)


def make(last=None):
    mod = load("keep_out")
    printer = FakePrinter()
    nxt = _Next(last or [0.0, 0.0, 0.0, 0.0])
    printer.add_object("gcode_move", FakeGCodeMove(transform=nxt))
    ko = mod.load_config(FakeConfig(ZONES, printer, name="keep_out"))
    ko._connect()
    if last is not None:
        ko.get_position()
    return ko, nxt


class TestKeepOut(unittest.TestCase):
    def test_seam_x286_blocked(self):
        ko, _ = make()
        with self.assertRaises(command_error) as cm:
            ko.check_segment((286, 290), (286, 300))
        self.assertIn("zone4", str(cm.exception))
        self.assertEqual(
            str(cm.exception),
            "Keep-out: X286.0 Y290.0 to X286.0 Y300.0 crosses zone4"
            " (X286-330 Y287-330)")

    def test_gcode_move_along_seam_refused(self):
        ko, nxt = make([286, 280, 50, 0])
        with self.assertRaises(command_error):
            ko.move([286, 300, 50, 0], 100.0)
        self.assertEqual(nxt.moves, [])

    def test_exit_from_inside_allowed(self):
        ko, nxt = make([290, 295, 5, 0])
        ko.check_segment((290, 295), (290, 280))
        ko.move([290, 280, 5, 0], 100.0)
        self.assertEqual(nxt.moves, [[290, 280, 5, 0]])

    def test_exit_from_edge_allowed(self):
        ko, _ = make()
        ko.check_segment((286, 300), (280, 290))

    def test_deeper_or_back_refused(self):
        ko, nxt = make([290, 295, 5, 0])
        with self.assertRaises(command_error):
            ko.check_segment((290, 295), (290, 300))
        with self.assertRaises(command_error):
            ko.check_segment((290, 288), (280, 289))
        with self.assertRaises(command_error):
            ko.move([290, 300, 5, 0], 100.0)
        self.assertEqual(nxt.moves, [])

    def test_leaving_still_checks_other_zones(self):
        ko, _ = make()
        # leaves zone4 towards the front, then runs through zone3's edge
        with self.assertRaises(command_error) as cm:
            ko.check_segment((290, 305), (270, 302))
        self.assertIn("zone3", str(cm.exception))

    def test_existing_paths_still_allowed(self):
        ko, _ = make()
        path = [(19, 23), (278, 23), (248, 272), (48, 272), (153, 173.3)]
        segs = [((40, 298.6), (100, 298.6)),
                ((100, 297.4), (40, 298.6)),
                ((296, 270), (296, 8)),
                ((153, 10), (19, 23))] + list(zip(path, path[1:]))
        for a, b in segs:
            ko.check_segment(a, b)

    def test_blocked_compat(self):
        ko, _ = make()
        self.assertEqual(ko._blocked([286, 290, 0], [286, 300, 0]),
                         (286.0, 287.0, 330.0, 330.0))
        self.assertIsNone(ko._blocked([150, 150, 0], [150, 250, 0]))
        self.assertEqual(len(ko.zones), 4)
        self.assertEqual(ko.names, ["zone1", "zone2", "zone3", "zone4"])

    def test_status(self):
        ko, _ = make()
        zones = ko.get_status(0.0)["zones"]
        self.assertEqual(len(zones), 4)
        self.assertEqual(zones[3], {"name": "zone4", "x_min": 286.0,
                                    "y_min": 287.0, "x_max": 330.0,
                                    "y_max": 330.0})


if __name__ == "__main__":
    unittest.main()
