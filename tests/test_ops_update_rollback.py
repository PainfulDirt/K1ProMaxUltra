"""Tests of the update snapshot and the automatic rollback in custom/update.sh
(FG16, O3), against a fake root with stubbed installer and services.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_update_rollback.py'
"""
import os
import subprocess
import tarfile
import tempfile
import unittest

from tests.ops_fixture import UpdateFixture, file_mode, sh_snippet

BACKUPS = "/usr/data/backups"
CFG = "/usr/data/printer_data/config/printer.cfg"
CHELPER = "/usr/data/klipper/klippy/chelper/c_helper.so"

# installer side effects: a new Pellcorp commit, an edited printer.cfg
PELLCORP_EXTRA = """
echo "broken" >> README && git commit -q -am "installer change"
echo "[broken]" > '%(cfg)s'
"""
# a new Kalico commit and a rebuilt c_helper.so
KALICO_EXTRA = """
cd '%(klipper)s' && echo "new" >> README && git commit -q -am "kalico change"
echo "new-so" > '%(chelper)s'
"""


class RollbackTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.u = UpdateFixture(self._tmp.name).__enter__()
        self.fr = self.u.fr

    def tearDown(self):
        self.u.__exit__(None, None, None)
        self._tmp.cleanup()

    def head(self, repo):
        return self.fr.git("/usr/data/" + repo, "rev-parse", "HEAD")

    def snapshots(self):
        return sorted(n for n in os.listdir(self.fr.path(BACKUPS))
                      if n.startswith("k1max-update-"))

    def extra(self, code):
        self.fr.write("/fake/installer_extra", code % {
            "cfg": self.fr.path(CFG), "klipper": self.fr.path("/usr/data/klipper"),
            "chelper": self.fr.path(CHELPER)})

    def out(self):
        return self.u.log() + "\n" + self.u.said()


class TestRollbackNeeded(RollbackTest):
    def test_rollback_needed_table(self):
        table = [("1 no yes no", "yes"), ("1 no no no", "yes"),
                 ("0 yes yes no", "no"), ("0 no yes yes", "no"),
                 ("0 no no no", "no"), ("0 no yes no", "yes")]
        code = "\n".join("rollback_needed %s" % args for args, _ in table)
        snippet = ('. "%s"\n%s' % (self.fr.custom("update.sh"), code))
        res = sh_snippet(self.fr, snippet, in_custom=True)
        self.assertEqual(res.stdout.split(), [want for _, want in table],
                         res.stderr)


class TestSnapshot(RollbackTest):
    def test_snapshot_contents(self):
        self.fr.write("/usr/data/pellcorp.done", "installed_sha=abc\n")
        self.fr.write("/usr/data/printer_data/config/images/a.png", "png")
        self.fr.write("/usr/data/printer_data/config/big.bin", "x" * (6 << 20))
        self.fr.write("/usr/data/printer_data/config/a.gcode", "G28\n")
        self.fr.write("/usr/data/printer_data/config/sub/b.cfg", "[b]\n")
        self.fr.write("/usr/data/klipper/klippy/extras/x.pyc", "pyc")
        res = self.u.run(["--snapshot-only"])
        self.assertEqual(res.returncode, 0, self.out())
        snaps = self.snapshots()
        self.assertEqual(len(snaps), 1)
        d = self.fr.path(BACKUPS + "/" + snaps[0])
        self.assertEqual(file_mode(d), 0o700)
        with open(os.path.join(d, "info")) as f:
            info = dict(line.rstrip("\n").split("=", 1) for line in f)
        self.assertEqual(info["pellcorp_head"], self.head("pellcorp"))
        self.assertEqual(info["klipper_head"], self.head("klipper"))
        self.assertEqual(info["klipper_branch"], "master")
        self.assertIn("pre_ready", info)
        self.assertIn("what", info)
        with open(os.path.join(d, "pellcorp.done")) as f:
            self.assertEqual(f.read(), "installed_sha=abc\n")
        with tarfile.open(os.path.join(d, "config.tar.gz")) as t:
            names = t.getnames()
        self.assertIn("./printer.cfg", names)
        self.assertIn("./sub/b.cfg", names)
        self.assertFalse([n for n in names if "images" in n])
        self.assertNotIn("./big.bin", names)
        self.assertNotIn("./a.gcode", names)
        with tarfile.open(os.path.join(d, "klippy.tar.gz")) as t:
            names = t.getnames()
        self.assertIn("klippy/chelper/c_helper.so", names)
        self.assertNotIn("klippy/extras/x.pyc", names)

    def test_snapshot_refused_low_space(self):
        res = self.u.run(["pellcorp"], K1MAX_FREE_MB=100)
        self.assertEqual(res.returncode, 1)
        self.assertIn("Update refused: less than 300 MB free on /usr/data",
                      self.u.said())
        self.assertEqual(self.fr.calls("installer"), [])
        self.assertEqual(self.snapshots(), [])

    # review finding 5: a snapshot that cannot serve a rollback
    def test_snapshot_refused_clock_not_set(self):
        res = self.u.run(["pellcorp"], K1MAX_NOW=0)
        self.assertEqual(res.returncode, 1)
        self.assertIn("Update refused: the clock is not set", self.u.said())
        self.assertEqual(self.fr.calls("installer"), [])
        self.assertEqual(self.snapshots(), [])

    def test_snapshot_refused_when_pruned_at_once(self):
        for n in ("29990101-000000", "29990101-000001"):
            os.makedirs(self.fr.path(BACKUPS + "/k1max-update-" + n))
        res = self.u.run(["pellcorp"])
        self.assertEqual(res.returncode, 1)
        self.assertIn("Update refused: the snapshot failed", self.u.said())
        self.assertEqual(self.fr.calls("installer"), [])

    def test_rollback_refuses_snapshot_without_heads(self):
        d = BACKUPS + "/k1max-update-20261201-000000"
        self.fr.write(d + "/info", "what=manual\n")
        res = self.u.run(["--rollback", self.fr.path(d)])
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.fr.calls("S55"), [])
        self.assertIn("no Pellcorp or Kalico head", self.u.said())

    def test_keeps_two_snapshots(self):
        for _ in range(3):
            res = self.u.run(["pellcorp"])
            self.assertEqual(res.returncode, 0, self.out())
        self.assertEqual(len(self.snapshots()), 2)

    def test_dry_run_takes_no_snapshot(self):
        self.u.run(["--dry-run", "pellcorp"])
        self.assertEqual(self.snapshots(), [])


