"""Tests of the CI tools (FG9): ci/py37_check.py and ci/cfg_lint.py, and the
shape of .github/workflows/ci.yml. The tools run as `python3 -I` subprocesses
on temp files and temp repos; no shell script is run here.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_ci.py'
"""
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY37 = os.path.join(ROOT, "ci", "py37_check.py")
LINT = os.path.join(ROOT, "ci", "cfg_lint.py")

try:
    import jinja2  # noqa: F401
    HAVE_JINJA = True
except ImportError:     # pragma: no cover - depends on the PC
    HAVE_JINJA = False


def run(*args):
    p = subprocess.run([sys.executable, "-I", "-B"] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True, timeout=120)
    return p.returncode, p.stdout


class Py37CheckTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def write(self, name, text):
        path = os.path.join(self._tmp.name, name)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text))
        return path

    def test_py37_flags_walrus(self):
        f = self.write("w.py", "x = 1\nif (n := 3) > 2:\n    pass\n")
        rc, out = run(PY37, f)
        self.assertEqual(rc, 1, out)
        self.assertIn(f + ":2:", out)

    def test_py37_flags_removeprefix(self):
        f = self.write("r.py", "s = 'ab'\n\nt = s.removeprefix('a')\n")
        rc, out = run(PY37, f)
        self.assertEqual(rc, 1, out)
        self.assertIn(f + ":3:", out)
        self.assertIn("removeprefix", out)

    def test_py37_flags_module_functions(self):
        f = self.write("m.py", "import math, shlex\n"
                               "a = math.dist((0, 0), (1, 1))\n"
                               "b = shlex.join(['a'])\n")
        rc, out = run(PY37, f)
        self.assertEqual(rc, 1, out)
        self.assertIn(f + ":2:", out)
        self.assertIn(f + ":3:", out)

    def test_py37_ignores_comments_and_strings(self):
        f = self.write("c.py", "# s.removeprefix( is 3.9\n"
                               "msg = 'math.dist( needs 3.8'\n")
        rc, out = run(PY37, f)
        self.assertEqual(rc, 0, out)

    def test_py37_clean_repo_custom(self):
        files = sorted(os.path.join(ROOT, "custom", n)
                       for n in os.listdir(os.path.join(ROOT, "custom"))
                       if n.endswith(".py"))
        self.assertTrue(files)
        rc, out = run(PY37, *files)
        self.assertEqual(rc, 0, out)

    def test_py37_usage(self):
        rc, _ = run(PY37)
        self.assertEqual(rc, 2)


BOOT = '#!/bin/sh\nPLUGINS="{}"\n'


class LintRepo:
    """A temp repo: root .cfg files, custom/*.py plugins, and the boot
    script's PLUGINS line."""

    def __init__(self, root, plugins=""):
        self.root = root
        os.makedirs(os.path.join(root, "custom"))
        self.write("custom/k1max-boot.sh", BOOT.format(plugins))

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text))

    def lint(self):
        return run(LINT, self.root)


class CfgLintTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def repo(self, plugins=""):
        return LintRepo(self._tmp.name, plugins)

    def test_lint_clean_repo(self):
        r = self.repo()
        r.write("printer.cfg", "[printer]\nkinematics: corexy\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("FAIL", out)

    def test_lint_missing_include(self):
        r = self.repo()
        r.write("printer.cfg", "[include nope.cfg]\n[printer]\nx: 1\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:1", out)
        self.assertIn("nope.cfg", out)

    def test_lint_existing_include_ok(self):
        r = self.repo()
        r.write("printer.cfg", "[include tuning.cfg]  # tuned\n")
        r.write("tuning.cfg", "[printer]\nx: 1\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)

    def test_lint_glob_include_ok(self):
        r = self.repo()
        r.write("printer.cfg",
                "[include /usr/data/k1max/phase_correction*.cfg]\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)

    def test_lint_parse_error(self):
        r = self.repo()
        r.write("printer.cfg", "[printer]\nx: 1\nthis line has no separator\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:3", out)

    def test_lint_cut_at_hash(self):
        # klippy cuts every line at the first '#', also inside a value
        r = self.repo()
        r.write("printer.cfg", "[printer]\nx: 1 # c\n#*# [saved]\n#*# y = 2\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)

    def test_lint_plugin_not_listed(self):
        r = self.repo()
        r.write("custom/foo.py", "def load_config(config):\n    return 1\n")
        r.write("printer.cfg", "[printer]\nx: 1\n\n[foo]\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:4", out)
        self.assertIn("foo", out)

    def test_lint_plugin_prefix_section_not_listed(self):
        r = self.repo()
        r.write("custom/foo.py",
                "def load_config_prefix(config):\n    return 1\n")
        r.write("printer.cfg", "[foo one]\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:1", out)

    def test_lint_listed_plugin_without_file(self):
        r = self.repo("foo ghost")
        r.write("custom/foo.py", "def load_config(config):\n    return 1\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL custom/k1max-boot.sh:2", out)
        self.assertIn("ghost", out)
        self.assertNotIn("foo.py", out)

    def test_lint_no_plugins_line(self):
        r = self.repo()
        r.write("custom/k1max-boot.sh", "#!/bin/sh\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("PLUGINS", out)

    def test_lint_listed_plugin_ok(self):
        r = self.repo("foo")
        r.write("custom/foo.py",
                "def load_config(config):\n"
                "    config.getint('speed', 5)\n"
                "    return 1\n")
        r.write("printer.cfg", "[foo]\nspeed: 7\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)

    def test_lint_unused_option(self):
        r = self.repo("foo")
        r.write("custom/foo.py",
                "def load_config(config):\n"
                "    config.getint('speed', 5)\n"
                "    return 1\n")
        r.write("printer.cfg", "[foo]\nspeed: 7\nsped: 8\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:3", out)
        self.assertIn("sped", out)

    def test_lint_unused_option_prefix_section(self):
        r = self.repo("foo")
        r.write("custom/foo.py",
                "def load_config_prefix(config):\n"
                "    config.get('a')\n"
                "    return 1\n")
        r.write("printer.cfg", "[foo one]\na: 1\nb: 2\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:3", out)

    def test_lint_unused_option_load_error_is_skip(self):
        r = self.repo("foo")
        r.write("custom/foo.py",
                "def load_config(config):\n"
                "    config.get_printer().lookup_object('toolhead')\n")
        r.write("printer.cfg", "[foo]\nspeed: 7\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)
        self.assertIn("SKIP", out)
        self.assertIn("foo", out)

    def test_lint_phase_correction_fail_without_include(self):
        # W4 Task 11 switched check 4 from INFO to FAIL
        r = self.repo()
        r.write("tuning.cfg", "[printer]\nx: 1\n[phase_correction]\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL tuning.cfg:3", out)
        self.assertIn("phase_correction*.cfg", out)

    def test_lint_phase_correction_include_only_ok(self):
        r = self.repo()
        r.write("tuning.cfg",
                "[include /usr/data/k1max/phase_correction*.cfg]\n"
                "[printer]\nx: 1\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)

    def test_lint_phase_correction_fail_after_task11(self):
        r = self.repo()
        r.write("tuning.cfg",
                "[include /usr/data/k1max/phase_correction*.cfg]\n"
                "[phase_correction]\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL tuning.cfg:2", out)

    @unittest.skipUnless(HAVE_JINJA, "jinja2 not installed")
    def test_lint_jinja_error(self):
        r = self.repo()
        r.write("printer.cfg",
                "[gcode_macro OK]\ngcode:\n  {% if x %}G28{% endif %}\n\n"
                "[gcode_macro X]\ngcode:\n  G28\n  {% if %}\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:8", out)
        self.assertIn("X", out)
        self.assertNotIn("OK", out)

    @unittest.skipUnless(HAVE_JINJA, "jinja2 not installed")
    def test_lint_jinja_loopcontrols_and_delayed(self):
        r = self.repo()
        r.write("printer.cfg",
                "[gcode_macro L]\ngcode:\n"
                "  {% for i in range(3) %}{% if i %}{% break %}{% endif %}"
                "{% endfor %}\n  {% set d = {} %}{% do d.update(a=1) %}\n"
                "[delayed_gcode D]\ngcode:\n  {% endif %}\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL printer.cfg:7", out)
        self.assertIn("delayed_gcode D", out)
        self.assertNotIn("gcode_macro L", out)

    def test_lint_sibling_import(self):
        r = self.repo("a")
        r.write("custom/a.py", "from . import b\n\n"
                               "def load_config(config):\n    return 1\n")
        r.write("custom/b.py", "X = 1\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL custom/a.py:1", out)
        self.assertIn("b", out)

    def test_lint_sibling_import_listed_ok(self):
        r = self.repo("a b")
        r.write("custom/a.py", "try:\n    from . import b\nexcept ImportError:\n"
                               "    import b\nimport os\n")
        r.write("custom/b.py", "X = 1\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)

    def test_lint_lidar_service_matches_net_env(self):
        r = self.repo()
        r.write("custom/k1max-net.env",
                "HELPER_ADDR=192.168.50.1\nLIDAR_SERVICE_PORT=7131\n")
        r.write("tuning.cfg", "[x]\na: 1\n[lidar]\nservice: 192.168.50.1:7131\n")
        rc, out = r.lint()
        self.assertEqual(rc, 0, out)
        r.write("tuning.cfg", "[x]\na: 1\n[lidar]\nservice: 10.0.0.1:7131\n")
        rc, out = r.lint()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL tuning.cfg:4", out)

    def test_lint_repo_passes(self):
        rc, out = run(LINT, ROOT)
        self.assertEqual(rc, 0, out)
        for line in out.splitlines():
            self.assertRegex(line, r"^(SKIP|INFO) ")


class WorkflowTest(unittest.TestCase):
    def test_workflow_steps(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml")) as f:
            text = f.read()
        expected = [
            "on: [push, pull_request]",
            "contents: read",
            "runs-on: ubuntu-24.04",
            "actions/checkout@v4",
            "fetch-depth: 0",
            "actions/setup-python@v5",
            "'3.11'",
            "sudo apt-get install -y shellcheck busybox",
            "pip install 'jinja2>=3.1,<3.2'",
            "sh ci/check.sh",
        ]
        pos = 0
        for s in expected:
            i = text.find(s, pos)
            self.assertGreaterEqual(i, 0, s)
            pos = i


if __name__ == "__main__":
    unittest.main()
