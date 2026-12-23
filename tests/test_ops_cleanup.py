"""Tests of custom/cleanup.sh (FG18, O12) against a fake root.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_cleanup.py'
"""
import os
import tempfile
import time
import unittest

from tests.ops_fixture import FakeMoonraker, FakeRoot, run_sh

LOGS = "/usr/data/printer_data/logs"
GC = "/usr/data/printer_data/gcodes"
DAY = 86400


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fr = FakeRoot(self._tmp.name)
        self.fr.custom_copy(["cleanup.sh"])
        self.mr = FakeMoonraker(self.fr).__enter__()

    def tearDown(self):
        self.mr.__exit__(None, None, None)
        self._tmp.cleanup()

    def put(self, p, text="x\n", days=0):
        full = self.fr.write(p, text)
        if days:
            t = time.time() - days * DAY
            os.utime(full, (t, t))
        return p

    def mkdir(self, p, days=0):
        full = self.fr.path(p)
        os.makedirs(full, exist_ok=True)
        with open(os.path.join(full, "f"), "w") as f:
            f.write("data\n")
        return p

    def run_clean(self, args=(), **env):
        env.setdefault("K1MAX_FREE_MB", "5000")
        return run_sh(self.fr.custom("cleanup.sh"), list(args),
                      self.fr.env(**env), cwd=self.fr.tmp)


