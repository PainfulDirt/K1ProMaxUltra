"""bed_screw_watch: SCREWS_TILT_TOUCH iterate mode, LEARN, the bed session.

    python3 -I -m unittest discover -s tests -t . -p test_plugins_bed_screw_watch_iterate.py
"""
import unittest

from tests.klippy_stub import command_error
from tests.test_plugins_bed_screw_watch_b import PLANE_H, Env

BEGIN = "// action:prompt_begin Bed screws"
SHOW = "// action:prompt_show"
END = "// action:prompt_end"
AGAIN = "// action:prompt_footer_button Measure again|SCREWS_TILT_TOUCH" \
    " ITERATE=1 CLEAN=0"
DONE = "// action:prompt_footer_button Done|SCREWS_ADJUSTED"
# base front left (median screw); advised: FR -0.049, RR -0.100, RL +0.050
ROUND1 = [0.0, 0.049, 0.10, -0.05]


def shifted(h, changes, common=0.0):
    return [a + c + common for a, c in zip(h, changes)]


class IterateTest(unittest.TestCase):
    def test_iterate_prompt(self):
        env = Env()
        out = env.touch(ITERATE=1)
        self.assertIn(BEGIN, out)
        self.assertIn(AGAIN, out)
        self.assertIn(DONE, out)
        self.assertEqual(out[-1], SHOW)
        self.assertLess(out.index(BEGIN), out.index(AGAIN))
        texts = [r for r in out if r.startswith("// action:prompt_text ")]
        self.assertTrue(texts)
        self.assertTrue(any("CCW 00:04" in t for t in texts), texts)
        # the same as plain text, for a console without prompts
        plain = [r for r in out if not r.startswith("// action:")]
        self.assertTrue(any("SCREWS_TILT_TOUCH ITERATE=1 CLEAN=0" in r
                            and "SCREWS_ADJUSTED" in r for r in plain))
        self.assertEqual(env.obj.iter["round"], 1)
        self.assertEqual(env.obj.iter["base"], 3)
        self.assertNotIn(END, out)
        # parked as usual
        self.assertEqual(env.gcode.lines_starting("G0")[-1],
                         "G0 X153.00 Y10.00 F9000")

    def test_iterate_followup(self):
        env = Env(heights=ROUND1)
        env.touch(ITERATE=1)
        self.assertEqual(env.obj.iter["base"], 0)
        env.heights = shifted(ROUND1, [0.0, -0.047, 0.04, -0.01], 0.02)
        env.reactor.advance(300)
        out = "\n".join(env.touch(ITERATE=1))
        self.assertIn("front right: -0.047 mm (advised -0.049)", out)
        lines = out.split("\n")
        fr = [l for l in lines if l.startswith("front right:")][0]
        self.assertNotIn("inverted", fr)
        self.assertNotIn("did not follow", fr)
        rr = [l for l in lines if l.startswith("rear right:")][0]
        self.assertIn("+0.040 mm (advised -0.100)", rr)
        self.assertIn("direction looks inverted: set cw_raises: False", rr)
        rl = [l for l in lines if l.startswith("rear left:")][0]
        self.assertIn("-0.010 mm (advised +0.050)", rl)
        self.assertIn("did not follow, check that screw", rl)
        self.assertEqual(env.obj.iter["round"], 2)

    def test_iterate_level_done(self):
        env = Env(heights=ROUND1)
        env.touch(ITERATE=1)
        env.heights = [0.003, -0.004, 0.006, 0.0]
        out = env.touch(ITERATE=1)
        text = "\n".join(out)
        self.assertIn("level within 0.02 mm", text)
        self.assertIn("Z zero", text)
        self.assertEqual(out[-1], END)
        self.assertNotIn(SHOW, out)
        tilt = env.tilt
        self.assertEqual(tilt["base"]["reason"], "SCREWS_TILT_TOUCH")
        self.assertIsNone(tilt["flag"])
        for a, b in zip(tilt["touch"]["h"], env.heights):
            self.assertAlmostEqual(a, b, delta=1e-6)
        self.assertIsNone(env.obj.iter)

    def test_iterate_tol(self):
        env = Env(heights=ROUND1)
        env.touch(ITERATE=1)
        env.heights = [0.0, 0.03, 0.0, 0.0]
        out = "\n".join(env.touch(ITERATE=1))
        self.assertNotIn("level within", out)
        out = "\n".join(env.touch(ITERATE=1, TOL=0.05))
        self.assertIn("level within 0.05 mm", out)

    def test_iterate_state_expires(self):
        env = Env(heights=ROUND1)
        env.touch(ITERATE=1)
        env.reactor.advance(1801)
        env.heights = shifted(ROUND1, [0.0, -0.047, 0.0, 0.0])
        out = "\n".join(env.touch(ITERATE=1))
        self.assertNotIn("(advised", out)
        self.assertEqual(env.obj.iter["round"], 1)

    def test_screws_adjusted_drops_state(self):
        env = Env(heights=ROUND1)
        env.touch(ITERATE=1)
        out = env.run("SCREWS_ADJUSTED")
        self.assertIsNone(env.obj.iter)
        self.assertIn(END, out)
        out = "\n".join(env.touch(ITERATE=1))
        self.assertNotIn("(advised", out)

    def test_ref_kept_between_rounds(self):
        env = Env(heights=ROUND1)
        env.touch(ITERATE=1, REF="rear_left")
        self.assertEqual(env.obj.iter["base"], 3)
        env.touch(ITERATE=1)
        self.assertEqual(env.obj.iter["base"], 3)


