"""Tests of k1-watch (pi/k1pi/watch.py): watchdog (FG13), part ready (FG21)
and the opt-in auto power-off (FG15).

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_watch.py' -v
"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from tests.pi_util import FakeOpener
from k1pi import config, watch  # noqa: E402
from k1pi.moonraker import MoonrakerError  # noqa: E402
from k1pi.plug import Plug, PlugConfig  # noqa: E402

DEFAULTS = dict(reachable=True, via_fallback=False, klippy_state="ready",
                state_message="", print_state="standby", filename="",
                current_layer=0, filament_used=0.0, bed_temp=25.0,
                extruder_temp=25.0, idle_state="Idle", filament_key="",
                plug_on=None, extruder_target=0.0, bed_target=0.0,
                other_target=0.0, save_config_pending=False,
                calib_pending=False)


def snap(**kw):
    d = dict(DEFAULTS)
    d.update(kw)
    return watch.Snapshot(**d)


def printing(**kw):
    d = dict(print_state="printing", filename="cube.gcode", current_layer=3,
             bed_temp=60.0, extruder_temp=220.0, idle_state="Printing",
             extruder_target=220.0, bed_target=60.0)
    d.update(kw)
    return snap(**d)


def down(**kw):
    d = dict(reachable=False, klippy_state="", print_state="")
    d.update(kw)
    return snap(**d)


def notifies(actions, level=None):
    return [a for a in actions if a.kind == "notify"
            and (level is None or a.level == level)]


def kinds(actions):
    return [a.kind for a in actions]


def cfg(**env):
    return watch.WatchConfig.from_env({k: str(v) for k, v in env.items()})


class WatchCase(unittest.TestCase):
    def make(self, **env):
        self.w = watch.Watch(cfg(**env))
        return self.w

    def step(self, t, s, silenced=False):
        return self.w.step(float(t), s, silenced)


class TestWatchConfig(unittest.TestCase):
    def test_defaults(self):
        c = watch.WatchConfig.from_env({})
        self.assertEqual((c.poll_s, c.down_after_s, c.stall_after_s, c.part_ready_c,
                          c.part_ready_timeout_s, c.auto_off, c.auto_off_delay_s,
                          c.auto_off_extruder_c, c.auto_off_bed_c, c.plug_device),
                         (10, 60, 900, 35.0, 14400, False, 600, 50.0, 35.0,
                          "_printer_plug"))

    def test_auto_off_bed_follows_part_ready(self):
        c = cfg(K1PI_PART_READY_C=30)
        self.assertEqual((c.part_ready_c, c.auto_off_bed_c), (30.0, 30.0))

    def test_env(self):
        c = cfg(K1PI_POLL_S=5, K1PI_DOWN_AFTER_S=20, K1PI_STALL_AFTER_S=300,
                K1PI_PART_READY_C=30, K1PI_AUTO_OFF=1, K1PI_AUTO_OFF_DELAY_S=60,
                K1PI_PLUG_DEVICE="plug2")
        self.assertEqual((c.poll_s, c.down_after_s, c.stall_after_s, c.part_ready_c,
                          c.auto_off, c.auto_off_delay_s, c.plug_device),
                         (5, 20, 300, 30.0, True, 60, "plug2"))

    def test_bad_values(self):
        with self.assertRaises(ValueError):
            cfg(K1PI_POLL_S=0)
        with self.assertRaises(ValueError):
            cfg(K1PI_AUTO_OFF="perhaps")


class TestUnreachable(WatchCase):
    def test_down_alarm_after_60s(self):
        self.make()
        self.assertEqual(self.step(-10, printing()), [])
        for t in (0, 30, 59):
            self.assertEqual(notifies(self.step(t, down())), [], t)
        acts = self.step(60, down())
        self.assertEqual(len(notifies(acts)), 1)
        self.assertEqual(acts[0].level, "error")
        self.assertEqual(acts[0].message,
                         "Printer unreachable for 60 s (last: printing cube.gcode)")
        self.assertEqual(self.step(70, down()), [])
        acts = self.step(80, printing())
        self.assertEqual(len(notifies(acts)), 1)
        self.assertEqual((acts[0].level, acts[0].message),
                         ("info", "Printer back (ready)"))

    def test_down_warn_when_idle(self):
        self.make()
        self.step(-10, snap(print_state="complete", filename="a.gcode"))
        self.step(0, down())
        acts = notifies(self.step(60, down()))
        self.assertEqual([a.level for a in acts], ["warn"])

    def test_down_error_when_paused(self):
        self.make()
        self.step(-10, printing(print_state="paused"))
        self.step(0, down())
        self.assertEqual([a.level for a in notifies(self.step(60, down()))], ["error"])

    def test_down_unknown_last_state(self):
        self.make()
        self.step(0, down())
        acts = notifies(self.step(60, down()))
        self.assertEqual(acts[0].level, "warn")
        self.assertIn("last: unknown", acts[0].message)

    def test_plug_off_suppresses_down_alarm(self):
        self.make()
        self.step(-10, snap())
        for t in range(0, 301, 10):
            self.assertEqual(self.step(t, down(plug_on=False)), [], t)
        # the plug comes back on: the clock starts again, the printer boots
        self.assertEqual(self.step(310, down(plug_on=None)), [])
        self.assertEqual(self.step(360, down(plug_on=True)), [])
        self.assertEqual(len(notifies(self.step(370, down(plug_on=True)))), 1)

    def test_no_back_message_without_alarm(self):
        self.make()
        self.step(0, snap())
        self.step(10, down())
        self.assertEqual(self.step(20, snap()), [])

    def test_silence_suppresses_notify(self):
        self.make()
        self.step(-10, printing())
        for t in range(0, 200, 10):
            self.assertEqual(notifies(self.step(t, down(), silenced=True)), [], t)
        self.assertEqual(notifies(self.step(200, printing(), silenced=True)), [])
        self.assertEqual(notifies(self.step(210, snap(klippy_state="shutdown"),
                                            silenced=True)), [])
        self.assertEqual(notifies(self.step(220, snap(via_fallback=True,
                                                      klippy_state="shutdown"),
                                            silenced=True)), [])
        # nothing piles up for after the silence
        self.assertEqual(notifies(self.step(230, snap(via_fallback=True,
                                                      klippy_state="shutdown"))), [])


class TestLinkAndKlippy(WatchCase):
    def test_fallback_link_warns_once(self):
        self.make()
        self.step(0, snap())
        got = []
        for t in range(10, 60, 10):
            got += self.step(t, snap(via_fallback=True))
        self.assertEqual([(a.kind, a.level) for a in got], [("notify", "warn")])
        self.assertEqual(got[0].message,
                         "Direct Ethernet link to the printer is down (LAN works): "
                         "LiDAR jobs fall back to the probe")
        got = self.step(60, snap()) + self.step(70, snap())
        self.assertEqual([(a.kind, a.level) for a in got], [("notify", "info")])

    def test_shutdown_notifies_once_with_message(self):
        self.make()
        self.step(0, snap())
        msg = "MCU 'mcu' shutdown: Timer too close"
        acts = self.step(10, snap(klippy_state="shutdown", state_message=msg))
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0].level, "error")
        self.assertIn(msg, acts[0].message)
        self.assertEqual(self.step(20, snap(klippy_state="shutdown",
                                            state_message=msg)), [])
        self.assertEqual(self.step(30, snap(klippy_state="startup")), [])
        acts = self.step(40, snap(klippy_state="ready"))
        self.assertEqual([a.level for a in notifies(acts)], ["info"])
        self.assertEqual(self.step(50, snap()), [])

    def test_state_message_truncated(self):
        self.make()
        acts = self.step(0, snap(klippy_state="error", state_message="x" * 1000))
        self.assertIn("x" * 300, acts[0].message)
        self.assertNotIn("x" * 301, acts[0].message)


class TestStall(WatchCase):
    def test_no_stall_before_layer_1(self):
        self.make()
        self.step(-10, snap())
        for t in range(0, 1801, 10):
            self.assertEqual(notifies(self.step(t, printing(current_layer=0,
                                                            filament_used=5.0))),
                             [], t)

    def test_stall_after_15_min(self):
        self.make()
        self.step(-10, snap())
        self.step(-5, printing(current_layer=0, filament_used=1.0))
        got = {}
        for t in list(range(0, 900, 10)) + [899, 900, 1000, 2000]:
            got[t] = notifies(self.step(t, printing(filament_used=100.0)))
        self.assertEqual(sum(len(v) for k, v in got.items() if k < 900), 0)
        self.assertEqual(len(got[900]), 1)
        self.assertEqual(got[900][0].level, "warn")
        self.assertEqual(got[900][0].message, "No extrusion for 15 min (layer 3)")
        self.assertEqual(got[1000] + got[2000], [])

    def test_extrusion_resets_stall_clock(self):
        self.make()
        self.step(-10, snap())
        self.step(0, printing(filament_used=1.0))
        self.step(800, printing(filament_used=2.0))
        self.assertEqual(notifies(self.step(1600, printing(filament_used=2.0))), [])
        self.assertEqual(len(notifies(self.step(1700, printing(filament_used=2.0)))), 1)

    def test_pause_does_not_count(self):
        self.make()
        self.step(-10, snap())
        self.step(0, printing(filament_used=1.0))
        self.step(10, printing(print_state="paused", filament_used=1.0))
        self.step(3000, printing(print_state="paused", filament_used=1.0))
        self.assertEqual(notifies(self.step(3010, printing(filament_used=1.0))), [])
        self.assertEqual(len(notifies(self.step(3910, printing(filament_used=1.0)))), 1)


class TestPrintEvents(WatchCase):
    def test_print_started_and_filament_key_actions(self):
        self.make()
        self.assertEqual(self.step(0, snap()), [])
        acts = self.step(10, printing(current_layer=0, filename="a.gcode"))
        self.assertEqual(kinds(acts), ["print_started"])
        self.assertEqual(acts[0].data, {"filename": "a.gcode"})
        acts = self.step(20, printing(filename="a.gcode", filament_key="PLA|0.4"))
        self.assertEqual(kinds(acts), ["filament_key"])
        self.assertEqual(acts[0].data, {"key": "PLA|0.4"})
        self.assertEqual(self.step(30, printing(filament_key="PLA|0.4",
                                                filament_used=1)), [])
        # pause and resume: no new print
        self.step(40, printing(print_state="paused", filament_key="PLA|0.4"))
        self.assertEqual(self.step(50, printing(filament_key="PLA|0.4",
                                                filament_used=2)), [])
        # a new print with the same filament reports the key again
        self.step(60, snap(print_state="complete", filament_key="PLA|0.4"))
        acts = self.step(70, printing(filename="b.gcode", filament_key="PLA|0.4"))
        self.assertEqual(kinds(acts), ["print_started", "filament_key"])

    def test_no_key_action_outside_print_or_empty(self):
        self.make()
        self.assertEqual(self.step(0, snap(filament_key="PLA|0.4")), [])
        self.step(10, printing())
        self.assertEqual(self.step(20, printing(filament_key="", filament_used=1)), [])

    def test_first_snapshot_mid_print_is_no_start(self):
        self.make()
        self.assertEqual(kinds(self.step(0, printing())), [])


class TestPartReady(WatchCase):
    def complete(self, t=100, bed=60.0, **kw):
        self.step(0, snap())
        self.step(10, printing(filename="cube.gcode"))
        return self.step(t, snap(print_state="complete", filename="cube.gcode",
                                 bed_temp=bed, **kw))

    def test_part_ready_after_complete(self):
        self.make()
        self.assertEqual(notifies(self.complete(bed=60.0)), [])
        self.assertEqual(notifies(self.step(200, snap(print_state="complete",
                                                      filename="cube.gcode",
                                                      bed_temp=36.0))), [])
        acts = notifies(self.step(300, snap(print_state="complete",
                                            filename="cube.gcode", bed_temp=35.0)))
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0].level, "info")
        self.assertEqual(acts[0].message,
                         "Part ready to remove: cube.gcode (bed 35 °C)")
        self.assertEqual(notifies(self.step(400, snap(print_state="standby",
                                                      bed_temp=30.0))), [])

    def test_no_part_ready_after_cancel(self):
        self.make()
        self.step(0, snap())
        self.step(10, printing())
        self.step(20, snap(print_state="cancelled", bed_temp=60))
        self.assertEqual(notifies(self.step(500, snap(print_state="cancelled",
                                                      bed_temp=20))), [])
        self.step(510, printing())
        self.step(520, snap(print_state="error", bed_temp=60))
        self.assertEqual(notifies(self.step(900, snap(print_state="error",
                                                      bed_temp=20))), [])

    def test_part_ready_disarmed_by_new_print(self):
        self.make()
        self.complete(bed=60.0)
        self.step(200, printing(filename="next.gcode", bed_temp=60))
        self.step(210, printing(print_state="cancelled", bed_temp=60))
        self.assertEqual(notifies(self.step(300, snap(print_state="cancelled",
                                                      bed_temp=20))), [])

    def test_part_ready_timeout(self):
        self.make()
        self.complete(t=100, bed=60.0)
        self.step(100 + 14401, snap(print_state="complete", bed_temp=45))
        self.assertEqual(notifies(self.step(100 + 14500,
                                            snap(print_state="complete",
                                                 bed_temp=20))), [])


class TestAutoOff(WatchCase):
    def finish(self, state="complete"):
        self.step(0, snap())
        self.step(10, printing())
        return self.step(100, snap(print_state=state, extruder_temp=200,
                                   bed_temp=60, idle_state="Ready"))

    def cool(self, t, extruder=45.0, bed=35.0, idle="Idle", state="complete",
             **kw):
        return self.step(100 + t, snap(print_state=state, extruder_temp=extruder,
                                       bed_temp=bed, idle_state=idle, **kw))

    def fire(self, t, **kw):
        """Two consecutive safe snapshots: the second one powers off."""
        first = self.cool(t, **kw)
        self.assertNotIn("power_off", kinds(first))
        return self.cool(t + 10, **kw)

    def test_auto_off_disabled_by_default(self):
        self.make()
        self.finish()
        for t in (600, 1200, 5000):
            self.assertNotIn("power_off", kinds(self.cool(t)))

    def test_auto_off_conditions(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        self.assertEqual(kinds(self.cool(599, bed=36)), [])
        self.assertEqual(kinds(self.cool(600, extruder=55, bed=36)), [])
        self.assertEqual(kinds(self.cool(600, bed=36)), [])
        self.assertEqual(kinds(self.cool(600, idle="Printing", bed=36)), [])
        acts = self.fire(600)
        self.assertEqual(kinds(acts), ["power_off", "notify"])
        self.assertEqual(acts[1].level, "info")
        # one message: the power-off carries the part-ready text
        self.assertEqual(acts[1].message,
                         "Powering the printer off after cooldown. "
                         "Part ready to remove: cube.gcode (bed 35 °C)")
        self.assertEqual(kinds(self.cool(700)), [])

    def test_auto_off_needs_two_safe_snapshots_in_a_row(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        self.assertNotIn("power_off", kinds(self.cool(600)))
        self.assertNotIn("power_off", kinds(self.cool(610, idle="Ready")))
        self.assertNotIn("power_off", kinds(self.cool(620)))
        self.assertEqual(kinds(self.cool(630)), ["power_off", "notify"])

    def test_auto_off_needs_idle_timeout_idle(self):
        # Ready: Klipper is not idle yet (a G-code command may be running)
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        for t in range(600, 3000, 10):
            self.assertNotIn("power_off", kinds(self.cool(t, idle="Ready")), t)
        self.assertEqual(kinds(self.fire(3000)), ["power_off", "notify"])

    def test_auto_off_hotend_must_be_below_50(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        for t in (600, 610, 620):
            self.assertNotIn("power_off", kinds(self.cool(t, extruder=50.0)), t)
        self.assertEqual(kinds(self.fire(700, extruder=49.9)),
                         ["power_off", "notify"])

    def test_auto_off_held_while_save_config_pending(self):
        # I1: the post-print calibration save (backup, SAVE_CONFIG) must
        # never lose power
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        for t in range(600, 2000, 10):
            self.assertNotIn("power_off", kinds(self.cool(t, save_config_pending=True)), t)
        self.assertEqual(kinds(self.fire(2000)), ["power_off", "notify"])

    def test_auto_off_held_while_calibration_save_waits(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        for t in range(600, 2000, 10):
            self.assertNotIn("power_off", kinds(self.cool(t, calib_pending=True)), t)
        self.assertEqual(kinds(self.fire(2000)), ["power_off", "notify"])

    def test_auto_off_held_when_state_unknown(self):
        # an answer without the fields the gate needs never powers off
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        for field in ("save_config_pending", "extruder_target", "bed_target",
                      "other_target"):
            for t in (600, 610, 620):
                self.assertNotIn("power_off", kinds(self.cool(t, **{field: None})),
                                 (field, t))

    def test_heater_target_disarms_until_next_complete_print(self):
        # I2: the user preheats (or loads filament) after a finished print
        for field in ("extruder_target", "bed_target", "other_target"):
            self.make(K1PI_AUTO_OFF=1)
            self.finish()
            self.assertNotIn("power_off", kinds(self.cool(300, **{field: 70.0})), field)
            # the heater is switched off again, all cold: still disarmed
            for t in range(600, 5000, 10):
                self.assertNotIn("power_off", kinds(self.cool(t)), (field, t))
            # the next complete print arms it again
            self.step(6000, printing())
            self.step(6100, snap(print_state="complete", extruder_temp=200,
                                 bed_temp=60, idle_state="Ready"))
            self.assertEqual(kinds(self.step(6800, snap(print_state="complete",
                                                        extruder_temp=30,
                                                        bed_temp=30))), [])
            self.assertIn("power_off", kinds(self.step(
                6810, snap(print_state="complete", extruder_temp=30,
                           bed_temp=30))), field)

    def test_heater_target_while_cold_blocks(self):
        # a heater that was just switched on is still cold: never powered off
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        self.assertNotIn("power_off", kinds(self.cool(600)))
        self.assertNotIn("power_off", kinds(self.cool(610, extruder=28, bed_target=70.0)))
        self.assertNotIn("power_off", kinds(self.cool(620, extruder=28, bed=30)))

    def test_auto_off_waits_for_part_ready_temperature(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        for t in (600, 1200, 3000, 3010):
            self.assertEqual(kinds(self.cool(t, extruder=30, bed=35.5)), [], t)
        self.assertEqual(kinds(self.fire(3100, extruder=30, bed=35.0)),
                         ["power_off", "notify"])

    def test_auto_off_after_part_ready_sent(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        # the bed reached 35 °C before the delay ran out: part ready goes alone
        acts = self.cool(300, bed=35.0)
        self.assertEqual(kinds(acts), ["notify"])
        self.assertTrue(acts[0].message.startswith("Part ready to remove"))
        acts = self.fire(600, bed=33.0)
        self.assertEqual(kinds(acts), ["power_off", "notify"])
        self.assertEqual(acts[1].message,
                         "Powering the printer off after cooldown (bed 33 °C)")

    def test_auto_off_not_silenced(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        cold = snap(print_state="complete", extruder_temp=30, bed_temp=30)
        self.assertEqual(kinds(self.w.step(700.0, cold, True)), [])
        self.assertEqual(kinds(self.w.step(710.0, cold, True)), ["power_off"])

    def test_auto_off_never_after_error(self):
        for state in ("error", "cancelled"):
            self.make(K1PI_AUTO_OFF=1)
            self.finish(state)
            for t in (600, 610, 2000, 2010, 9000, 9010):
                self.assertEqual(kinds(self.cool(t, extruder=20, bed=20,
                                                 state=state)), [], state)

    def test_auto_off_cancelled_by_new_print(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        self.step(300, printing())
        # the new print still runs (cold, as far as the rule can tell)
        for t in (600, 610, 2000, 2010):
            self.assertNotIn("power_off", kinds(self.step(
                100 + t, printing(extruder_temp=20, bed_temp=20,
                                  extruder_target=0.0, bed_target=0.0,
                                  idle_state="Idle"))))

    def test_no_down_alarm_after_auto_off(self):
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        self.assertIn("power_off", kinds(self.fire(600)))
        for t in range(720, 2000, 10):
            self.assertEqual(self.step(t, down()), [], t)
        # back on (the user switched the plug on): no "back" message, and a
        # later outage alarms again
        self.assertEqual(self.step(3000, snap()), [])
        self.step(3010, down())
        self.assertEqual(len(notifies(self.step(3070, down()))), 1)


    def test_plug_on_after_auto_off_rearms_down_alarm(self):
        # M7: the user switches the plug on the next day and the printer
        # does not boot: that is reported
        self.make(K1PI_AUTO_OFF=1)
        self.finish()
        self.assertIn("power_off", kinds(self.fire(600)))
        for t in range(720, 2000, 10):
            self.assertEqual(self.step(t, down(plug_on=False)), [], t)
        self.assertEqual(self.step(5000, down(plug_on=True)), [])
        self.assertEqual(self.step(5050, down(plug_on=True)), [])
        acts = notifies(self.step(5060, down(plug_on=True)))
        self.assertEqual(len(acts), 1)
        self.assertTrue(acts[0].message.startswith("Printer unreachable for 60 s"))


class FakeClient:
    def __init__(self, status=None, info=None, query_error=None, info_error=None):
        self.status = status
        self.info = info
        self.query_error = query_error
        self.info_error = info_error
        self.posts = []
        self.queries = []

    def query(self, objects):
        self.queries.append(objects)
        if self.query_error:
            raise self.query_error
        return self.status

    def get(self, path, params=None):
        if self.info_error:
            raise self.info_error
        assert path == "/server/info"
        return self.info

    def post(self, path, params=None):
        self.posts.append((path, params))
        return "ok"


STATUS = {
    "webhooks": {"state": "ready", "state_message": "Printer is ready"},
    "print_stats": {"state": "printing", "filename": "cube.gcode",
                    "filament_used": 123.4,
                    "info": {"current_layer": 7, "total_layer": 90}},
    "heater_bed": {"temperature": 60.1, "target": 60.0},
    "extruder": {"temperature": 219.8, "target": 220.0},
    "heaters": {"available_heaters": ["heater_bed", "extruder"]},
    "idle_timeout": {"state": "Printing"},
    "configfile": {"save_config_pending": False},
    "gcode_macro _CALIB_STATE": {"pending": {}},
    "filament_store": {"key": "PLA_@K1_Max_Tuned|0.4"},
}
ERR = MoonrakerError("/printer/objects/query: OSError")


class TestFetchSnapshot(unittest.TestCase):
    def test_fetch_snapshot_primary(self):
        primary = FakeClient(STATUS)
        s = watch.fetch_snapshot(primary, None, None)
        self.assertEqual(s, watch.Snapshot(
            reachable=True, via_fallback=False, klippy_state="ready",
            state_message="Printer is ready", print_state="printing",
            filename="cube.gcode", current_layer=7, filament_used=123.4,
            bed_temp=60.1, extruder_temp=219.8, idle_state="Printing",
            filament_key="PLA_@K1_Max_Tuned|0.4", plug_on=None,
            extruder_target=220.0, bed_target=60.0, other_target=0.0,
            save_config_pending=False, calib_pending=False))
        objects = primary.queries[0]
        self.assertEqual(set(objects), {"webhooks", "print_stats", "heater_bed",
                                        "extruder", "heaters", "idle_timeout",
                                        "configfile", "gcode_macro _CALIB_STATE",
                                        "filament_store"})
        self.assertEqual(objects["configfile"], ["save_config_pending"])
        self.assertEqual(objects["gcode_macro _CALIB_STATE"], ["pending"])
        self.assertIn("target", objects["extruder"])
        self.assertIn("target", objects["heater_bed"])
        self.assertEqual(len(primary.queries), 1)  # no other heaters

    def test_fetch_snapshot_calibration_pending(self):
        status = dict(STATUS, configfile={"save_config_pending": True})
        status["gcode_macro _CALIB_STATE"] = {"pending": {"heater": 12.5}}
        s = watch.fetch_snapshot(FakeClient(status), None, None)
        self.assertEqual((s.save_config_pending, s.calib_pending), (True, True))

    def test_fetch_snapshot_missing_fields_are_unknown(self):
        status = {k: v for k, v in STATUS.items()
                  if k not in ("configfile", "gcode_macro _CALIB_STATE")}
        status["extruder"] = {"temperature": 30.0}
        status["heater_bed"] = {"temperature": 30.0}
        s = watch.fetch_snapshot(FakeClient(status), None, None)
        self.assertIsNone(s.save_config_pending)
        self.assertIsNone(s.extruder_target)
        self.assertIsNone(s.bed_target)
        self.assertFalse(s.calib_pending)  # a config without the macro
        # the /server/info fallback knows no targets either
        s = watch.fetch_snapshot(FakeClient(query_error=MoonrakerError("x: HTTP 503"),
                                            info={"klippy_state": "ready"}),
                                 None, None)
        self.assertEqual((s.extruder_target, s.bed_target, s.other_target,
                          s.save_config_pending), (None, None, None, None))

    def test_fetch_snapshot_other_heaters(self):
        class TwoQueries(FakeClient):
            def query(self, objects):
                self.queries.append(objects)
                if "webhooks" in objects:
                    return dict(STATUS, heaters={"available_heaters": [
                        "heater_bed", "extruder", "heater_generic chamber"]})
                return {"heater_generic chamber": {"target": 45.0}}
        client = TwoQueries()
        s = watch.fetch_snapshot(client, None, None)
        self.assertEqual(client.queries[1], {"heater_generic chamber": ["target"]})
        self.assertEqual(s.other_target, 45.0)

        class SecondFails(TwoQueries):
            def query(self, objects):
                if "webhooks" not in objects:
                    raise MoonrakerError("x: OSError")
                return super().query(objects)
        s = watch.fetch_snapshot(SecondFails(), None, None)
        self.assertTrue(s.reachable)
        self.assertIsNone(s.other_target)

    def test_fetch_snapshot_old_config(self):
        status = {k: v for k, v in STATUS.items() if k != "filament_store"}
        status["print_stats"] = {"state": "standby", "filename": "",
                                 "filament_used": 0.0, "info": {"current_layer": None}}
        s = watch.fetch_snapshot(FakeClient(status), None, None)
        self.assertEqual((s.filament_key, s.current_layer, s.print_state),
                         ("", 0, "standby"))

    def test_fetch_snapshot_fallback(self):
        primary = FakeClient(query_error=ERR, info_error=ERR)
        fallback = FakeClient(STATUS)
        s = watch.fetch_snapshot(primary, fallback, None)
        self.assertTrue(s.reachable)
        self.assertTrue(s.via_fallback)
        self.assertEqual(s.print_state, "printing")

    def test_fetch_snapshot_server_info(self):
        primary = FakeClient(query_error=MoonrakerError("x: HTTP 503"),
                             info={"klippy_state": "shutdown"})
        s = watch.fetch_snapshot(primary, None, None)
        self.assertTrue(s.reachable)
        self.assertFalse(s.via_fallback)
        self.assertEqual((s.klippy_state, s.print_state), ("shutdown", ""))

    def test_fetch_snapshot_unreachable_reads_plug(self):
        primary = FakeClient(query_error=ERR, info_error=ERR)
        fallback = FakeClient(query_error=ERR, info_error=ERR)
        p = Plug(PlugConfig.from_env({"K1PI_PLUG_STATUS_URL": "http://plug.test/s"}),
                 FakeOpener(b'{"POWER":"OFF"}'))
        s = watch.fetch_snapshot(primary, fallback, p)
        self.assertFalse(s.reachable)
        self.assertFalse(s.via_fallback)
        self.assertIs(s.plug_on, False)
        s = watch.fetch_snapshot(primary, None, None)
        self.assertIsNone(s.plug_on)


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, title, message, level="info"):
        self.sent.append((title, message, level))
        return True


class TestExecute(unittest.TestCase):
    def setUp(self):
        self.settings = config.Settings.from_env({})
        self.wcfg = watch.WatchConfig.from_env({})
        self.n = FakeNotifier()

    def clients(self, primary, fallback=None, plug=None):
        return watch.Clients(primary=primary, fallback=fallback, plug=plug,
                             notifier=self.n)

    def test_power_off_posts(self):
        primary = FakeClient()
        watch.execute([watch.Action("power_off")], self.clients(primary),
                      self.settings, self.wcfg, snap())
        self.assertEqual(primary.posts, [("/machine/device_power/device",
                                          {"device": "_printer_plug",
                                           "action": "off"})])
        self.assertEqual(self.n.sent, [])

    def test_power_off_via_fallback(self):
        primary, fallback = FakeClient(), FakeClient()
        watch.execute([watch.Action("power_off")], self.clients(primary, fallback),
                      self.settings, self.wcfg, snap(via_fallback=True))
        self.assertEqual(primary.posts, [])
        self.assertEqual(len(fallback.posts), 1)

    def test_power_off_failure_warns(self):
        class Failing(FakeClient):
            def post(self, path, params=None):
                raise MoonrakerError(path + ": HTTP 500")
        with self.assertLogs("k1pi.watch", "WARNING"):
            watch.execute([watch.Action("power_off")], self.clients(Failing()),
                          self.settings, self.wcfg, snap())
        self.assertEqual(self.n.sent, [("K1 Max", "Auto power-off failed", "warn")])

    def test_power_off_lost_reply_but_plug_off(self):
        class Failing(FakeClient):
            def post(self, path, params=None):
                raise MoonrakerError(path + ": ConnectionResetError")
        p = Plug(PlugConfig.from_env({"K1PI_PLUG_STATUS_URL": "http://plug.test/s"}),
                 FakeOpener(b'{"POWER":"OFF"}'))
        watch.execute([watch.Action("power_off")], self.clients(Failing(), plug=p),
                      self.settings, self.wcfg, snap())
        self.assertEqual(self.n.sent, [])

    def test_notify_and_hooks(self):
        seen = []

        def hook(action, settings):
            seen.append(action.kind)
            if action.kind == "filament_key":
                return [watch.Action("notify", "K1 Max", "spool linked", "info")]
            return []

        def broken(action, settings):
            raise RuntimeError("boom")

        with mock.patch.object(watch, "HOOKS", [broken, hook]):
            with self.assertLogs("k1pi.watch", "WARNING"):
                watch.execute([watch.Action("notify", "K1 Max", "hello", "warn"),
                               watch.Action("print_started", data={"filename": "a"}),
                               watch.Action("filament_key", data={"key": "k"})],
                              self.clients(FakeClient()), self.settings, self.wcfg,
                              snap())
        self.assertEqual(seen, ["print_started", "filament_key"])
        self.assertEqual(self.n.sent, [("K1 Max", "hello", "warn"),
                                       ("K1 Max", "spool linked", "info")])


class TestSilence(unittest.TestCase):
    def test_read_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "silence-until")
            self.assertFalse(watch.read_silence(path, now=1000.0))
            with open(path, "w") as f:
                f.write("2000\n")
            self.assertTrue(watch.read_silence(path, now=1000.0))
            self.assertFalse(watch.read_silence(path, now=2000.0))
            with open(path, "w") as f:
                f.write("garbage")
            self.assertFalse(watch.read_silence(path, now=1000.0))

    def test_parse_duration(self):
        self.assertEqual(watch.parse_duration("2h"), 7200)
        self.assertEqual(watch.parse_duration("30m"), 1800)
        self.assertEqual(watch.parse_duration("45s"), 45)
        self.assertEqual(watch.parse_duration("90"), 90)
        self.assertEqual(watch.parse_duration("0"), 0)
        for bad in ("", "-1h", "2d", "h", "1.5h"):
            with self.assertRaises(ValueError):
                watch.parse_duration(bad)

    def test_main_silence_writes_and_clears(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sub", "silence-until")
            with mock.patch.object(watch, "SILENCE_FILE", path), \
                    mock.patch.object(watch, "_time", lambda: 1000.0), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(watch.main(["--silence", "30m"], environ={}), 0)
                self.assertTrue(watch.read_silence(path, now=2799.0))
                self.assertFalse(watch.read_silence(path, now=2801.0))
                self.assertEqual(watch.main(["--silence", "0"], environ={}), 0)
                self.assertFalse(os.path.exists(path))
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    watch.main(["--silence", "soon"], environ={})


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class TestMain(unittest.TestCase):
    def patched(self, clients):
        clock = Clock()
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        return clock, [
            mock.patch.object(watch, "FACTORY", lambda settings, environ: clients),
            mock.patch.object(watch, "_monotonic", clock.monotonic),
            mock.patch.object(watch, "_sleep", clock.sleep),
            mock.patch.object(watch, "SILENCE_FILE", os.path.join(tmp, "none")),
        ]

    def test_once_sends_nothing(self):
        status = dict(STATUS, webhooks={"state": "shutdown",
                                        "state_message": "Timer too close"})
        primary = FakeClient(status)
        n = FakeNotifier()
        clients = watch.Clients(primary=primary, fallback=None, plug=None, notifier=n)
        clock, patches = self.patched(clients)
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            self.assertEqual(watch.main(["--once"], environ={}), 0)
        self.assertEqual(n.sent, [])
        self.assertEqual(primary.posts, [])
        self.assertEqual(len(primary.queries), 1)
        text = out.getvalue()
        self.assertIn('"klippy_state": "shutdown"', text)
        self.assertIn("Timer too close", text)  # the action is shown, not sent

    def test_duration_loop_sends(self):
        status = dict(STATUS, webhooks={"state": "shutdown", "state_message": "x"})
        primary = FakeClient(status)
        n = FakeNotifier()
        clients = watch.Clients(primary=primary, fallback=None, plug=None, notifier=n)
        clock, patches = self.patched(clients)
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            self.assertEqual(watch.main(["--duration", "30"],
                                        environ={"K1PI_POLL_S": "10"}), 0)
        self.assertEqual(len(primary.queries), 4)
        self.assertEqual(clock.sleeps, [10, 10, 10])
        self.assertEqual(len(n.sent), 1)
        self.assertEqual(n.sent[0][2], "error")

    def test_loop_survives_errors(self):
        class Exploding(FakeClient):
            calls = 0

            def query(self, objects):
                Exploding.calls += 1
                if Exploding.calls == 1:
                    raise RuntimeError("unexpected")
                return STATUS
        clients = watch.Clients(primary=Exploding(), fallback=None, plug=None,
                                notifier=FakeNotifier())
        clock, patches = self.patched(clients)
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            with self.assertLogs("k1pi.watch", "ERROR") as cm:
                self.assertEqual(watch.main(["--duration", "10"], environ={}), 0)
        self.assertNotIn("unexpected", "\n".join(cm.output))
        self.assertEqual(Exploding.calls, 2)

    def test_snapshot_json_has_no_settings(self):
        env = {"K1PI_NOTIFY": "ntfy", "K1PI_NTFY_URL": "https://ntfy.sh/zz-hidden-topic"}
        clients = watch.Clients(primary=FakeClient(STATUS), fallback=None,
                                plug=None, notifier=FakeNotifier())
        clock, patches = self.patched(clients)
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            watch.main(["--once"], environ=env)
        self.assertNotIn("zz-hidden-topic", out.getvalue())
        json.loads(out.getvalue().split("\n", 1)[0])


if __name__ == "__main__":
    unittest.main()
