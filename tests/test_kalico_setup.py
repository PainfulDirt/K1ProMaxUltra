"""kalico-nov2026/setup.sh against a fake K1 (real git repositories, a stub
for the printer's Python): what it installs, what it refuses, and undo."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "kalico-nov2026")
GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid"}
HEADERS = ("itersolve.h", "trapq.h", "list.h", "compiler.h")

# python3 -c CODE [ARG]: the three things setup.sh asks the printer's Python
STUB = """#!/bin/sh
case "$2" in
    *print_stats*) echo "${STUB_STATE:-standby}" ;;
    *dlopen*) [ "${STUB_LOADS:-1}" = 1 ] && [ -f "$3" ] ;;
    *numpy*) [ "${STUB_NUMPY:-1}" = 1 ] ;;
    *) exit 9 ;;
esac
"""


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class SetupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(os.environ, **GIT_ENV)
        # Kalico with the nov2026 files the script looks at
        self.kalico = self.p("root/usr/data/klipper")
        for name in HEADERS:
            self.write("root/usr/data/klipper/klippy/chelper/" + name, name)
        self.write("root/usr/data/klipper/klippy/chelper/c_helper.so",
                   "pellcorp")
        self.write("root/usr/data/klipper/klippy/extras/motion_queuing.py")
        self.write("root/usr/data/klipper/klippy/plugins/__init__.py")
        self.write("root/usr/data/klipper/.gitignore", "klippy/plugins/*\n")
        self.cfg = self.write(
            "root/usr/data/printer_data/config/printer.cfg", "[adxl345]\n")
        self.repo(self.kalico)
        # the plugin's repository
        self.write("plugin/phase_correction/phase_sk.c", "int phase;")
        self.write("plugin/phase_correction/__init__.py")
        self.repo(self.p("plugin"))
        self.git(self.p("plugin"), "tag", "v0.16.0")
        # the script with libraries that fit these two
        self.here = self.p("repo")
        os.makedirs(self.here + "/k1")
        shutil.copy(SRC + "/setup.sh", self.here)
        h = hashlib.sha256(b"-DPS_SK_HAS_SC" + b"int phase;"
                           + "".join(HEADERS).encode())
        self.lib = "phase_sk-%s.so" % h.hexdigest()[:16]
        self.write("repo/k1/c_helper.so", "fixed")
        self.write("repo/k1/" + self.lib, "phase lib")
        self.write("repo/k1/SHA256SUMS", "".join(
            "%s  %s\n" % (sha(self.here + "/k1/" + n), n)
            for n in ("c_helper.so", self.lib)))
        self.py = self.write("python3", STUB)
        os.chmod(self.py, 0o755)
        self.env.update(
            K1_ROOT=self.p("root"), K1_PYTHON=self.py,
            K1_CHELPER_TREE=self.git(self.kalico, "rev-parse",
                                     "HEAD:klippy/chelper"),
            K1_PHASE_URL="file://" + self.p("plugin"),
            K1_PHASE_COMMIT=self.git(self.p("plugin"), "rev-parse", "HEAD"))
        self.live = self.kalico + "/klippy/chelper/c_helper.so"
        self.link = self.kalico + "/klippy/plugins/phase_correction"
        self.phase = self.p("root/usr/data/phase-correction")

    def p(self, rel):
        return os.path.join(self.tmp, rel)

    def write(self, rel, text=""):
        path = self.p(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def read(self, path):
        with open(path) as f:
            return f.read()

    def git(self, repo, *args):
        return subprocess.run(
            ["git", "-C", repo] + list(args), env=self.env, check=True,
            stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()

    def repo(self, path):
        self.git(path, "init", "-q")
        self.git(path, "add", "-A", "-f")
        self.git(path, "commit", "-q", "-m", "x")

    def run_it(self, *args, **env):
        r = subprocess.run(
            ["sh", self.here + "/setup.sh"] + list(args),
            env=dict(self.env, **env), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, universal_newlines=True)
        return r.returncode, r.stdout

    def refuses(self, why, *args, **env):
        rc, out = self.run_it(*args, **env)
        self.assertEqual(rc, 1, out)
        self.assertIn(why, out)
        self.assertEqual(self.read(self.live), "pellcorp")
        self.assertFalse(os.path.lexists(self.link))
        self.assertEqual(
            [n for n in os.listdir(os.path.dirname(self.live)) + os.listdir(
                self.p("root/usr/data")) if n.endswith(".new")], [])

    def test_check_changes_nothing(self):
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        self.assertIn("fits these files", out)
        self.assertIn("step-generation fix not installed", out)
        self.assertIn("phase correction not installed", out)
        self.assertNotIn("no accelerometer", out)
        self.assertEqual(self.git(self.kalico, "status", "--short"), "")

    def test_steps_and_undo(self):
        rc, out = self.run_it("steps")
        self.assertEqual(rc, 0, out)
        self.assertIn("S55klipper_service restart", out)
        self.assertEqual(self.read(self.live), "fixed")
        self.assertIn("already", self.run_it("steps")[1])
        self.assertIn("ok    step-generation fix installed",
                      self.run_it("check")[1])
        rc, out = self.run_it("undo")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.read(self.live), "pellcorp")
        self.assertEqual(self.git(self.kalico, "status", "--short"), "")

    def test_phase_and_undo(self):
        rc, out = self.run_it("phase")
        self.assertEqual(rc, 0, out)
        self.assertIn("steppers: stepper_x, stepper_y", out)
        self.assertEqual(os.readlink(self.link),
                         self.phase + "/phase_correction")
        self.assertEqual(self.read(self.link + "/" + self.lib), "phase lib")
        self.assertIn("its C helper fits", self.run_it("check")[1])
        rc, out = self.run_it("phase")          # again: nothing breaks
        self.assertEqual(rc, 0, out)
        # Klipper would not start with the section and without the plugin
        self.write("root/usr/data/printer_data/config/printer.cfg",
                   "[phase_correction]\nsteppers: stepper_x\n")
        rc, out = self.run_it("undo")
        self.assertEqual(rc, 1)
        self.assertIn("remove [phase_correction] from", out)
        self.assertTrue(os.path.islink(self.link))
        self.write("root/usr/data/printer_data/config/printer.cfg",
                   "#[phase_correction]\n")
        rc, out = self.run_it("undo")
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.lexists(self.link))

    def test_the_repos_own_boot_config_counts(self):
        self.run_it("phase")
        self.write("root/usr/data/k1max/phase_correction.cfg",
                   "[phase_correction]\n")
        self.assertEqual(self.run_it("undo")[0], 1)
        self.assertTrue(os.path.islink(self.link))

    def test_another_kalico(self):
        self.write("root/usr/data/klipper/klippy/chelper/trapq.h", "new")
        self.git(self.kalico, "commit", "-q", "-a", "-m", "y")
        for what in ("steps", "phase"):
            self.refuses("differ from the ones", what)
        self.assertEqual(self.run_it("check")[0], 1)

    def test_a_kalico_update_without_c_changes_still_fits(self):
        self.write("root/usr/data/klipper/klippy/klippy.py", "x")
        self.git(self.kalico, "add", "-A")
        self.git(self.kalico, "commit", "-q", "-m", "y")
        self.assertEqual(self.run_it("steps")[0], 0)

    def test_aug2026(self):
        os.remove(self.kalico + "/klippy/extras/motion_queuing.py")
        for what in ("steps", "phase"):
            self.refuses("nov2026", what)

    def test_refuses_during_a_print(self):
        for what in ("steps", "phase", "undo"):
            for st in ("printing", "paused"):
                self.refuses("a print is running", what, STUB_STATE=st)

    def test_klipper_down_is_no_obstacle(self):
        self.assertEqual(self.run_it("steps", STUB_STATE="unknown")[0], 0)

    def test_damaged_download(self):
        self.write("repo/k1/c_helper.so", "half")
        for what in ("steps", "phase"):
            self.refuses("damaged", what)

    def test_library_that_does_not_load(self):
        for what in ("steps", "phase"):
            self.refuses("can't load", what, STUB_LOADS="0")

    def test_someone_elses_changes_stay(self):
        self.write("root/usr/data/klipper/klippy/chelper/c_helper.so", "own")
        rc, out = self.run_it("steps")
        self.assertEqual(rc, 1)
        self.assertIn("was changed on this printer", out)
        self.assertEqual(self.read(self.live), "own")
        os.symlink("/elsewhere", self.link)
        rc, out = self.run_it("phase")
        self.assertEqual(rc, 1)
        self.assertEqual(os.readlink(self.link), "/elsewhere")

    def test_moved_tag(self):
        self.refuses("nothing installed", "phase", K1_PHASE_COMMIT="0" * 40)
        self.assertFalse(os.path.exists(self.phase))

    def test_another_plugin_version(self):
        self.write("root/usr/data/phase-correction/phase_correction/"
                   "phase_sk.c", "int newer;")
        self.refuses("which is not in k1/", "phase")

    def test_no_numpy(self):
        self.refuses("no numpy", "phase", STUB_NUMPY="0")

    def test_usage(self):
        rc, out = self.run_it("help")
        self.assertEqual(rc, 2)
        self.assertIn("sh setup.sh steps", out)


class FilesCase(unittest.TestCase):
    def test_shipped_libraries(self):
        """SHA256SUMS lists what is in k1/, and they are K1 binaries."""
        with open(SRC + "/k1/SHA256SUMS") as f:
            sums = dict(reversed(line.split()) for line in f)
        libs = [n for n in os.listdir(SRC + "/k1") if n.endswith(".so")]
        self.assertEqual(sorted(sums), sorted(libs))
        for n in libs:
            self.assertEqual(sums[n], sha(os.path.join(SRC, "k1", n)), n)
            with open(os.path.join(SRC, "k1", n), "rb") as f:
                head = f.read(0x28)
            self.assertEqual(head[:5], b"\x7fELF\x01", n)
            self.assertEqual(head[18:20], b"\x08\x00", n)      # MIPS, little
            # o32, MIPS32r2, FP64, nan2008: what the K1's libc is built as
            self.assertEqual(head[36:40], bytes.fromhex("07140070"), n)

    def test_the_guide_names_the_same_versions(self):
        with open(SRC + "/setup.sh") as f:
            sh = f.read()
        with open(SRC + "/README.md") as f:
            text = f.read()
        for cmd in ("check", "steps", "phase", "undo"):
            self.assertIn("setup.sh " + cmd, text)
        self.assertIn("v0.16.0", text)
        self.assertIn("PHASE_TAG=v0.16.0", sh)


if __name__ == "__main__":
    unittest.main()