class TestCleanup(CleanupTest):
    def test_refuses_while_printing(self):
        old = self.put(LOGS + "/klippy.log.2026-12-10", days=10)
        self.fr.write("/fake/print_state", "printing")
        res = self.run_clean(K1MAX_FREE_MB="10")
        self.assertEqual(res.returncode, 0)
        self.assertIn("not idle", res.stdout)
        self.assertTrue(self.fr.exists(old))

    def test_refuses_when_locked(self):
        old = self.put(LOGS + "/klippy.log.2026-12-10", days=10)
        os.makedirs(self.fr.path("/tmp/k1max-ops.lock"))
        self.fr.write("/tmp/k1max-ops.lock/pid", "%d\n" % os.getpid())
        res = self.run_clean()
        self.assertEqual(res.returncode, 0)
        self.assertIn("busy", res.stdout)
        self.assertTrue(self.fr.exists(old))

    def test_rotated_logs_by_age(self):
        old = self.put(LOGS + "/klippy.log.2026-12-10", days=10)
        new = self.put(LOGS + "/moonraker.log.2026-12-20", days=1)
        cur = self.put(LOGS + "/klippy.log", days=10)
        jl = self.put(LOGS + "/lidar_runs.jsonl", days=40)
        res = self.run_clean()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(self.fr.exists(old))
        for p in (new, cur, jl):
            self.assertTrue(self.fr.exists(p), p)

    def test_own_log_truncated(self):
        lines = ["line %06d %s" % (i, "y" * 100) for i in range(12000)]
        self.put(LOGS + "/k1max_update.log", "\n".join(lines) + "\n")
        big_other = self.put(LOGS + "/klippy.log", "z" * 2000000)
        self.run_clean()
        kept = self.fr.read(LOGS + "/k1max_update.log").splitlines()
        self.assertLessEqual(len(kept), 2000)
        self.assertEqual(kept[-1], lines[-1])
        self.assertEqual(os.path.getsize(self.fr.path(big_other)), 2000000)

    def test_keep_last_sets(self):
        for i in range(4):
            self.mkdir("/usr/data/backups/k1max-update-2026120%d-120000" % i)
        for i in range(8):
            self.put("/usr/data/printer_data/config/printer-2026120%d_120000"
                     ".cfg" % i)
        self.put("/usr/data/printer_data/config/printer.cfg")
        for i in range(5):
            self.mkdir("/usr/data/deploy-backup-2026120%d" % i)
        for i in range(22):
            self.put("/usr/data/backups/printer-cfg/printer-202612%02d-120000"
                     ".cfg" % i)
            self.put("/usr/data/backups/printer-cfg/variables-202612%02d-"
                     "120000.cfg" % i)
        res = self.run_clean()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        ls = lambda d: sorted(os.listdir(self.fr.path(d)))
        self.assertEqual([n for n in ls("/usr/data/backups")
                          if n.startswith("k1max-update-")],
                         ["k1max-update-20261202-120000",
                          "k1max-update-20261203-120000"])
        cfg = [n for n in ls("/usr/data/printer_data/config")
               if n.startswith("printer")]
        self.assertEqual(len(cfg), 6)
        self.assertIn("printer.cfg", cfg)
        self.assertIn("printer-20261207_120000.cfg", cfg)
        self.assertNotIn("printer-20261202_120000.cfg", cfg)
        # the oldest (pre-project) deploy backup always stays
        self.assertEqual([n for n in ls("/usr/data")
                          if n.startswith("deploy-backup-")],
                         ["deploy-backup-20261200", "deploy-backup-20261202",
                          "deploy-backup-20261203", "deploy-backup-20261204"])
        pc = ls("/usr/data/backups/printer-cfg")
        self.assertEqual(len([n for n in pc if n.startswith("printer-")]), 20)
        self.assertEqual(len([n for n in pc if n.startswith("variables-")]),
                         20)
        self.assertNotIn("printer-20261200-120000.cfg", pc)

    def test_deploy_backups_keep_oldest_and_marked(self):
        # review finding 1: the pre-project backup must survive any number
        # of later deploys; a .keep marker (inside or next to it) protects
        # one too; nothing outside the glob is touched
        for i in range(8):
            self.mkdir("/usr/data/deploy-backup-2026120%d" % i)
        self.put("/usr/data/deploy-backup-20261202/.keep", "")
        self.put("/usr/data/deploy-backup-20261203.keep", "")
        self.mkdir("/usr/data/other-backup-20261201")
        res = self.run_clean()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        left = sorted(n for n in os.listdir(self.fr.path("/usr/data"))
                      if n.startswith(("deploy-backup-", "other-")))
        self.assertEqual(left, [
            "deploy-backup-20261200", "deploy-backup-20261202",
            "deploy-backup-20261203", "deploy-backup-20261203.keep",
            "deploy-backup-20261205", "deploy-backup-20261206",
            "deploy-backup-20261207", "other-backup-20261201"])

    def test_deploy_backups_few_untouched(self):
        for i in range(4):
            self.mkdir("/usr/data/deploy-backup-2026120%d" % i)
        res = self.run_clean()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(len([n for n in os.listdir(self.fr.path("/usr/data"))
                              if n.startswith("deploy-backup-")]), 4)

    def test_gcodes_untouched_when_space_ok(self):
        g = self.put(GC + "/old.gcode", days=100)
        self.run_clean(K1MAX_FREE_MB="5000")
        self.assertTrue(self.fr.exists(g))

    def test_gcodes_old_first_when_low(self):
        odd = self.put(GC + "/Benchy 'v2' 0.2mm.gcode", "g" * 4096, days=40)
        thumb = self.put(GC + "/.thumbs/Benchy 'v2' 0.2mm-32x32.png", days=40)
        other_thumb = self.put(GC + "/.thumbs/Benchy-32x32.png", days=40)
        newer = self.put(GC + "/Benchy.gcode", days=5)
        sub = self.put(GC + "/sub dir/older.gcode", days=60)
        res = self.run_clean(K1MAX_FREE_MB="10")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(self.fr.exists(odd))
        self.assertFalse(self.fr.exists(thumb))
        self.assertFalse(self.fr.exists(sub))
        self.assertTrue(self.fr.exists(newer))
        self.assertTrue(self.fr.exists(other_thumb))
        # oldest first
        out = res.stdout
        self.assertLess(out.index("older.gcode"), out.index("0.2mm.gcode"))
        self.assertIn("free now 10 MB", out)

    def test_gcode_thumbs_of_other_files_kept(self):
        # review finding 10: benchy.gcode's thumbnails only
        self.put(GC + "/benchy.gcode", days=40)
        own = [self.put(GC + "/.thumbs/benchy-%s.png" % s, days=40)
               for s in ("32x32", "300x300")]
        others = [self.put(GC + "/.thumbs/benchy-v2-300x300.png", days=40),
                  self.put(GC + "/.thumbs/benchy-2-v2-300x300.png", days=40),
                  self.put(GC + "/.thumbs/benchy-1x2x3.png", days=40)]
        self.put(GC + "/benchy-v2.gcode", days=5)
        self.put(GC + "/benchy-2-v2.gcode", days=5)
        res = self.run_clean(K1MAX_FREE_MB="10")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for p in own:
            self.assertFalse(self.fr.exists(p), p)
        for p in others:
            self.assertTrue(self.fr.exists(p), p)

    def test_dry_run_deletes_nothing(self):
        paths = [self.put(LOGS + "/klippy.log.2026-12-10", days=10),
                 self.put(GC + "/old.gcode", days=40)]
        for i in range(4):
            paths.append(self.mkdir("/usr/data/backups/k1max-update-2026120%d"
                                    % i))
        big = "\n".join("l%d" % i for i in range(300000)) + "\n"
        paths.append(self.put(LOGS + "/k1max_boot.log", big))
        res = self.run_clean(["--dry-run"], K1MAX_FREE_MB="10")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        for p in paths:
            self.assertTrue(self.fr.exists(p), p)
        self.assertEqual(self.fr.read(LOGS + "/k1max_boot.log"), big)
        self.assertIn("would delete", res.stdout)
        self.assertIn("would free", res.stdout)

    def test_summary_logged(self):
        self.put(LOGS + "/klippy.log.2026-12-10", "x" * 3000000, days=10)
        res = self.run_clean()
        self.assertIn("freed 2 MB, free now 5000 MB", res.stdout)
        self.assertIn("freed 2 MB, free now 5000 MB",
                      self.fr.read(LOGS + "/k1max_cleanup.log"))
        self.assertFalse(self.fr.exists("/tmp/k1max-ops.lock"))


