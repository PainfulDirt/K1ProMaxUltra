"""Tests of the allowlist .gitignore (O4): `git check-ignore` in a temporary
repo that uses this repo's .gitignore, and no tracked file of this repo may
become ignored.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_gitignore.py'
"""
import os
import shutil
import subprocess
import tempfile
import unittest

from tests.ops_fixture import GIT_ENV, REPO_ROOT, git

ALLOWED = """README.md tuning.cfg printer.cfg.save_config grumpyscreen.ini
moonraker.conf custom/lidar.py custom/lidar-camera-off.jpg
helper/lidar_service.py orcaslicer/machine/a.json tests/t.py ci/check.sh
pi/moonraker/notifier.conf docs/a.md .github/workflows/ci.yml
custom/id_ecdsa.pub .gitignore printer.cfg variables.cfg
custom/k1max_pi_ecdsa.pub""".split()

PRIVATE = """moonraker.secrets custom/moonraker.secrets UPDATES.md
filament_store_export.json printer-20261221_101010.cfg CLAUDE.md local/x
k1-lidar/x .env pi/.env pi/ntfy.token helper/id_ed25519
custom/__pycache__/a.pyc k1max_ssh_keys_only k1max/notifier.conf
phase_correction/profile.json images/a.png .superpowers/sdd/x.md
.worktrees/w4-ops/README.md custom/server.pem custom/x.key
helper/.env.local custom/k1max_github_ecdsa pi/k1max_pi_ecdsa
helper/host_rsa custom/k1_ed25519 custom/old_dss""".split()


def ignored(repo, path):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": repo}
    env.update(GIT_ENV)
    res = subprocess.run(["git", "check-ignore", "-q", "--no-index", path],
                         cwd=repo, env=env)
    if res.returncode not in (0, 1):
        raise RuntimeError("git check-ignore failed for " + path)
    return res.returncode == 0


class TestGitignore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.repo = cls._tmp.name
        git(cls.repo, "init", "-q")
        shutil.copy(os.path.join(REPO_ROOT, ".gitignore"), cls.repo)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_allowed_paths(self):
        for p in ALLOWED:
            with self.subTest(path=p):
                self.assertFalse(ignored(self.repo, p), p + " is ignored")

    def test_private_paths(self):
        for p in PRIVATE:
            with self.subTest(path=p):
                self.assertTrue(ignored(self.repo, p), p + " is not ignored")

    def test_no_tracked_file_ignored(self):
        out = git(REPO_ROOT, "ls-files", "-ci", "--exclude-standard")
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
