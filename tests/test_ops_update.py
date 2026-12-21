"""Tests of the guards in custom/update.sh (O3 lock and re-check, O5, O6,
pre-restart check) against a fake root with stubbed installer and services.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_update.py'
"""
import os
import tempfile
import time
import unittest

from tests.ops_fixture import UpdateFixture


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.u = UpdateFixture(self._tmp.name).__enter__()
        self.fr = self.u.fr

    def tearDown(self):
        self.u.__exit__(None, None, None)
        self._tmp.cleanup()

    def out(self):
        return self.u.log() + "\n" + self.u.said()


class TestGuards(UpdateTest):
    def test_update_happy_path(self):
        res = self.u.run(["pellcorp"])
        self.assertEqual(res.returncode, 0, self.out())
        self.assertEqual(len(self.fr.calls("config-overrides")), 1)
        self.assertEqual(self.fr.calls("installer"), ["--update"])
        self.assertEqual(self.fr.calls("S55"), ["restart"])
        self.assertEqual(self.fr.calls("boot"), ["links", "check"])
        self.assertIn("Update of pellcorp finished, Klipper is ready",
                      self.u.said())
        self.assertIn("installer done", self.u.log())
        # git pull --ff-only brought the new upstream commit
        self.assertEqual(self.fr.git("/usr/data/pellcorp", "rev-parse", "HEAD"),
                         self.fr.git("/usr/data/pellcorp", "rev-parse",
                                     "@{upstream}"))

    def test_kalico_passes_branch(self):
        res = self.u.run(["kalico"])
        self.assertEqual(res.returncode, 0, self.out())
        self.assertEqual(self.fr.calls("installer"),
                         ["--klipper-repo kalico master"])

    def test_refuses_while_printing(self):
        self.fr.write("/fake/print_state", "printing")
        res = self.u.run(["pellcorp"])
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.fr.calls("installer"), [])
        self.assertIn("printer is printing", self.out())

    def test_refuses_when_state_unknown(self):
        res = self.u.run(["pellcorp"], K1MAX_MOONRAKER="http://127.0.0.1:9")
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.fr.calls("installer"), [])

    def test_refuses_when_locked(self):
        self.fr.write("/tmp/k1max-ops.lock/pid", "%d\n" % os.getpid())
        res = self.u.run(["pellcorp"])
        self.assertEqual(res.returncode, 1)
        self.assertIn("another update or check is running", self.out())
        self.assertEqual(self.fr.calls("config-overrides"), [])
        # the other holder's lock stays
        self.assertTrue(self.fr.exists("/tmp/k1max-ops.lock/pid"))

    def test_bg_reports_busy_immediately(self):
        self.fr.write("/tmp/k1max-ops.lock/pid", "%d\n" % os.getpid())
        t0 = time.time()
        res = self.u.run(["--bg", "pellcorp"])
        self.assertLess(time.time() - t0, 2)
        self.assertEqual(res.returncode, 1)
        self.assertIn("Update refused: another update or check is running",
                      res.stdout)

    def test_bg_detaches(self):
        t0 = time.time()
        res = self.u.run(["--bg", "pellcorp"])
        self.assertLess(time.time() - t0, 2)
        self.assertEqual(res.returncode, 0)
        self.assertIn("Update of pellcorp started", res.stdout)
        for _ in range(200):
            if "finished" in self.u.log():
                break
            time.sleep(0.1)
        self.assertIn("Update of pellcorp finished", self.u.log())

    def test_kalico_refuses_detached_head(self):
        self.fr.git("/usr/data/klipper", "checkout", "-q", "--detach", "HEAD")
        res = self.u.run(["kalico"])
        self.assertEqual(res.returncode, 1)
        self.assertIn("detached HEAD", self.out())
        self.assertEqual(self.fr.calls("installer"), [])
        self.assertEqual(self.fr.calls("config-overrides"), [])

    def test_unknown_target(self):
        res = self.u.run(["firmware"])
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.fr.calls("installer"), [])

    def test_power_cycle_hint_from_this_run(self):
        self.fr.write(UpdateFixture.LOG, "old run: please power cycle\n" * 3)
        self.u.run(["pellcorp"])
        self.assertNotIn("off and on", self.u.said())
        self.u.run(["pellcorp"], FAKE_FW=1)
        self.assertIn("switch the printer off and on", self.u.said())
        self.assertEqual([f for f in os.listdir(self.fr.path("/tmp"))
                          if f.startswith("k1max-installer")], [])

    def test_failed_installer_not_restarted(self):
        res = self.u.run(["pellcorp"], FAKE_RC=3, K1MAX_FREE_MB=1000)
        self.assertEqual(res.returncode, 1)
        self.assertIn("FAILED", self.u.said())
        self.assertIn("exit code 3", self.out())

    def test_pull_failure_aborts(self):
        import shutil
        shutil.rmtree(os.path.join(self.fr.tmp, "origins", "pellcorp.git"))
        res = self.u.run(["pellcorp"])
        self.assertEqual(res.returncode, 1)
        self.assertIn("Update aborted: git pull failed", self.u.said())
        self.assertEqual(self.fr.calls("installer"), [])
        self.assertEqual(self.fr.calls("S55"), [])

    def test_pre_restart_check_failure(self):
        res = self.u.run(["pellcorp"], FAKE_CHECK_RC=1)
        self.assertEqual(res.returncode, 1)
        self.assertIn("pre-restart check failed", self.u.said())

    def test_no_restart_if_print_started(self):
        res = self.u.run(["pellcorp"], FAKE_PRINT_STATE="printing")
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.fr.calls("S55"), [])
        self.assertIn("Klipper NOT restarted", self.u.said())

    def test_dry_run_changes_nothing(self):
        head = self.fr.git("/usr/data/pellcorp", "rev-parse", "HEAD")
        res = self.u.run(["--dry-run", "pellcorp"])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("dry-run: would run", res.stdout)
        for name in ("installer", "config-overrides", "S55", "boot"):
            self.assertEqual(self.fr.calls(name), [], name)
        self.assertEqual(self.fr.git("/usr/data/pellcorp", "rev-parse", "HEAD"),
                         head)
        self.assertEqual(os.listdir(self.fr.path("/usr/data/backups")), [])

    def test_lock_released_before_check(self):
        probe = self.fr.stub("check-updates", 'ls "%s" > "%s"'
                             % (self.fr.path("/tmp"),
                                os.path.join(self.fr.tmp, "tmp-at-check")))
        res = self.u.run(["pellcorp"], K1MAX_CHECK_UPDATES=probe)
        self.assertEqual(res.returncode, 0, self.out())
        self.assertEqual(len(self.fr.calls("check-updates")), 1)
        with open(os.path.join(self.fr.tmp, "tmp-at-check")) as f:
            self.assertNotIn("k1max-ops.lock", f.read())
        self.assertFalse(self.fr.exists("/tmp/k1max-ops.lock"))


if __name__ == "__main__":
    unittest.main()
