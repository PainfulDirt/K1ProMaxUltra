"""Tests of custom/k1max-lib.sh, sourced with K1MAX_SOURCE_ONLY=1 against a
fake root (tests/ops_fixture.py). Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_lib.py'
"""
import os
import subprocess
import tempfile
import time
import unittest

from tests.ops_fixture import (SHELL, FakeMoonraker, FakeRoot, sh_snippet)


class LibTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fr = FakeRoot(self._tmp.name)
        self.fr.custom_copy([])

    def tearDown(self):
        self._tmp.cleanup()

    def sh(self, code, **kw):
        return sh_snippet(self.fr, code, **kw)


class TestMoonraker(LibTest):
    def test_print_state_reads_moonraker(self):
        self.fr.write("/fake/print_state", "printing")
        with FakeMoonraker(self.fr):
            res = self.sh("k1_print_state")
        self.assertEqual(res.stdout.strip(), "printing")

    def test_print_state_unknown_when_down(self):
        res = self.sh("k1_print_state",
                      env=self.fr.env(K1MAX_MOONRAKER="http://127.0.0.1:9"))
        self.assertEqual(res.stdout.strip(), "unknown")

    def test_klippy_state_one_line(self):
        self.fr.write("/fake/klippy_state", "error | mcu\nprotocol error")
        with FakeMoonraker(self.fr):
            res = self.sh("k1_klippy_state")
        self.assertEqual(res.stdout.strip(), "error | mcu protocol error")

    def test_klippy_state_down(self):
        res = self.sh("k1_klippy_state")
        self.assertEqual(res.stdout.strip(), "down")

    def test_idle_states(self):
        res = self.sh("for s in standby complete cancelled error printing "
                      "paused unknown; do k1_idle $s && echo $s; done")
        self.assertEqual(res.stdout.split(),
                         ["standby", "complete", "cancelled", "error"])

    def test_say_strips_quotes(self):
        with FakeMoonraker(self.fr) as mr:
            res = self.sh("k1_say \"it's ok\"; echo rc=$?")
        self.assertIn("rc=0", res.stdout)
        self.assertEqual(mr.scripts, ["RESPOND TYPE=command MSG='its ok'"])

    def test_say_never_fails_when_down(self):
        res = self.sh("k1_say hello; echo rc=$?")
        self.assertIn("rc=0", res.stdout)


