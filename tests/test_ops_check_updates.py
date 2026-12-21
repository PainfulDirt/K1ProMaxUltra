"""Tests of custom/check-updates.sh (O5, O7, O14) against a fake root with
file:// git origins and a fake Moonraker.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_check_updates.py'
"""
import os
import shutil
import tempfile
import time
import unittest

from tests.ops_fixture import FakeMoonraker, FakeRoot, run_sh

UPDATES = "/usr/data/printer_data/config/UPDATES.md"
LOG = "/usr/data/printer_data/logs/k1max_updates.log"


class CheckUpdatesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fr = FakeRoot(self._tmp.name)
        self.fr.custom_copy(["check-updates.sh"])
        self.mr = FakeMoonraker(self.fr).__enter__()

    def tearDown(self):
        self.mr.__exit__(None, None, None)
        self._tmp.cleanup()

    def repos(self, pc_behind=0, kl_behind=0, **kl):
        self.fr.git_tracking_repo("/usr/data/pellcorp", behind=pc_behind)
        self.fr.git_tracking_repo("/usr/data/klipper", behind=kl_behind, **kl)

    def run_check(self, args=(), **env):
        return run_sh(self.fr.custom("check-updates.sh"), args,
                      self.fr.env(**env), cwd=self.fr.tmp)

    def section(self, name):
        text = self.fr.read(UPDATES)
        start = text.index("## " + name)
        nxt = text.find("\n## ", start + 1)
        return text[start:] if nxt < 0 else text[start:nxt]

    def log(self):
        return self.fr.read(LOG) if self.fr.exists(LOG) else ""


class TestStatus(CheckUpdatesTest):
    def test_counts_written(self):
        self.repos(pc_behind=3)
        res = self.run_check()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("## Pellcorp Simple AF: 3 new commit(s)",
                      self.fr.read(UPDATES))
        self.assertIn("upstream change 3", self.section("Pellcorp"))
        self.assertIn("Up to date.", self.section("Kalico"))
        self.assertIn("## Kalico (master): 0 new commit(s)",
                      self.fr.read(UPDATES))
        self.assertEqual(len(self.log().splitlines()), 1)
        self.assertFalse(self.fr.exists("/tmp/k1max-ops.lock"))

    def test_installed_sha_is_base(self):
        self.repos(pc_behind=2)
        first = self.fr.git("/usr/data/pellcorp", "rev-parse", "HEAD")
        self.fr.write("/usr/data/pellcorp.done", "installed_sha=%s\n" % first)
        self.run_check()
        self.assertIn("Pellcorp Simple AF: 2 new commit(s)",
                      self.fr.read(UPDATES))

    def test_detached_head_not_up_to_date(self):
        self.repos(detached=True)
        self.run_check()
        kal = self.section("Kalico")
        self.assertIn("Cannot check: detached HEAD.", kal)
        self.assertNotIn("Up to date.", kal)
        self.assertIn("? new commit(s)", kal)

    def test_no_upstream_reported(self):
        self.repos(upstream=False)
        self.run_check()
        kal = self.section("Kalico")
        self.assertIn("Cannot check: no upstream branch.", kal)
        self.assertNotIn("Up to date.", kal)

    def test_fetch_failure_reported(self):
        self.repos()
        shutil.rmtree(os.path.join(self.fr.tmp, "origins", "pellcorp.git"))
        self.run_check()
        pc = self.section("Pellcorp")
        self.assertIn("Cannot check: git fetch failed.", pc)
        self.assertIn("Pellcorp Simple AF: ? new commit(s)", pc)
        self.assertNotIn("Up to date.", pc)
        self.assertIn("Up to date.", self.section("Kalico"))

    def test_dirty_kalico_listed(self):
        self.repos()
        self.fr.write("/usr/data/klipper/klippy/chelper/c_helper.so", "x")
        self.run_check()
        self.assertIn("Kalico checkout has local changes: "
                      "klippy/chelper/c_helper.so", self.section("Kalico"))

    def test_clean_kalico_not_listed(self):
        self.repos()
        self.run_check()
        self.assertNotIn("local changes", self.fr.read(UPDATES))


class TestGuards(CheckUpdatesTest):
    def test_busy_lock_skips(self):
        self.repos(pc_behind=1)
        self.fr.write(UPDATES, "old\n")
        self.fr.write("/tmp/k1max-ops.lock/pid", "%d\n" % os.getpid())
        res = self.run_check()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.fr.read(UPDATES), "old\n")
        self.assertIn("busy", self.log())

    def test_refuses_while_printing(self):
        self.repos(pc_behind=1)
        self.fr.write("/fake/print_state", "printing")
        res = self.run_check()
        self.assertEqual(res.returncode, 0)
        self.assertFalse(self.fr.exists(UPDATES))
        self.assertEqual(self.mr.scripts, [])

    def test_refuses_when_state_unknown(self):
        self.repos(pc_behind=1)
        res = self.run_check(K1MAX_MOONRAKER="http://127.0.0.1:9")
        self.assertEqual(res.returncode, 0)
        self.assertFalse(self.fr.exists(UPDATES))

    def test_plain_run_skips_without_clock(self):
        self.repos(pc_behind=1)
        res = self.run_check(K1MAX_NOW=0)
        self.assertEqual(res.returncode, 0)
        self.assertFalse(self.fr.exists(UPDATES))

    def test_boot_waits_for_clock(self):
        self.repos(pc_behind=1)
        res = self.run_check(["--boot"], K1MAX_NOW=0, K1MAX_BOOT_DELAY=0,
                             K1MAX_CLOCK_WAIT=0)
        self.assertEqual(res.returncode, 0)
        self.assertFalse(self.fr.exists(UPDATES))
        self.assertIn("clock not set", self.log())

    def test_boot_runs_when_clock_ok(self):
        self.repos(pc_behind=1)
        res = self.run_check(["--boot"], K1MAX_BOOT_DELAY=0,
                             K1MAX_CLOCK_WAIT=0)
        self.assertEqual(res.returncode, 0)
        self.assertIn("1 new commit(s)", self.fr.read(UPDATES))

    def test_bg_returns_fast(self):
        self.repos(pc_behind=1)
        t0 = time.time()
        res = self.run_check(["--bg"])
        self.assertLess(time.time() - t0, 2)
        self.assertEqual(res.returncode, 0)
        self.assertIn("Update check started", res.stdout)
        # let the detached run finish before the fake root goes away
        for _ in range(200):
            if self.log():
                break
            time.sleep(0.1)
        self.assertIn("1 new commit(s)", self.fr.read(UPDATES))

    def test_bg_busy(self):
        self.fr.write("/tmp/k1max-ops.lock/pid", "%d\n" % os.getpid())
        res = self.run_check(["--bg"])
        self.assertEqual(res.returncode, 0)
        self.assertIn("busy: an update or check is running", res.stdout)

    def test_message_only_when_idle(self):
        self.repos(pc_behind=3)
        self.run_check()
        self.assertEqual(len(self.mr.scripts), 1)
        self.assertIn("M117 Updates: Pellcorp 3, Kalico 0",
                      self.mr.scripts[0])

    def test_no_message_when_up_to_date(self):
        self.repos()
        self.run_check()
        self.assertEqual(self.mr.scripts, [])


if __name__ == "__main__":
    unittest.main()