class BedSessionTest(unittest.TestCase):
    def test_bed_kept_for_the_session(self):
        env = Env(bed_target=0.0)
        out = env.touch(ITERATE=1, BED=60, SOAK=0)
        self.assertIn(AGAIN + " BED=60", out)
        self.assertEqual(env.bed.heater.target_temp, 60.0)
        # the next round: the bed stays on, then Done restores it
        env.reactor.advance(300)
        env.reactor.run_timers()
        self.assertEqual(env.bed.heater.target_temp, 60.0)
        env.touch(ITERATE=1, BED=60, SOAK=0)
        self.assertEqual(env.bed.heater.target_temp, 60.0)
        out = env.run("SCREWS_ADJUSTED")
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        self.assertIn(END, out)

    def test_bed_restored_when_level(self):
        env = Env(heights=ROUND1, bed_target=0.0)
        env.touch(ITERATE=1, BED=60, SOAK=0)
        env.heights = [0.0] * 4
        env.touch(ITERATE=1, BED=60, SOAK=0)
        self.assertEqual(env.bed.heater.target_temp, 0.0)

    def test_bed_restored_after_ten_minutes(self):
        env = Env(bed_target=0.0)
        env.touch(ITERATE=1, BED=60, SOAK=0)
        env.reactor.advance(590)
        env.reactor.run_timers()
        self.assertEqual(env.gcode.async_lines, [])
        env.reactor.advance(11)
        env.reactor.run_timers()
        self.assertEqual(env.gcode.async_lines, ["M140 S0"])
        self.assertTrue(any("10 minutes" in r for r in env.gcode.responses))
        self.assertIsNone(env.obj.bed_session)

    def test_timeout_leaves_a_print_alone(self):
        env = Env(bed_target=0.0)
        env.touch(ITERATE=1, BED=60, SOAK=0)
        env.ps.state = "printing"
        env.reactor.advance(601)
        env.reactor.run_timers()
        self.assertEqual(env.gcode.async_lines, [])
        self.assertIsNone(env.obj.bed_session)

    def test_timeout_leaves_a_changed_target(self):
        env = Env(bed_target=0.0)
        env.touch(ITERATE=1, BED=60, SOAK=0)
        env.bed.heater.set_temp(70.0)
        env.reactor.advance(601)
        env.reactor.run_timers()
        self.assertEqual(env.gcode.async_lines, [])

    def test_cancel(self):
        env = Env(bed_target=0.0)
        out = env.touch(ITERATE=1, BED=60, SOAK=0)
        self.assertTrue(any("CANCEL=1" in r for r in out))
        env.gcode.lines[:] = []
        out = env.run("SCREWS_TILT_TOUCH", CANCEL=1)
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        self.assertIn(END, out)
        self.assertIsNone(env.obj.iter)
        self.assertEqual(env.gcode.lines_starting("G0"), [])

    def test_failed_round_restores_bed(self):
        env = Env(heights=ROUND1, bed_target=0.0)
        env.touch(ITERATE=1, BED=60, SOAK=0)
        env.fail_at = (248.0, 272.0)
        with self.assertRaises(command_error):
            env.touch(ITERATE=1, BED=60, SOAK=0)
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        self.assertIsNone(env.obj.bed_session)
        # the state of the last good round is kept for Measure again
        self.assertEqual(env.obj.iter["round"], 1)

    def test_plain_run_ends_the_session(self):
        env = Env(bed_target=0.0)
        env.touch(ITERATE=1, BED=60, SOAK=0)
        env.touch()
        self.assertEqual(env.bed.heater.target_temp, 0.0)
        self.assertIsNone(env.obj.bed_session)