class TestAutomaticRollback(RollbackTest):
    def test_rollback_after_failed_installer(self):
        old = self.head("pellcorp")
        self.extra(PELLCORP_EXTRA)
        res = self.u.run(["pellcorp"], FAKE_RC=2)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.head("pellcorp"), old)
        self.assertEqual(self.fr.read(CFG), "[printer]\n")
        said = self.u.said()
        self.assertIn("Update of pellcorp FAILED (installer exit code 2): "
                      "rolled back to %s, Klipper ready" % old[:7], said)
        self.assertIn("System services changed by the installer were not "
                      "rolled back", said)
        self.assertEqual(len(self.fr.calls("installer")), 1)
        self.assertEqual(self.fr.calls("S55"), ["stop", "start"])
        info = self.fr.read(BACKUPS + "/" + self.snapshots()[0] + "/info")
        self.assertIn("rolled_back=", info)

    def test_rollback_when_not_ready(self):
        old = self.head("pellcorp")
        self.extra(PELLCORP_EXTRA)
        self.fr.write("/fake/klippy_state_after_1", "error | x")
        self.fr.write("/fake/klippy_state_after_2", "ready")
        res = self.u.run(["pellcorp"])
        self.assertEqual(res.returncode, 1)
        said = self.u.said()
        self.assertIn("rolled back", said)
        self.assertIn("Klipper ready", said)
        self.assertEqual(self.head("pellcorp"), old)
        self.assertEqual(self.fr.calls("S55"), ["restart", "stop", "start"])

    def test_rollback_does_not_bring_klipper_back(self):
        self.fr.write("/fake/klippy_state_after_1", "error | x")
        self.fr.write("/fake/klippy_state_after_2", "error | still")
        self.u.run(["pellcorp"])
        self.assertIn("rollback did not bring Klipper back: error | still",
                      self.u.said())

    def test_no_rollback_power_cycle(self):
        self.fr.write("/fake/klippy_state_after_1", "error | mcu protocol")
        res = self.u.run(["pellcorp"], FAKE_FW=1)
        self.assertEqual(res.returncode, 0)
        said = self.u.said()
        self.assertNotIn("rolled back", said)
        self.assertIn("switch the printer off and on", said)
        self.assertEqual(self.fr.calls("S55"), ["restart"])

    def test_no_rollback_if_broken_before(self):
        self.fr.write("/fake/klippy_state", "error | broken")
        res = self.u.run(["pellcorp"])
        self.assertEqual(res.returncode, 0)
        said = self.u.said()
        self.assertNotIn("rolled back", said)
        self.assertIn("NOT ready", said)

    def test_rollback_after_failed_check(self):
        old = self.head("pellcorp")
        res = self.u.run(["pellcorp"], FAKE_CHECK_RC=1)
        self.assertEqual(res.returncode, 1)
        self.assertIn("FAILED (pre-restart check failed): rolled back",
                      self.u.said())
        self.assertEqual(self.head("pellcorp"), old)

    def test_kalico_rollback_restores_c_helper(self):
        old = self.head("klipper")
        self.extra(KALICO_EXTRA)
        res = self.u.run(["kalico"], FAKE_RC=1)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.head("klipper"), old)
        self.assertEqual(self.fr.read(CHELPER), "old-so")
        self.assertEqual(self.fr.git("/usr/data/klipper", "rev-parse",
                                     "--abbrev-ref", "HEAD"), "master")
        self.assertIn("rolled back to %s" % old[:7], self.u.said())


