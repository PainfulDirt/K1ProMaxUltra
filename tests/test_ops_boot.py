"""Tests of custom/k1max-boot.sh (O8, O9, O13) against a fake root.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_boot.py'
"""
import os
import tempfile
import time
import unittest

from tests.ops_fixture import (CUSTOM_SRC, FakeRoot, file_mode, git, run_sh,
                               sh_snippet)

PLUG = "/usr/data/klipper/klippy/plugins"
CT = "/etc/crontabs/root"
OUR_CRON = ("0 4 * * * /usr/data/pellcorp-overrides/custom/check-updates.sh"
            " > /dev/null 2>&1")
CLEANUP_CRON = ("30 * * * * /usr/data/pellcorp-overrides/custom/cleanup.sh"
                " --daily > /dev/null 2>&1")
PLUGINS = ("twist_touch nozzle_growth keep_out lidar lidar_serial nozzle_wipe"
           " flush_monitor probe_retry filament_store start_report bed_screw_watch hotend_guard"
           " lidar_checks shaper_remote phase_remote chopper_tune").split()


class BootTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        fr = self.fr = FakeRoot(self._tmp.name)
        fr.custom_copy(["k1max-boot.sh", "S54k1max", "crontab",
                        "k1max-net.env", "phase_correction.cfg",
                        "prepush-scan.sh"])
        os.makedirs(fr.path(PLUG))
        os.makedirs(fr.path("/usr/data/klipper/klippy/extras"))
        for p in PLUGINS:
            fr.write(fr.custom(p + ".py").replace(fr.root, ""), "# %s\n" % p)
        for p in ("lidar-bridge.py", "lidar-direct.py"):
            fr.write(fr.custom(p).replace(fr.root, ""), "# daemon\n")
        fr.stub("check-updates", path=self.cpath("check-updates.sh"))
        fr.stub("power-on", path=self.cpath("power-on.sh"))
        fr.stub("lidar-start", path=self.cpath("lidar-start.sh"))
        fr.stub("ip", 'case "$*" in *"addr show"*) cat "%s" 2> /dev/null ;; '
                'esac\nexit 0' % fr.path("/fake/eth0"))
        fr.stub("ifconfig", 'case "$*" in "") cat "%s" 2> /dev/null ;; '
                'eth0) cat "%s" 2> /dev/null ;; esac\nexit 0'
                % (fr.path("/fake/ifconfig"), fr.path("/fake/ifconfig")))
        fr.stub("pidof", "exit 1")
        fr.write("/usr/data/printer_data/config/start_end.cfg",
                 "[output_pin Bed_Warp_Stabilisation]\npin: x\nvalue: 1\n"
                 "[gcode_macro FOO]\nvalue: 1\n")

    def tearDown(self):
        self._tmp.cleanup()

    def cpath(self, name):
        return self.fr.custom(name).replace(self.fr.root, "")

    def boot(self, *args):
        return run_sh(self.fr.custom("k1max-boot.sh"), list(args),
                      self.fr.env(), cwd=self.fr.tmp)

    def fn(self, code):
        return sh_snippet(self.fr, 'K1MAX_SOURCE_ONLY=1 . "%s"\nk1_init\n'
                          'PLUG=$KLIPPER/klippy/plugins\n%s'
                          % (self.fr.custom("k1max-boot.sh"), code),
                          in_custom=True)

    def link(self, name):
        p = self.fr.path(PLUG + "/" + name)
        return os.readlink(p) if os.path.islink(p) else None

    def log(self):
        p = "/usr/data/printer_data/logs/k1max_boot.log"
        return self.fr.read(p) if self.fr.exists(p) else ""

    def pc_install(self, motion_queuing=True, profile=False):
        os.makedirs(self.fr.path("/usr/data/phase-correction/phase_correction"))
        if motion_queuing:
            self.fr.write("/usr/data/klipper/klippy/extras/motion_queuing.py",
                          "#\n")
        if profile:
            self.fr.write("/usr/data/printer_data/config/phase_correction/"
                          "profile.json", "{}\n")


