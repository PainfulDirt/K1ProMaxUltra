"""Tests of pi/install.sh in --stage mode (copies under $DESTDIR only) and of
pi/k1-pi.env.example.

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_install.py' -v
"""
import os
import re
import subprocess
import tempfile
import unittest

from tests.pi_util import PI_DIR, REPO

INSTALL = os.path.join(PI_DIR, "install.sh")
ENV_EXAMPLE = os.path.join(PI_DIR, "k1-pi.env.example")


def run_install(destdir, *args):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if destdir is not None:
        env["DESTDIR"] = destdir
    return subprocess.run(["sh", INSTALL] + list(args), cwd=REPO, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=60)


class TestInstallStage(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_stage_common(self):
        r = run_install(self.tmp, "--stage", "common")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "opt/k1-pi/k1pi/notify.py")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "opt/k1-pi/k1pi/__init__.py")))
        env = os.path.join(self.tmp, "etc/k1-pi/k1-pi.env")
        self.assertTrue(os.path.isfile(env))
        self.assertEqual(os.stat(env).st_mode & 0o777, 0o640)
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "var/lib/k1-pi")))

    def test_stage_keeps_existing_env(self):
        self.assertEqual(run_install(self.tmp, "--stage", "common").returncode, 0)
        env = os.path.join(self.tmp, "etc/k1-pi/k1-pi.env")
        with open(env, "w") as f:
            f.write("X=1\n")
        r = run_install(self.tmp, "--stage", "common")
        self.assertEqual(r.returncode, 0, r.stdout)
        with open(env) as f:
            self.assertEqual(f.read(), "X=1\n")

    def test_stage_plug(self):
        r = run_install(self.tmp, "--stage", "common", "plug")
        self.assertEqual(r.returncode, 0, r.stdout)
        wrapper = os.path.join(self.tmp, "usr/local/bin/k1-plug")
        self.assertTrue(os.access(wrapper, os.X_OK))
        with open(wrapper) as f:
            text = f.read()
        self.assertIn("cd /opt/k1-pi", text)
        self.assertIn('exec python3 -m k1pi.plug "$@"', text)
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "opt/k1-pi/k1pi/plug.py")))

    def test_stage_watch(self):
        r = run_install(self.tmp, "--stage", "common", "watch")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(os.path.isfile(os.path.join(
            self.tmp, "etc/systemd/system/k1-watch.service")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "opt/k1-pi/k1pi/watch.py")))
        wrapper = os.path.join(self.tmp, "usr/local/bin/k1-silence")
        self.assertTrue(os.access(wrapper, os.X_OK))
        with open(wrapper) as f:
            text = f.read()
        self.assertIn("cd /opt/k1-pi", text)
        self.assertIn('exec python3 -m k1pi.watch --silence "$1"', text)

    def test_stage_timelapse(self):
        r = run_install(self.tmp, "--stage", "common", "timelapse")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(os.path.isfile(os.path.join(
            self.tmp, "etc/systemd/system/k1-timelapse.service")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "opt/k1-pi/k1pi/timelapse.py")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "opt/k1-pi/k1pi/camera.py")))
        with open(INSTALL) as f:
            self.assertIn("apt-get install -y ffmpeg", f.read())

    def test_stage_tailscale_route_writes_sysctl(self):
        r = run_install(self.tmp, "--stage", "tailscale", "--route")
        self.assertEqual(r.returncode, 0, r.stdout)
        path = os.path.join(self.tmp, "etc/sysctl.d/99-k1-tailscale.conf")
        with open(path) as f:
            self.assertIn("net.ipv4.ip_forward = 1", f.read().splitlines())
        self.assertIn("sudo tailscale up --accept-dns=false "
                      "--advertise-routes=192.168.50.2/32", r.stdout)

    def test_stage_tailscale_without_route(self):
        r = run_install(self.tmp, "--stage", "tailscale")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp, "etc/sysctl.d/99-k1-tailscale.conf")))
        self.assertIn("sudo tailscale up --accept-dns=false\n", r.stdout)
        self.assertNotIn("advertise-routes", r.stdout)

    def test_route_needs_tailscale(self):
        r = run_install(self.tmp, "--stage", "common", "--route")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_tailscale_never_runs_up(self):
        with open(INSTALL) as f:
            lines = f.read().splitlines()
        up = [l.strip() for l in lines if "tailscale up" in l]
        self.assertTrue(up)
        for line in up:
            self.assertTrue(line.startswith("echo "), line)
        self.assertFalse([l for l in lines if "authkey" in l.lower()
                          or "auth-key" in l.lower()])
        # the apt source and keyring of the brief
        text = "\n".join(lines)
        self.assertIn("https://pkgs.tailscale.com/stable/debian bookworm main", text)
        self.assertIn("/usr/share/keyrings/tailscale-archive-keyring.gpg", text)
        self.assertIn("bookworm.noarmor.gpg", text)

    def test_stage_spoolman_missing_prints_steps(self):
        r = run_install(self.tmp, "--stage", "spoolman")
        self.assertEqual(r.returncode, 0, r.stdout)
        for text in ("spoolman.zip", "/opt/spoolman", "scripts/install.sh",
                     "SPOOLMAN_HOST=0.0.0.0", "SPOOLMAN_PORT=7912"):
            self.assertIn(text, r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "etc")))

    def test_stage_spoolman_dropin(self):
        os.makedirs(os.path.join(self.tmp, "opt/spoolman"))
        r = run_install(self.tmp, "--stage", "spoolman")
        self.assertEqual(r.returncode, 0, r.stdout)
        dropin = os.path.join(
            self.tmp, "etc/systemd/system/Spoolman.service.d/k1-limits.conf")
        with open(dropin) as f, open(os.path.join(
                PI_DIR, "systemd", "spoolman-limits.conf")) as g:
            self.assertEqual(f.read(), g.read())

    def test_stage_detector(self):
        r = run_install(self.tmp, "--stage", "common", "detector")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(os.path.isfile(os.path.join(
            self.tmp, "etc/systemd/system/k1-detector.service")))
        self.assertTrue(os.path.isdir(
            os.path.join(self.tmp, "var/lib/k1-pi/detector")))
        self.assertIn("K1PI_DETECT_MODEL_URL", r.stdout)

    def test_detector_component_rules(self):
        with open(INSTALL) as f:
            text = f.read()
        body = text[text.index("install_detector() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("dpkg --print-architecture", body)
        self.assertIn("arm64", body)
        self.assertIn("python3 -m venv --system-site-packages", body)
        self.assertIn("pip\" install onnxruntime", body)
        self.assertIn("sha256sum", body)
        # installed disabled: "enable" only in a message to the user
        for line in body.splitlines():
            if "enable" in line:
                self.assertTrue(line.strip().startswith(("log ", "echo ")), line)
        self.assertNotIn("install_unit", body)

    def test_stage_trend(self):
        r = run_install(self.tmp, "--stage", "common", "trend")
        self.assertEqual(r.returncode, 0, r.stdout)
        for name in ("k1-trend-publish.path", "k1-trend-publish.service"):
            self.assertTrue(os.path.isfile(os.path.join(
                self.tmp, "etc/systemd/system", name)), name)
        self.assertTrue(os.path.isfile(
            os.path.join(self.tmp, "opt/k1-pi/k1pi/trend_publish.py")))
        self.assertIn("user k1pi joins group k1lidar", r.stdout)

    def test_trend_joins_lidar_group(self):
        # W3 writes trend.html mode 0640, group k1lidar: k1pi needs the group
        with open(INSTALL) as f:
            text = f.read()
        self.assertIn("\nLIDAR_GROUP=k1lidar\n", text)
        body = text[text.index("install_trend() {"):]
        body = body[:body.index("\n}\n")]
        join = body.index('sys usermod -aG "$LIDAR_GROUP" "$USER_NAME"')
        # before the units start, so the first upload already has the group
        self.assertLess(join, body.index("systemctl enable --now"))
        self.assertLess(join, body.index("systemctl start"))
        # a missing group (LiDAR helper not installed yet) is only reported
        self.assertIn('getent group "$LIDAR_GROUP"', body)

    def test_plug_needs_common(self):
        r = run_install(self.tmp, "--stage", "plug")
        self.assertNotEqual(r.returncode, 0)

    def test_unknown_component_fails(self):
        r = run_install(self.tmp, "--stage", "nosuchthing")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_no_component_fails(self):
        self.assertNotEqual(run_install(self.tmp, "--stage").returncode, 0)

    def test_stage_needs_destdir(self):
        self.assertNotEqual(run_install(None, "--stage", "common").returncode, 0)


class TestEnvExample(unittest.TestCase):
    def lines(self):
        with open(ENV_EXAMPLE) as f:
            return f.read().splitlines()

    def test_env_example_has_no_values_for_secrets(self):
        checked = 0
        for line in self.lines():
            m = re.match(r"^\s*(K1PI_[A-Z0-9_]+)=(.*)$", line)
            if not m:
                continue
            name, value = m.group(1), m.group(2).strip()
            secret = ("TOKEN" in name or "API_KEY" in name
                      or (name.endswith("_URL")
                          and ("NTFY" in name or "TELEGRAM" in name)))
            if secret:
                checked += 1
                self.assertEqual(value, "", name)
        self.assertGreaterEqual(checked, 4)

    def test_env_example_lists_settings(self):
        text = "\n".join(self.lines())
        for name in ("K1PI_PRINTER_URL", "K1PI_PRINTER_FALLBACK_URL",
                     "K1PI_MOONRAKER_API_KEY", "K1PI_SNAPSHOT_URL",
                     "K1PI_STATE_DIR", "K1PI_NOTIFY", "K1PI_NTFY_URL",
                     "K1PI_NTFY_TOKEN", "K1PI_TELEGRAM_TOKEN",
                     "K1PI_TELEGRAM_CHAT"):
            self.assertRegex(text, r"(?m)^#?\s*%s=" % name)

    def test_env_example_parses_as_settings(self):
        from k1pi import config
        env = {}
        for line in self.lines():
            m = re.match(r"^(K1PI_[A-Z0-9_]+)=(.*)$", line)
            if m:
                env[m.group(1)] = m.group(2)
        s = config.Settings.from_env(env)
        self.assertEqual(s.notify, "none")


if __name__ == "__main__":
    unittest.main()