class TestRollbackDuringPrint(RollbackTest):
    """Review finding 4: no rollback path stops Klipper while a print may be
    running; the rollback is left for a manual --rollback."""

    def assert_pending(self, res, state, why):
        self.assertEqual(res.returncode, 1, self.out())
        self.assertEqual(self.fr.calls("S55"), [])
        said = self.u.said()
        snap = self.fr.path(BACKUPS + "/" + self.snapshots()[0])
        self.assertIn("Update of pellcorp FAILED (%s): printer %s, Klipper "
                      "left running and NOT rolled back" % (why, state), said)
        self.assertIn("update.sh --rollback %s" % snap, said)
        self.assertFalse(self.fr.exists("/tmp/k1max-ops.lock"))

    def test_failed_installer_while_printing(self):
        self.extra(PELLCORP_EXTRA)
        res = self.u.run(["pellcorp"], FAKE_RC=2, FAKE_PRINT_STATE="printing")
        self.assert_pending(res, "printing", "installer exit code 2")
        # nothing was rolled back: the installer's change is still there
        self.assertEqual(self.fr.read(CFG), "[broken]\n")

    def test_failed_check_while_paused(self):
        res = self.u.run(["pellcorp"], FAKE_CHECK_RC=1,
                         FAKE_PRINT_STATE="paused")
        self.assert_pending(res, "paused", "pre-restart check failed")

    def test_failed_installer_state_unknown(self):
        # Moonraker gives no print state but Klipper is ready: it may print
        res = self.u.run(["pellcorp"], FAKE_RC=2, FAKE_PRINT_STATE="down")
        self.assert_pending(res, "unknown", "installer exit code 2")

    def test_rollback_when_klipper_down_after_restart(self):
        # print state unreadable because our restart left Klipper in error:
        # it cannot print, so the rollback goes ahead
        old = self.head("pellcorp")
        self.fr.write("/fake/klippy_state_after_1", "error | x")
        self.fr.write("/fake/klippy_state_after_2", "ready")
        res = self.u.run(["pellcorp"], FAKE_PRINT_STATE="down")
        self.assertEqual(res.returncode, 1, self.out())
        self.assertEqual(self.fr.calls("S55"), ["restart", "stop", "start"])
        self.assertEqual(self.head("pellcorp"), old)


class TestManualRollback(RollbackTest):
    def test_manual_rollback(self):
        pc_old, kl_old = self.head("pellcorp"), self.head("klipper")
        self.assertEqual(self.u.run(["--snapshot-only"]).returncode, 0)
        snap = self.fr.path(BACKUPS + "/" + self.snapshots()[0])
        self.extra(PELLCORP_EXTRA + KALICO_EXTRA)
        self.assertEqual(self.u.run(["pellcorp"]).returncode, 0, self.out())
        self.assertNotEqual(self.head("pellcorp"), pc_old)
        self.assertNotEqual(self.head("klipper"), kl_old)
        res = self.u.run(["--rollback", snap])
        self.assertEqual(res.returncode, 0, self.out())
        self.assertEqual(self.head("pellcorp"), pc_old)
        self.assertEqual(self.head("klipper"), kl_old)
        self.assertEqual(self.fr.read(CHELPER), "old-so")
        self.assertEqual(len(self.fr.calls("installer")), 1)

    def test_manual_rollback_saves_current_config(self):
        # review finding 6: the config folder of before the manual rollback
        # is kept in the snapshot, so its calibrations can be recovered
        self.assertEqual(self.u.run(["--snapshot-only"]).returncode, 0)
        snap = self.fr.path(BACKUPS + "/" + self.snapshots()[0])
        self.extra(PELLCORP_EXTRA)
        self.assertEqual(self.u.run(["pellcorp"]).returncode, 0, self.out())
        res = self.u.run(["--rollback", snap])
        self.assertEqual(res.returncode, 0, self.out())
        self.assertEqual(self.fr.read(CFG), "[printer]\n")
        saved = [n for n in os.listdir(snap)
                 if n.startswith("config-before-rollback-")]
        self.assertEqual(len(saved), 1, os.listdir(snap))
        with tarfile.open(os.path.join(snap, saved[0])) as t:
            data = t.extractfile("./printer.cfg").read()
        self.assertEqual(data, b"[broken]\n")
        self.assertEqual(file_mode(os.path.join(snap, saved[0])) & 0o077, 0)
        self.assertIn(saved[0], self.u.said())

    def test_automatic_rollback_saves_no_config(self):
        self.extra(PELLCORP_EXTRA)
        self.u.run(["pellcorp"], FAKE_RC=2)
        snap = self.fr.path(BACKUPS + "/" + self.snapshots()[0])
        self.assertFalse([n for n in os.listdir(snap)
                          if n.startswith("config-before-rollback-")])

    def test_manual_rollback_bad_dir(self):
        res = self.u.run(["--rollback", self.fr.path("/nowhere")])
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.fr.calls("S55"), [])

    def test_manual_rollback_refused_when_locked(self):
        self.assertEqual(self.u.run(["--snapshot-only"]).returncode, 0)
        snap = self.fr.path(BACKUPS + "/" + self.snapshots()[0])
        self.fr.write("/tmp/k1max-ops.lock/pid", "%d\n" % os.getpid())
        res = self.u.run(["--rollback", snap])
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.fr.calls("S55"), [])


if __name__ == "__main__":
    unittest.main()
