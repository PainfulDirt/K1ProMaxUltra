"""hotend_guard: hotend fan rpm and MCU temperature guard (FG1).

    python3 -I -m unittest discover -s tests -t . -p test_plugins_hotend_guard.py
"""
import unittest
from unittest import mock

from tests.klippy_stub import FakeConfig, FakePrinter, FakeObject
from tests.test_plugins_fakes import (FakeExtruder, FakeFan, FakeGCmd,
                                      FakeHeater, FakePrintStats,
                                      FakeTempSensor, ScriptedGCode, load)


class FakePauseResume:
    def __init__(self):
        self.sent = 0
        self.is_paused = False

    def send_pause_command(self):
        self.sent += 1

    def get_status(self, eventtime=None):
        return {"is_paused": self.is_paused}


class Rig:
    def __init__(self, speed=1.0, rpm=6000.0, state="printing", fan=True,
                 nozzle_mcu=40.0, mcu=40.0, options=None, notify=False):
        self.mod = load("hotend_guard")
        self.gcode = ScriptedGCode()
        self.printer = FakePrinter(gcode=self.gcode)
        self.reactor = self.printer.reactor
        self.heater = FakeHeater(220.0, 220.0)
        self.printer.add_object("extruder", FakeExtruder(self.heater))
        self.fan = FakeFan(speed, rpm)
        if fan:
            self.printer.add_object("heater_fan hotend", self.fan)
        self.nozzle_mcu = FakeTempSensor(nozzle_mcu)
        if nozzle_mcu is not None:
            self.printer.add_object("temperature_sensor nozzle_mcu_temp",
                                    self.nozzle_mcu)
        self.mcu = FakeTempSensor(mcu)
        if mcu is not None:
            self.printer.add_object("temperature_sensor mcu_temp", self.mcu)
        self.ps = FakePrintStats(state)
        self.printer.add_object("print_stats", self.ps)
        self.pr = FakePauseResume()
        self.printer.add_object("pause_resume", self.pr)
        if notify:
            self.printer.add_object("gcode_macro _NOTIFY",
                                    FakeObject("gcode_macro _NOTIFY"))
        opts = {"min_rpm": "1000"}
        opts.update(options or {})
        self.hg = self.mod.load_config(
            FakeConfig(opts, self.printer, name="hotend_guard"))
        self.printer.send_event("klippy:ready")

    def poll(self, n=1):
        for _ in range(n):
            self.reactor.advance(5.0)
            ret = self.hg._poll(self.reactor.monotonic())
        return ret

    def run_callbacks(self):
        cbs, self.reactor.callbacks = self.reactor.callbacks, []
        for cb, _ in cbs:
            cb(self.reactor.monotonic())

    def alarms(self):
        return [m for m in self.gcode.responses if m.startswith("!!")]

    def cmd(self, name, **params):
        self.gcode.commands[name](FakeGCmd(params, self.gcode))

    def status(self):
        return self.hg.get_status(self.reactor.monotonic())