class TestLinks(BootTest):
    def test_links_only_listed_plugins(self):
        plug = self.fr.path(PLUG)
        os.symlink(self.fr.custom("lidar-bridge.py"),
                   os.path.join(plug, "lidar-bridge.py"))
        os.symlink("/somewhere/else/foo.py", os.path.join(plug, "foo.py"))
        res = self.boot("links")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.link("lidar.py"), self.fr.custom("lidar.py"))
        self.assertEqual(self.link("lidar_serial.py"),
                         self.fr.custom("lidar_serial.py"))
        self.assertIsNone(self.link("lidar-bridge.py"))
        self.assertIsNone(self.link("lidar-direct.py"))
        self.assertFalse(os.path.lexists(os.path.join(plug, "lidar-bridge.py")))
        self.assertEqual(self.link("foo.py"), "/somewhere/else/foo.py")

    def test_new_w2_plugins_linked(self):
        self.boot("links")
        for p in ("bed_screw_watch.py", "hotend_guard.py", "lidar_checks.py"):
            self.assertEqual(self.link(p), self.fr.custom(p))

    def test_missing_listed_plugin_warns(self):
        os.remove(self.fr.custom("bed_screw_watch.py"))
        res = self.boot("links")
        self.assertEqual(res.returncode, 0)
        self.assertIn("WARN plugin bed_screw_watch.py missing", res.stdout)
        self.assertIn("WARN plugin bed_screw_watch.py missing", self.log())
        self.assertIsNone(self.link("bed_screw_watch.py"))

    def test_plugin_list_line(self):
        with open(os.path.join(CUSTOM_SRC, "k1max-boot.sh")) as f:
            lines = [l for l in f if l.startswith("PLUGINS=")]
        self.assertEqual(lines, ['PLUGINS="%s"\n' % " ".join(PLUGINS)])

    def test_phase_correction_on_off(self):
        self.pc_install(profile=True)
        res = self.boot("links")
        self.assertEqual(self.link("phase_correction"),
                         self.fr.path("/usr/data/phase-correction/"
                                      "phase_correction"))
        cfg = self.fr.path("/usr/data/k1max/phase_correction.cfg")
        self.assertEqual(os.readlink(cfg),
                         self.fr.custom("phase_correction.cfg"))
        self.assertNotIn("no profile", res.stdout)
        os.rmdir(self.fr.path("/usr/data/phase-correction/phase_correction"))
        res = self.boot("links")
        self.assertIsNone(self.link("phase_correction"))
        self.assertFalse(os.path.lexists(cfg))
        self.assertIn("phase correction not installed: [phase_correction] "
                      "left out", res.stdout)

    def test_phase_correction_needs_motion_queuing(self):
        self.pc_install(motion_queuing=False)
        self.boot("links")
        self.assertFalse(self.fr.exists("/usr/data/k1max/phase_correction.cfg"))
        self.assertIsNone(self.link("phase_correction"))

    def test_phase_correction_warns_without_profile(self):
        self.pc_install()
        res = self.boot("links")
        self.assertIn("WARN phase correction has no profile: run "
                      "PHASE_CORRECTION_CALIBRATE", res.stdout)

    def test_phase_correction_cfg(self):
        with open(os.path.join(CUSTOM_SRC, "phase_correction.cfg")) as f:
            lines = f.read().splitlines()
        self.assertTrue(lines[0].startswith("#") and lines[1].startswith("#"))
        self.assertEqual(lines[2:5], ["[phase_correction]",
                                     "steppers: stepper_x, stepper_y",
                                     "compression_error: 0.00001"])
        # in the same file: without the plugin its section must not load
        self.assertIn("[phase_remote]", lines[5:])

    def test_s54_and_bed_warp_preserved(self):
        self.fr.write("/etc/init.d/S54k1max", "old\n")
        self.boot("links")
        self.assertEqual(self.fr.read("/etc/init.d/S54k1max"),
                         self.fr.read(self.cpath("S54k1max")))
        self.assertEqual(file_mode(self.fr.path("/etc/init.d/S54k1max")),
                         0o755)
        se = self.fr.read("/usr/data/printer_data/config/start_end.cfg")
        self.assertIn("[output_pin _Bed_Warp_Stabilisation]\npin: x\n"
                      "value: 0\n", se)
        self.assertIn("[gcode_macro FOO]\nvalue: 1\n", se)

    def test_hook_installed(self):
        repo = self.fr.path("/usr/data/pellcorp-overrides")
        git(repo, "init", "-q")
        res = self.boot("links")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        hook = os.path.join(repo, ".git", "hooks", "pre-push")
        self.assertEqual(file_mode(hook), 0o755)
        with open(hook) as f:
            self.assertIn("prepush-scan.sh", f.read())

    def test_no_hook_without_git(self):
        res = self.boot("links")
        self.assertEqual(res.returncode, 0)
        self.assertFalse(self.fr.exists("/usr/data/pellcorp-overrides/.git"))


class TestCheck(BootTest):
    def test_check_mode(self):
        res = self.boot("check")
        self.assertEqual(res.returncode, 1)
        self.assertIn("FAIL", res.stdout)
        self.boot("links")
        res = self.boot("check")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertNotIn("FAIL", res.stdout)
        self.assertIn("OK plugin links (16)", res.stdout)

    def test_check_finds_stale_link_and_changes_nothing(self):
        self.boot("links")
        stale = os.path.join(self.fr.path(PLUG), "lidar-direct.py")
        os.symlink(self.fr.custom("lidar-direct.py"), stale)
        res = self.boot("check")
        self.assertEqual(res.returncode, 1)
        self.assertIn("FAIL stale plugin links: lidar-direct.py", res.stdout)
        self.assertTrue(os.path.islink(stale))

    def test_check_phase_consistency(self):
        self.boot("links")
        self.pc_install(profile=True)
        res = self.boot("check")
        self.assertEqual(res.returncode, 1)
        self.assertIn("FAIL phase correction installed but not linked",
                      res.stdout)
        self.assertFalse(self.fr.exists("/usr/data/k1max/phase_correction.cfg"))

    def test_check_s54(self):
        self.boot("links")
        self.fr.write("/etc/init.d/S54k1max", "old\n")
        res = self.boot("check")
        self.assertEqual(res.returncode, 1)
        self.assertIn("FAIL /etc/init.d/S54k1max", res.stdout)