class TestDaily(CleanupTest):
    """cron runs "cleanup.sh --daily" every hour (2026-12-23: the one try at
    3:30 always met a night print, 46 deploy backups piled up): it cleans once
    a day, the first time the printer has nothing to do."""
    STAMP = "/usr/data/k1max/cleanup.last"
    LOG = LOGS + "/k1max_cleanup.log"

    def old_log(self):
        return self.put(LOGS + "/klippy.log.2026-12-10", days=10)

    def stamp(self, hours):
        self.fr.write(self.STAMP, "%d\n" % (time.time() - hours * 3600))

    def daily(self):
        res = self.run_clean(["--daily"])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res

    def log(self):
        return self.fr.read(self.LOG) if self.fr.exists(self.LOG) else ""

    def test_first_run_cleans_and_remembers_when(self):
        old = self.old_log()
        self.daily()
        self.assertFalse(self.fr.exists(old))
        self.assertLess(abs(int(self.fr.read(self.STAMP)) - time.time()), 60)

    def test_not_again_the_same_day(self):
        old = self.old_log()
        self.stamp(5)
        res = self.daily()
        self.assertEqual(res.stdout, "")
        self.assertTrue(self.fr.exists(old))
        self.assertEqual(self.log(), "")

    def test_again_the_next_day(self):
        old = self.old_log()
        self.stamp(21)
        self.daily()
        self.assertFalse(self.fr.exists(old))

    def test_clock_not_set_yet(self):
        # no NTP after a boot: now lies before the last run
        old = self.old_log()
        self.stamp(-48)
        self.daily()
        self.assertTrue(self.fr.exists(old))

    def test_unreadable_stamp_cleans(self):
        old = self.old_log()
        self.fr.write(self.STAMP, "")
        self.daily()
        self.assertFalse(self.fr.exists(old))

    def test_printing_tries_again_and_logs_once_a_day(self):
        old = self.old_log()
        self.fr.write("/fake/print_state", "printing")
        self.daily()
        self.daily()
        self.assertTrue(self.fr.exists(old))
        self.assertFalse(self.fr.exists(self.STAMP))
        self.assertEqual(self.log().count("not idle, skipped"), 1)
        self.fr.write("/fake/print_state", "complete")
        self.daily()
        self.assertFalse(self.fr.exists(old))

    def test_running_gcode_counts_as_busy(self):
        # a calibration by day: print_stats says standby
        old = self.old_log()
        self.fr.write("/fake/idle_timeout", "Printing")
        self.daily()
        self.assertTrue(self.fr.exists(old))
        self.assertFalse(self.fr.exists(self.STAMP))
        self.fr.write("/fake/idle_timeout", "Ready")
        self.daily()
        self.assertFalse(self.fr.exists(old))

    def test_by_hand_runs_any_time_and_counts(self):
        old = self.old_log()
        self.stamp(1)
        self.assertEqual(self.run_clean().returncode, 0)
        self.assertFalse(self.fr.exists(old))

    def test_dry_run_leaves_the_stamp(self):
        self.old_log()
        self.run_clean(["--dry-run"])
        self.assertFalse(self.fr.exists(self.STAMP))


if __name__ == "__main__":
    unittest.main()