class LearnTest(unittest.TestCase):
    def test_learn(self):
        env = Env(bed_target=0.0)
        out = env.touch(LEARN="front_left", BED=60, SOAK=0)
        text = "\n".join(out)
        self.assertIn("quarter turn clockwise", text)
        self.assertIn("// action:prompt_footer_button Measure again|"
                      "SCREWS_TILT_TOUCH LEARN=front_left CLEAN=0 BED=60", out)
        self.assertEqual(env.bed.heater.target_temp, 60.0)
        env.heights = shifted(PLANE_H, [0.17, 0.0, 0.0, 0.0], 0.01)
        out = env.touch(LEARN="front_left", BED=60, SOAK=0)
        text = "\n".join(out)
        self.assertIn("+0.170 mm per quarter turn clockwise: cw_raises True,"
                      " pitch 0.68", text)
        self.assertEqual(out[-1], END)
        self.assertIsNone(env.obj.iter)
        self.assertEqual(env.bed.heater.target_temp, 0.0)

    def test_learn_counter_clockwise_raises(self):
        env = Env()
        env.touch(LEARN="2")
        env.heights = shifted(PLANE_H, [0.0, -0.18, 0.0, 0.0])
        text = "\n".join(env.touch(LEARN="2"))
        self.assertIn("-0.180 mm per quarter turn clockwise: cw_raises"
                      " False, pitch 0.72", text)

    def test_learn_bad_screw(self):
        env = Env()
        with self.assertRaises(command_error):
            env.touch(LEARN="nowhere")
        self.assertEqual(env.gcode.lines, [])

    def test_learn_no_change(self):
        env = Env()
        env.touch(LEARN="front_left")
        text = "\n".join(env.touch(LEARN="front_left"))
        self.assertNotIn("per quarter turn", text)
        self.assertIn("did not change", text)
        self.assertEqual(env.obj.iter["learn"], 0)


class FakeNozzleWipe:
    def __init__(self, env):
        self.env = env
        self.calls = []             # (why, taps and wipes so far)

    def invalidate_strip(self, why):
        self.calls.append((why, len(self.env.taps), self.env.wipes))


class StripInvalidationTest(unittest.TestCase):
    """M4 finding 1: turning the screws moves the bed under the wipe strip:
    every SCREWS_TILT_TOUCH round and SCREWS_ADJUSTED drop nozzle_wipe's
    strip height, before anything touches (a CLEAN=1 wipe measures anew)."""

    def env(self, **kw):
        env = Env(**kw)
        env.nw = FakeNozzleWipe(env)
        env.printer.add_object("nozzle_wipe", env.nw)
        return env

    def test_every_round_drops_strip_first(self):
        env = self.env(heights=ROUND1)
        env.touch(ITERATE=1, CLEAN=1)
        self.assertEqual(len(env.nw.calls), 1)
        self.assertEqual(env.nw.calls[0][1:], (0, 0))
        env.reactor.advance(300)
        env.touch(ITERATE=1)
        self.assertEqual(len(env.nw.calls), 2)
        self.assertIn("bed screws", env.nw.calls[1][0])

    def test_round_after_turn_drops_strip_before_taps(self):
        env = self.env(heights=ROUND1)
        env.touch(ITERATE=1)
        taps1 = len(env.taps)
        env.heights = shifted(ROUND1, [0.0, -0.047, 0.04, -0.01])
        env.reactor.advance(300)
        env.touch(ITERATE=1)
        self.assertEqual(env.nw.calls[-1][1], taps1)

    def test_screws_adjusted_drops_strip(self):
        env = self.env()
        env.run("SCREWS_ADJUSTED")
        self.assertEqual(len(env.nw.calls), 1)

    def test_cancel_leaves_strip(self):
        env = self.env()
        env.touch(CANCEL=1)
        self.assertEqual(env.nw.calls, [])

    def test_without_nozzle_wipe(self):
        env = Env()
        env.run("SCREWS_ADJUSTED")
        env.touch()


if __name__ == "__main__":
    unittest.main()