class TestFan(unittest.TestCase):
    def test_timer_registered_at_ready(self):
        r = Rig()
        self.assertEqual(len(r.reactor.timers), 1)
        self.assertEqual(r.reactor.timers[0].waketime,
                         r.reactor.monotonic() + 5.0)

    def test_trip_after_three_bad_rpm(self):
        r = Rig(rpm=0.0)
        r.poll(3)          # grace poll + 2 bad
        self.assertEqual(r.heater.target_temp, 220.0)
        self.assertEqual(r.alarms(), [])
        r.poll()           # third bad reading
        self.assertEqual(r.heater.target_temp, 0.0)
        self.assertEqual(r.alarms(), [
            "!! Hotend guard: hotend fan below 1000 rpm (0 rpm) for 3 "
            "readings: extruder heater off, print paused"])
        r.run_callbacks()
        self.assertIn("PAUSE", r.gcode.async_lines)
        self.assertEqual(r.pr.sent, 1)
        self.assertEqual(r.heater.set_calls, [0.0, 0.0])
        self.assertTrue(r.status()["tripped"])

    def test_spinup_grace(self):
        r = Rig(speed=0.0, rpm=0.0)
        r.poll()           # fan off
        r.fan.speed = 1.0
        r.poll(3)          # grace, bad, bad
        self.assertEqual(r.alarms(), [])
        r.poll()           # poll 5
        self.assertEqual(len(r.alarms()), 1)

    def test_no_trip_when_fan_off(self):
        r = Rig(speed=0.0, rpm=0.0)
        r.poll(10)
        self.assertEqual(r.alarms(), [])
        self.assertEqual(r.heater.target_temp, 220.0)

    def test_fan_off_resets_count(self):
        r = Rig(rpm=0.0)
        r.poll(3)          # grace, bad, bad
        r.fan.speed = 0.0
        r.poll()
        r.fan.speed = 1.0
        r.poll(3)          # grace, bad, bad
        self.assertEqual(r.alarms(), [])

    def test_good_reading_resets(self):
        r = Rig(rpm=0.0)
        r.poll(3)          # grace, bad, bad
        r.fan.rpm = 6000.0
        r.poll()           # good
        r.fan.rpm = 0.0
        r.poll(2)          # bad, bad
        self.assertEqual(r.alarms(), [])
        self.assertEqual(r.status()["bad"]["rpm"], 2)

    def test_rpm_none_disables_rpm_check(self):
        r = Rig(rpm=None)
        self.assertTrue(any("fan check off" in m for m in r.gcode.responses),
                        r.gcode.responses)
        self.assertNotIn("rpm", r.status()["checks"])
        r.poll(10)
        self.assertEqual(r.alarms(), [])

    def test_rpm_appears_later(self):
        r = Rig(rpm=None)
        r.poll(2)
        r.fan.rpm = 0.0
        r.poll()            # check on; this poll is the grace poll
        self.assertIn("rpm", r.status()["checks"])
        self.assertTrue(any("fan check on" in m for m in r.gcode.responses))
        r.poll(2)
        self.assertEqual(r.alarms(), [])
        r.poll()
        self.assertEqual(len(r.alarms()), 1)

    def test_rpm_none_while_running_not_counted(self):
        r = Rig(rpm=0.0)
        r.poll(3)          # grace, bad, bad
        r.fan.rpm = None
        r.poll(5)
        self.assertEqual(r.alarms(), [])
        self.assertEqual(r.status()["bad"]["rpm"], 0)

    def test_no_fan_object(self):
        r = Rig(fan=False)
        self.assertTrue(any("fan check off" in m for m in r.gcode.responses))
        r.poll(5)
        self.assertEqual(r.alarms(), [])

    def test_once_per_incident(self):
        r = Rig(rpm=0.0)
        r.poll(4)
        self.assertEqual(len(r.alarms()), 1)
        r.poll(6)          # heater still off: the same incident
        self.assertEqual(len(r.alarms()), 1)
        r.pr.is_paused = True          # the PAUSE ran
        r.ps.state = "paused"
        r.poll()
        r.pr.is_paused = False         # RESUME, heated again: new incident
        r.ps.state = "printing"
        r.heater.target_temp = 220.0
        r.poll(3)
        self.assertEqual(len(r.alarms()), 2)

    def test_latch_kept_until_the_print_paused(self):
        # M4 finding 7: the PAUSE waits for the G-code mutex START_PRINT
        # holds; START_PRINT heating again meanwhile must not clear the
        # latch (no heater on/off cycles, no queued pauses)
        r = Rig(rpm=0.0)
        r.poll(4)
        self.assertEqual(len(r.alarms()), 1)
        self.assertEqual(len(r.reactor.callbacks), 1)
        for _ in range(5):
            r.heater.target_temp = 220.0   # START_PRINT's M109
            r.poll()
            self.assertEqual(r.heater.target_temp, 0.0)
        r.poll(6)
        self.assertEqual(len(r.alarms()), 1)
        self.assertEqual(len(r.reactor.callbacks), 1)

    def test_latch_cleared_by_heating_outside_a_print(self):
        r = Rig(rpm=0.0, state="standby")
        r.poll(4)
        self.assertEqual(len(r.alarms()), 1)
        r.heater.target_temp = 220.0
        r.poll(3)
        self.assertEqual(r.heater.target_temp, 0.0)
        self.assertEqual(len(r.alarms()), 2)

    def test_notify(self):
        r = Rig(rpm=0.0, notify=True)
        r.poll(4)
        r.run_callbacks()
        notes = [l for l in r.gcode.async_lines if l.startswith("_NOTIFY")]
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].endswith("LEVEL=error"), notes[0])
        self.assertEqual(notes[0].count('"'), 2)


