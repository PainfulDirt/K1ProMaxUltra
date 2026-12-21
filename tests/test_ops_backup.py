"""Tests of custom/backup-printer-cfg.sh (FG17, Calibration-save contract):
always exit 0, within 60 s, one output line.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_backup.py'
"""
import os
import re
import tempfile
import time
import unittest

from tests.ops_fixture import FakeRoot, file_mode, run_sh

CFG = "/usr/data/printer_data/config"
BK = "/usr/data/backups/printer-cfg"
KEY = "/usr/data/.ssh/k1max_pi_ecdsa"
LINE = re.compile(r"^backup_printer_cfg: local (ok \(.+\)|failed), "
                  r"pi (ok|failed \(.+\)|skipped \(.+\))$")


class BackupTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        fr = self.fr = FakeRoot(self._tmp.name)
        fr.custom_copy(["backup-printer-cfg.sh", "k1max-net.env"])
        fr.write(CFG + "/printer.cfg", "[printer]\nkinematics: corexy\n")
        fr.write(CFG + "/variables.cfg", "[Variables]\nx = 1\n")
        fake = fr.path("/fake")
        # dbclient: records its argv (calls/dbclient) and saves stdin
        fr.stub("dbclient", 'n=$(wc -l < "%s/../calls/dbclient")\n'
                'cat > "%s/dbclient_stdin_$n"\n'
                '[ -f "%s/dbclient_hang" ] && exec sleep 300\nexit 0'
                % (fake, fake, fake))

    def tearDown(self):
        self._tmp.cleanup()

    def run_backup(self, args=(), timeout=60, **env):
        t0 = time.time()
        res = run_sh(self.fr.custom("backup-printer-cfg.sh"), list(args),
                     self.fr.env(**env), timeout=timeout, cwd=self.fr.tmp)
        res.elapsed = time.time() - t0
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lines = res.stdout.splitlines()
        self.assertEqual(len(lines), 1, res.stdout)
        self.assertRegex(lines[0], LINE)
        return res

    def backups(self, prefix):
        d = self.fr.path(BK)
        return sorted(n for n in os.listdir(d) if n.startswith(prefix)) \
            if os.path.isdir(d) else []

    def with_key(self):
        self.fr.write(KEY, "not read by the script\n", mode=0o600)


class TestLocal(BackupTest):
    def test_local_copy_always(self):
        res = self.run_backup()
        pr = self.backups("printer-")
        va = self.backups("variables-")
        self.assertEqual(len(pr), 1)
        self.assertEqual(len(va), 1)
        self.assertRegex(pr[0], r"^printer-\d{8}-\d{6}\.cfg$")
        self.assertEqual(self.fr.read(BK + "/" + pr[0]),
                         self.fr.read(CFG + "/printer.cfg"))
        self.assertEqual(self.fr.read(BK + "/" + va[0]),
                         self.fr.read(CFG + "/variables.cfg"))
        self.assertEqual(file_mode(self.fr.path(BK + "/" + pr[0])), 0o600)
        self.assertIn("local ok (", res.stdout)
        self.assertIn("pi skipped (not configured)", res.stdout)
        self.assertEqual(self.fr.calls("dbclient"), [])

    def test_no_pi_option(self):
        self.with_key()
        res = self.run_backup(["--no-pi"])
        self.assertIn("pi skipped (--no-pi)", res.stdout)
        self.assertEqual(self.fr.calls("ping"), [])


class TestPi(BackupTest):
    def test_pi_copy_via_dbclient(self):
        self.with_key()
        res = self.run_backup()
        self.assertIn("pi ok", res.stdout)
        calls = self.fr.calls("dbclient")
        self.assertEqual(len(calls), 2)
        ts = self.backups("printer-")[0][len("printer-"):-len(".cfg")]
        first = calls[0]
        self.assertIn("-y -i %s k1backup@192.168.50.1 " % self.fr.path(KEY),
                      first)
        self.assertTrue(first.endswith(
            "mkdir -p k1max-cfg && cat > k1max-cfg/printer-%s.cfg" % ts),
            first)
        self.assertTrue(calls[1].endswith("variables-%s.cfg" % ts))
        self.assertEqual(self.fr.read("/fake/dbclient_stdin_1"),
                         self.fr.read(CFG + "/printer.cfg"))
        self.assertEqual(self.fr.read("/fake/dbclient_stdin_2"),
                         self.fr.read(CFG + "/variables.cfg"))
        self.assertEqual(self.fr.calls("ping"),
                         ["-c 1 -W 2 192.168.50.1"])

    def test_pi_unreachable(self):
        self.with_key()
        self.fr.stub("ping", "exit 1")
        res = self.run_backup()
        self.assertIn("pi failed (unreachable)", res.stdout)
        self.assertIn("local ok", res.stdout)
        self.assertEqual(self.fr.calls("dbclient"), [])

    def test_dbclient_error(self):
        self.with_key()
        self.fr.stub("dbclient", "exit 255")
        res = self.run_backup()
        self.assertIn("pi failed (", res.stdout)

    def test_dbclient_hang_cut(self):
        self.with_key()
        self.fr.write("/fake/dbclient_hang", "")
        res = self.run_backup(K1MAX_PI_TIMEOUT="1")
        self.assertLess(res.elapsed, 5)
        self.assertIn("pi failed (timeout)", res.stdout)

    def test_both_calls_hang_within_budget(self):
        self.with_key()
        self.fr.write("/fake/dbclient_hang", "")
        res = self.run_backup(K1MAX_PI_TIMEOUT="2")
        self.assertLess(res.elapsed, 2 * 2 + 4)
        self.assertIn("pi failed (timeout)", res.stdout)

    def test_worst_case_exit0_within_60s(self):
        self.with_key()
        os.remove(self.fr.path(CFG + "/printer.cfg"))
        os.remove(self.fr.path(CFG + "/variables.cfg"))
        self.fr.write("/fake/dbclient_hang", "")
        res = self.run_backup(timeout=70, K1MAX_PI_TIMEOUT=None)
        self.assertLess(res.elapsed, 60)
        self.assertIn("local failed", res.stdout)
        self.assertIn("pi failed", res.stdout)

    def test_conf_not_sourced(self):
        self.with_key()
        self.fr.write("/usr/data/k1max/backup.conf",
                      "PI_HOST=10.9.9.9\n$(echo pwned >&2)\necho pwned\n"
                      "PI_USER=bk\n")
        res = self.run_backup()
        self.assertNotIn("pwned", res.stdout + res.stderr)
        self.assertIn("bk@10.9.9.9", self.fr.calls("dbclient")[0])
        self.assertEqual(self.fr.calls("ping"), ["-c 1 -W 2 10.9.9.9"])

    def test_unsafe_conf_values_refused(self):
        self.with_key()
        self.fr.write("/usr/data/k1max/backup.conf",
                      "PI_DIR=x; rm -rf ~\n")
        res = self.run_backup()
        self.assertIn("pi failed (bad PI_DIR in backup.conf)", res.stdout)
        self.assertEqual(self.fr.calls("dbclient"), [])


if __name__ == "__main__":
    unittest.main()