class TestCron(BootTest):
    def test_cron_merge_idempotent(self):
        self.fr.write(CT, "15 3 * * * /usr/bin/foreign\n"
                      "0 5 * * * /usr/data/pellcorp-overrides/custom/"
                      "check-updates.sh\n"
                      "1 1 * * * /usr/data/pellcorp-overrides/custom/old.sh\n")
        self.fn("do_cron")
        first = self.fr.read(CT)
        lines = first.splitlines()
        self.assertEqual(lines.count("15 3 * * * /usr/bin/foreign"), 1)
        self.assertEqual([l for l in lines if "pellcorp-overrides" in l],
                         [OUR_CRON, CLEANUP_CRON])
        self.assertNotIn("#", first)
        self.fn("do_cron")
        self.assertEqual(self.fr.read(CT), first)
        self.assertEqual(self.fr.read("/etc/crontabs/cron.update"), "root\n")
        self.assertEqual(len(self.fr.calls("crond")), 2)   # pidof finds none

    def test_cron_command_alone(self):
        # local/deploy.sh: a new crontab without waiting for the next boot
        res = self.boot("cron")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn(CLEANUP_CRON, self.fr.read(CT))
        self.assertEqual(self.fr.calls("ip"), [])

    def test_crontab_header(self):
        with open(os.path.join(CUSTOM_SRC, "crontab")) as f:
            text = f.read()
        self.assertTrue(text.startswith(
            "# K1 Max jobs, merged into root's crontab by k1max-boot.sh\n"))
        self.assertIn(OUR_CRON + "\n", text)
        self.assertIn(CLEANUP_CRON + "\n", text)


class TestEth0(BootTest):
    def test_eth0_added_once(self):
        self.fn("do_eth0")
        adds = [c for c in self.fr.calls("ip") if "addr add" in c]
        self.assertEqual(adds, ["addr add 192.168.50.2/30 dev eth0"])
        self.assertIn("link set eth0 up", self.fr.calls("ip"))
        self.fr.write("/fake/eth0", "2: eth0: <UP>\n    inet 192.168.50.2/30 "
                      "scope global eth0\n")
        self.fn("do_eth0")
        adds = [c for c in self.fr.calls("ip") if "addr add" in c]
        self.assertEqual(len(adds), 1)

    def test_eth0_ifconfig_alias(self):
        os.remove(os.path.join(self.fr.stubs, "ip"))
        self.fr.write("/fake/ifconfig", "eth0  Link encap:Ethernet\n"
                      "      inet addr:10.0.1.28  Mask:255.255.255.0\n")
        self.fn("do_eth0")
        self.assertIn("eth0:k1 192.168.50.2 netmask 255.255.255.252 up",
                      self.fr.calls("ifconfig"))

    def test_eth0_ifconfig_plain_and_present(self):
        os.remove(os.path.join(self.fr.stubs, "ip"))
        self.fn("do_eth0")
        self.assertIn("eth0 192.168.50.2 netmask 255.255.255.252 up",
                      self.fr.calls("ifconfig"))
        self.fr.write("/fake/ifconfig", "eth0:k1  Link encap:Ethernet\n"
                      "      inet addr:192.168.50.2  Mask:255.255.255.252\n")
        before = len(self.fr.calls("ifconfig"))
        self.fn("do_eth0")
        self.assertFalse([c for c in self.fr.calls("ifconfig")[before:]
                          if "netmask" in c])

    def test_prefix_mask(self):
        res = self.fn("prefix_mask 30; prefix_mask 24; prefix_mask 0; "
                      "prefix_mask 32; prefix_mask 20")
        self.assertEqual(res.stdout.split(),
                         ["255.255.255.252", "255.255.255.0", "0.0.0.0",
                          "255.255.255.255", "255.255.240.0"])


class TestAll(BootTest):
    def test_all_runs_everything_in_order(self):
        res = self.boot()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.link("lidar.py"), self.fr.custom("lidar.py"))
        self.assertIn(OUR_CRON, self.fr.read(CT))
        self.assertTrue(self.fr.calls("ip"))
        for _ in range(50):
            if (self.fr.calls("check-updates") and
                    self.fr.calls("lidar-start")):
                break
            time.sleep(0.1)
        self.assertEqual(self.fr.calls("check-updates"), ["--boot"])
        self.assertEqual(self.fr.calls("lidar-start"), [""])
        for _ in range(50):
            if self.fr.calls("power-on"):
                break
            time.sleep(0.1)
        self.assertEqual(self.fr.calls("power-on"), [""])

    def test_usage(self):
        self.assertEqual(self.boot("bogus").returncode, 2)


if __name__ == "__main__":
    unittest.main()