class TestMcu(unittest.TestCase):
    def test_mcu_temp_trip(self):
        r = Rig(mcu=90.0)
        r.poll(3)
        self.assertEqual(r.heater.target_temp, 0.0)
        self.assertEqual(r.alarms(), [
            "!! Hotend guard: main MCU above 80 C (90.0 C) for 3 readings: "
            "extruder heater off, print paused"])
        self.assertEqual(r.status()["mcu_temp_peak"], 90.0)
        self.assertEqual(r.status()["mcu_temp"], 90.0)

    def test_nozzle_mcu_temp_trip(self):
        r = Rig(nozzle_mcu=85.0)
        r.poll(3)
        self.assertEqual(len(r.alarms()), 1)
        self.assertIn("toolhead MCU above 80 C (85.0 C)", r.alarms()[0])
        self.assertEqual(r.status()["nozzle_mcu_temp_peak"], 85.0)

    def test_peak_kept(self):
        r = Rig(nozzle_mcu=60.0)
        r.poll()
        r.nozzle_mcu.temp = 50.0
        r.poll()
        self.assertEqual(r.status()["nozzle_mcu_temp_peak"], 60.0)
        self.assertEqual(r.status()["nozzle_mcu_temp"], 50.0)

    def test_pause_only_when_printing(self):
        r = Rig(mcu=90.0, state="standby")
        r.poll(3)
        self.assertEqual(r.heater.target_temp, 0.0)
        self.assertEqual(r.alarms(), [
            "!! Hotend guard: main MCU above 80 C (90.0 C) for 3 readings: "
            "extruder heater off"])
        self.assertEqual(r.reactor.callbacks, [])
        r = Rig(mcu=90.0)
        r.poll(3)
        r.ps.state = "paused"       # paused meanwhile
        r.run_callbacks()
        self.assertNotIn("PAUSE", r.gcode.async_lines)
        self.assertEqual(r.pr.sent, 0)

    def test_missing_sensor_disables_check(self):
        r = Rig(mcu=None)
        self.assertTrue(any("mcu_temp" in m and "off" in m
                            for m in r.gcode.responses), r.gcode.responses)
        self.assertEqual(sorted(r.status()["checks"]),
                         ["nozzle_mcu_temp", "rpm"])
        r.poll(5)
        self.assertEqual(r.alarms(), [])


class TestCommands(unittest.TestCase):
    def test_test_command_dry_and_clear(self):
        r = Rig(rpm=6000.0)
        r.cmd("HOTEND_GUARD_TEST", MIN_RPM="100000", ACT="0")
        r.poll(4)
        would = [m for m in r.gcode.responses if "would" in m]
        self.assertEqual(len(would), 1, r.gcode.responses)
        self.assertTrue(would[0].startswith("Hotend guard (test): would "))
        self.assertEqual(r.heater.target_temp, 220.0)
        self.assertEqual(r.heater.set_calls, [])
        self.assertEqual(r.alarms(), [])
        self.assertEqual(r.reactor.callbacks, [])
        r.cmd("HOTEND_GUARD_TEST", CLEAR="1")
        r.poll(6)
        self.assertEqual(len([m for m in r.gcode.responses if "would" in m]),
                         1)
        self.assertEqual(r.alarms(), [])

    def test_test_command_acts(self):
        r = Rig(mcu=50.0)
        r.cmd("HOTEND_GUARD_TEST", MCU_TEMP_MAX="45")
        r.poll(3)
        self.assertEqual(r.heater.target_temp, 0.0)
        self.assertEqual(len(r.alarms()), 1)

    def test_test_command_bad_value(self):
        r = Rig()
        with self.assertRaises(r.printer.command_error):
            r.cmd("HOTEND_GUARD_TEST", MIN_RPM="-5")

    def test_status_command(self):
        r = Rig()
        r.poll()
        r.cmd("HOTEND_GUARD_STATUS")
        self.assertTrue(any(m.startswith("Hotend guard:")
                            for m in r.gcode.responses), r.gcode.responses)

    def test_status_fields(self):
        r = Rig()
        r.poll()
        st = r.status()
        for k in ("rpm", "fan_speed", "nozzle_mcu_temp", "mcu_temp",
                  "nozzle_mcu_temp_peak", "mcu_temp_peak", "bad", "checks",
                  "tripped"):
            self.assertIn(k, st)
        self.assertEqual(st["rpm"], 6000.0)
        self.assertEqual(st["fan_speed"], 1.0)
        self.assertFalse(st["tripped"])

    def test_timer_never_raises(self):
        r = Rig()
        r.printer.objects["print_stats"] = None
        r.fan.get_status = mock.Mock(side_effect=RuntimeError("boom"))
        with mock.patch.object(r.mod.logging, "exception"):
            now = r.reactor.monotonic()
            self.assertEqual(r.hg._poll(now), now + 5.0)

    def test_heater_off_failure_still_reports(self):
        r = Rig(mcu=90.0)
        r.heater.set_temp = mock.Mock(side_effect=RuntimeError("x"))
        with mock.patch.object(r.mod.logging, "exception"):
            r.poll(3)
        self.assertEqual(len(r.alarms()), 1)

    def test_config_limits(self):
        mod = load("hotend_guard")
        from tests.klippy_stub import error
        for opts in ({"min_rpm": "0"}, {"bad_readings": "0"},
                     {"poll_interval": "0.5"}):
            with self.assertRaises(error):
                mod.load_config(FakeConfig(opts, FakePrinter(),
                                           name="hotend_guard"))


if __name__ == "__main__":
    unittest.main()