class TestLock(LibTest):
    def test_lock_excludes_second_holder(self):
        shell = [SHELL]
        script = os.path.join(self.fr.tmp, "holder.sh")
        with open(script, "w") as f:
            f.write('K1MAX_SOURCE_ONLY=1\n. "%s"\nk1_init\n'
                    'k1_lock ops && echo locked\nsleep 2\nk1_unlock ops\n'
                    % self.fr.custom("k1max-lib.sh"))
        holder = subprocess.Popen(shell + [script], env=self.fr.env(),
                                  stdout=subprocess.PIPE,
                                  universal_newlines=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            res = self.sh("k1_lock ops; echo rc=$?")
            self.assertIn("rc=1", res.stdout)
        finally:
            holder.wait(10)
            holder.stdout.close()
        self.assertFalse(self.fr.exists("/tmp/k1max-ops.lock"))
        res = self.sh("k1_lock ops; echo rc=$?; k1_unlock ops")
        self.assertIn("rc=0", res.stdout)

    def test_lock_takes_over_stale_pid(self):
        self.fr.write("/tmp/k1max-ops.lock/pid", "999999\n")
        res = self.sh("k1_lock ops; echo rc=$?; echo pid=$$")
        out = res.stdout.split()
        self.assertIn("rc=0", out)
        pid = [w for w in out if w.startswith("pid=")][0][4:]
        self.assertEqual(self.fr.read("/tmp/k1max-ops.lock/pid").strip(), pid)

    def test_unlock_only_own_lock(self):
        self.fr.write("/tmp/k1max-ops.lock/pid", "1\n")
        self.sh("k1_unlock ops")
        self.assertTrue(self.fr.exists("/tmp/k1max-ops.lock"))


class TestFiles(LibTest):
    def test_keep_last_keeps_newest_by_name(self):
        base = "/usr/data/backups/"
        for i in range(1, 6):
            os.makedirs(self.fr.path(base + "k1max-update-2026120%d" % i))
        pfx = self.fr.path(base + "k1max-update-")
        res = self.sh('k1_keep_last 2 1 "%s"' % pfx)
        self.assertEqual(res.stdout.count("would delete"), 3)
        self.assertEqual(len(os.listdir(self.fr.path(base))), 5)
        res = self.sh('k1_keep_last 2 0 "%s"' % pfx)
        self.assertEqual(res.stdout.count("deleted"), 3)
        self.assertEqual(sorted(os.listdir(self.fr.path(base))),
                         ["k1max-update-20261204", "k1max-update-20261205"])

    def test_keep_last_names_with_spaces(self):
        base = "/usr/data/"
        os.makedirs(self.fr.path(base + "deploy-backup-a b"))
        os.makedirs(self.fr.path(base + "deploy-backup-c d"))
        self.sh('k1_keep_last 1 0 "%s"' % self.fr.path(base + "deploy-backup-"))
        left = [n for n in os.listdir(self.fr.path(base))
                if n.startswith("deploy-backup-")]
        self.assertEqual(left, ["deploy-backup-c d"])

    def test_keep_last_nothing_matches(self):
        res = self.sh('k1_keep_last 2 0 "%s"; echo rc=$?'
                      % self.fr.path("/usr/data/none-"))
        self.assertEqual(res.stdout.strip(), "rc=0")

    def test_free_mb_override(self):
        res = self.sh('k1_free_mb "$DATA"', env=self.fr.env(K1MAX_FREE_MB=42))
        self.assertEqual(res.stdout.strip(), "42")

    def test_free_mb_from_df(self):
        res = self.sh('k1_free_mb "$DATA"')
        self.assertRegex(res.stdout.strip(), r"^[0-9]+$")

    def test_run_timeout_kills(self):
        t0 = time.time()
        res = self.sh("k1_run_timeout 1 sleep 10; echo rc=$?")
        self.assertLess(time.time() - t0, 3)
        self.assertIn("rc=143", res.stdout)

    def test_run_timeout_kills_niced_command(self):
        # review finding 8: with k1_nice the watchdog must kill the command
        # itself, not only a wrapper subshell, so no orphan outlives it
        pidf = os.path.join(self.fr.tmp, "cmd.pid")
        res = self.sh("k1_run_timeout 1 k1_nice sh -c 'echo $$ > \"%s\"; "
                      "exec sleep 10' > /dev/null 2>&1; echo rc=$?" % pidf)
        self.assertIn("rc=143", res.stdout)
        with open(pidf) as f:
            pid = int(f.read())
        alive = True
        for _ in range(20):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.1)
        if alive:
            os.kill(pid, 9)
        self.assertFalse(alive, "the niced command outlived the timeout: %d" % pid)

    def test_say_strips_klipper_specials(self):
        # review finding 9: ; # * end the arguments in Klipper, " and '
        # would break the quoting
        with FakeMoonraker(self.fr) as mr:
            self.sh("k1_say 'error | a;b#c*d \"e\"'")
        self.assertEqual(mr.scripts,
                         ["RESPOND TYPE=command MSG='error | a b c d e'"])

    def test_run_timeout_passes_status(self):
        res = self.sh("k1_run_timeout 5 sh -c 'exit 3'; echo rc=$?")
        self.assertIn("rc=3", res.stdout)

    def test_clock_ok(self):
        res = self.sh("k1_clock_ok; echo rc=$?", env=self.fr.env(K1MAX_NOW=0))
        self.assertIn("rc=1", res.stdout)
        res = self.sh("k1_clock_ok; echo rc=$?")
        self.assertIn("rc=0", res.stdout)

    def test_log_appends_timestamped_line(self):
        self.sh('k1_log "$LOGS/x.log" first; k1_log "$LOGS/x.log" second')
        lines = self.fr.read("/usr/data/printer_data/logs/x.log").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[1], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d second$")

    def test_conf_get_does_not_execute(self):
        conf = self.fr.write("/usr/data/k1max/pi.env",
                             "PI_HOST=10.9.9.9\n$(touch pwned)\n"
                             "Q=\"quoted\"\n")
        res = self.sh('k1_conf_get "%s" PI_HOST x; k1_conf_get "%s" Q x; '
                      'k1_conf_get "%s" MISSING dflt; '
                      'k1_conf_get "%s" "a;b" dflt' % ((conf,) * 4))
        self.assertEqual(res.stdout.split(),
                         ["10.9.9.9", "quoted", "dflt", "dflt"])
        for d in (self.fr.tmp, self.fr.root, self.fr.home):
            self.assertFalse(os.path.exists(os.path.join(d, "pwned")))

    def test_init_paths(self):
        res = self.sh('echo "$C|$REPO|$CONFIG|$BACKUPS|$RUN|$POLL"')
        r = self.fr.root
        self.assertEqual(res.stdout.strip().split("|"), [
            self.fr.custom_dir, r + "/usr/data/pellcorp-overrides",
            r + "/usr/data/printer_data/config", r + "/usr/data/backups",
            r + "/tmp", "0"])


class TestNetEnv(unittest.TestCase):
    def test_net_env_has_contract_keys(self):
        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "custom", "k1max-net.env")
        with open(path) as f:
            pairs = dict(line.strip().split("=", 1) for line in f
                         if line.strip() and not line.startswith("#"))
        self.assertEqual(pairs, {
            "ETH0_ADDR": "192.168.50.2", "ETH0_PREFIX": "30",
            "HELPER_ADDR": "192.168.50.1", "LIDAR_BRIDGE_PORT": "7130",
            "LIDAR_SERVICE_PORT": "7131"})


if __name__ == "__main__":
    unittest.main()
