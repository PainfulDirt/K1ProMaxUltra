"""LiDAR scripts and units (W3): the Pi unit hardened, install.sh reading
custom/k1max-net.env (L5, L4); the bridge surviving accept errors (L6), the
camera hardened (L7), lidar-start.sh reading k1max-net.env (L4). Run from
the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_scripts.py'
"""
import errno
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CUSTOM = os.path.join(ROOT, "custom")
if CUSTOM not in sys.path:
    sys.path.insert(0, CUSTOM)

NET_ENV = """# test copy (contract keys)
ETH0_ADDR=192.168.50.2
ETH0_PREFIX=30
HELPER_ADDR=192.168.50.1
LIDAR_BRIDGE_PORT=7130
LIDAR_SERVICE_PORT=7131
"""


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read(rel):
    with open(os.path.join(ROOT, rel)) as f:
        return f.read()


class TestPiUnit(unittest.TestCase):
    def test_unit_hardened(self):
        unit = _read("helper/k1-lidar.service")
        lines = [l.strip() for l in unit.splitlines()]
        for want in ("User=k1lidar", "Group=k1lidar",
                     "StateDirectory=k1-lidar",
                     "NoNewPrivileges=yes", "ProtectSystem=strict",
                     "ProtectHome=yes", "PrivateTmp=yes",
                     "ReadWritePaths=/var/lib/k1-lidar",
                     "EnvironmentFile=/etc/default/k1-lidar",
                     "OOMScoreAdjust=-500", "Restart=always"):
            self.assertIn(want, lines, want)
        self.assertNotIn("192.168.", unit)
        self.assertNotIn("10.0.1.28", unit)

    def test_unit_execstart_from_env(self):
        unit = _read("helper/k1-lidar.service")
        self.assertIn(
            "ExecStart=/usr/bin/python3 /opt/k1-lidar/lidar_service.py"
            " --printer ${ETH0_ADDR}:${LIDAR_BRIDGE_PORT}"
            " --listen ${HELPER_ADDR}:${LIDAR_SERVICE_PORT}"
            " --allow ${ETH0_ADDR} --data /var/lib/k1-lidar", unit)


class TestInstall(unittest.TestCase):
    def test_install_reads_net_env(self):
        sh = _read("helper/install.sh")
        self.assertIn("custom/k1max-net.env", sh)
        self.assertNotIn("10.0.1.28", sh)
        self.assertIn("/etc/default/k1-lidar", sh)

    def test_install_user_and_files(self):
        sh = _read("helper/install.sh")
        self.assertIn("useradd --system", sh)
        self.assertIn("k1lidar", sh)
        self.assertIn("chown -R k1lidar:k1lidar /var/lib/k1-lidar", sh)
        self.assertNotIn("runs as root", sh)
        self.assertIn("lidar_checks.py", sh)

    def test_install_copies_spikes(self):
        # the FL8-FL10 spike scripts run on the Pi, next to lidar.py
        sh = _read("helper/install.sh")
        self.assertIn('"$R"/helper/spike_*.py', sh)
        spikes = sorted(f for f in os.listdir(os.path.join(ROOT, "helper"))
                        if f.startswith("spike_") and f.endswith(".py"))
        self.assertEqual(spikes, ["spike_shrink.py", "spike_tare.py",
                                  "spike_zdrift.py"])
        for f in spikes:
            self.assertIn(f, sh)

    def test_data_dir_group_traversable(self):
        # W6's k1pi (in group k1lidar) reads /var/lib/k1-lidar/trend.html:
        # the folder is 0750, group k1lidar, after the chown, and systemd's
        # StateDirectory keeps that mode
        sh = _read("helper/install.sh")
        own = sh.index("chown -R k1lidar:k1lidar /var/lib/k1-lidar")
        mode = sh.index("chmod 0750 /var/lib/k1-lidar")
        self.assertGreater(mode, own)
        unit = [l.strip() for l in
                _read("helper/k1-lidar.service").splitlines()]
        self.assertIn("StateDirectoryMode=0750", unit)


class TestBridge(unittest.TestCase):
    def setUp(self):
        import types
        self.br = _load("custom/lidar-bridge.py", "lidar_bridge_t")
        self.slept = []
        self.br.time = types.SimpleNamespace(sleep=self.slept.append)

    def test_bridge_args(self):
        self.assertEqual(
            self.br.parse_args(["--bind", "192.168.50.2", "7130",
                                "192.168.50.1"]),
            ("192.168.50.2", 7130, {"192.168.50.1"}))
        self.assertEqual(self.br.parse_args(["7130", "a", "b"]),
                         ("0.0.0.0", 7130, {"a", "b"}))

    def test_bridge_args_bad(self):
        import contextlib
        import io
        for argv in ([], ["7130"], ["--bind"], ["x", "a"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit, msg=argv):
                    self.br.parse_args(argv)

    def test_bridge_accept_error_survives(self):
        class Srv:
            def accept(self):
                raise OSError(errno.ECONNABORTED, "aborted")
        self.br.log = lambda msg: None
        self.assertIsNone(self.br.accept_one(Srv()))
        self.assertEqual(self.slept, [1.0])

    def test_bridge_refuses_other_clients(self):
        closed = []

        class Conn:
            def close(self):
                closed.append(True)

        class Srv:
            def accept(self):
                return Conn(), ("10.0.0.9", 5)
        self.assertIsNone(self.br.accept_one(Srv(), {"192.168.50.1"}))
        self.assertEqual(closed, [True])

    def test_bridge_setsockopt_error_survives(self):
        closed = []

        class Conn:
            def setsockopt(self, *a):
                raise OSError(errno.EINVAL, "bad")

            def close(self):
                closed.append(True)

        class Srv:
            def accept(self):
                return Conn(), ("192.168.50.1", 5)
        self.br.log = lambda msg: None
        self.assertIsNone(self.br.accept_one(Srv()))
        self.assertEqual(closed, [True])

    def test_bridge_import_has_no_side_effects(self):
        src = _read("custom/lidar-bridge.py")
        self.assertIn('if __name__ == "__main__":', src)


class FakeDev:
    ready = True

    def __init__(self):
        self.calls = []

    def capture_jpeg(self, res=1, laser=False, timeout=15.0):
        self.calls.append((res, laser, timeout))
        return b"\xff\xd8jpeg"


class TestDirect(unittest.TestCase):
    def setUp(self):
        self.dr = _load("custom/lidar-direct.py", "lidar_direct_t")

    def test_direct_camera_bind_arg(self):
        a = self.dr.parse_args(["--camera-port", "8081", "--camera-bind",
                                "10.0.1.28"])
        self.assertEqual(a["camera_bind"], "10.0.1.28")
        self.assertEqual(a["camera_port"], 8081)
        a = self.dr.parse_args([])
        self.assertEqual(a, {"socket": "/tmp/ai_server_uds",
                             "port": self.dr.ls.PORT, "mode": 0,
                             "camera_port": None, "camera_bind": ""})
        self.assertEqual(self.dr.parse_args(["--stream-mode", "1"])["mode"],
                         1)

    def test_camera_res_capped_and_timeout(self):
        self.assertEqual(self.dr.CAMERA_MAX_RES, 1)
        self.assertEqual(self.dr.CAMERA_CAPTURE_TIMEOUT, 4.0)
        srv = object.__new__(self.dr.Server)
        srv.dev = FakeDev()
        srv.flow = srv.laser = False
        srv.cam_jpeg, srv.cam_time = None, 0.0
        srv.light = lambda on: None
        for res in (3, 2, 1, 0):
            jpg, state = srv.camera_capture(res, False)
            self.assertEqual(state, "live")
        self.assertEqual([c[0] for c in srv.dev.calls], [1, 1, 1, 0])
        self.assertTrue(all(c[2] == 4.0 for c in srv.dev.calls))

    def test_camera_no_wildcard_cors(self):
        src = _read("custom/lidar-direct.py")
        self.assertNotIn("Access-Control-Allow-Origin: *", src)
        self.assertNotIn("Access-Control-Allow-Origin", src)

    def test_camera_binds_camera_bind(self):
        src = _read("custom/lidar-direct.py")
        self.assertIn("web.bind((self.camera_bind, self.camera_port))", src)


class TestSerial(unittest.TestCase):
    def test_capture_jpeg_timeout(self):
        import lidar_serial as ls
        d = object.__new__(ls.LidarSerial)
        calls = []

        def request(cmd, payload=b"", timeout=None, _checked=False):
            calls.append((cmd, timeout))
            if cmd == ls.CAPTURE_IR:
                return b"\x00\x00\x00"
            return b""
        d.request = request
        d.pipeline = lambda *a: iter(())
        with self.assertRaises(ls.LidarError):   # 0 bytes: incomplete
            d.capture_jpeg(1, timeout=4.0)
        self.assertIn((ls.CAPTURE_IR, 4.0), calls)
        calls[:] = []
        with self.assertRaises(ls.LidarError):
            d.capture_jpeg(3)
        self.assertIn((ls.CAPTURE_IR, 15.0), calls)


class TestStartScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lidar_start_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = os.path.join(self.tmp, "k1max-net.env")
        with open(self.env, "w") as f:
            f.write(NET_ENV)

    def _check(self, svc):
        cfg = os.path.join(self.tmp, "tuning.cfg")
        with open(cfg, "w") as f:
            f.write("[other]\nservice: 1.1.1.1:1\n\n[lidar]\nx_offset: -36\n"
                    "service: %s   # the Pi\n\n[next]\n" % (svc,))
        script = ('. "$1/k1max-lib.sh"; LIDAR_START_LIB=1; . "$1/lidar-start.sh";'
                  ' load_net_env "$2"; check_service_addr "$3"')
        return subprocess.run(
            ["sh", "-c", script, "sh", CUSTOM, self.env, cfg],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, timeout=30)

    def test_start_script_reads_net_env(self):
        src = _read("custom/lidar-start.sh")
        self.assertIn('load_net_env "$C/k1max-net.env"', src)
        self.assertIn("k1_conf_get", src)
        # W4: the file is read, never sourced
        self.assertNotRegex(src, r'(^|\s)\. +"?\$C/k1max-net\.env')
        self.assertNotIn("LIDAR_HELPER=", src)
        self.assertIsNone(re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
                                    "\n".join(l for l in src.splitlines()
                                              if "127.0.0.1" not in l)))

    def test_start_script_service_check(self):
        r = self._check("10.0.0.9:7131")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("WARNING", r.stdout)
        self.assertIn("10.0.0.9:7131", r.stdout)
        self.assertIn("192.168.50.1:7131", r.stdout)
        for ok in ("192.168.50.1:7131", "127.0.0.1:7131", "localhost:7131"):
            r = self._check(ok)
            self.assertEqual((r.returncode, r.stdout), (0, ""), ok)

    def test_start_script_bridge_supervised(self):
        src = _read("custom/lidar-start.sh")
        self.assertIn("touch /tmp/lidar-bridge.run", src)
        self.assertIn("lidar-bridge.py\" --bind", src)
        i = src.index("rm -f /tmp/lidar-bridge.run")
        self.assertLess(i, src.index("stop lidar-bridge.py"))

    def test_scripts_parse(self):
        r = subprocess.run(["sh", "-n", os.path.join(CUSTOM, "lidar-start.sh")],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        self.assertEqual(r.returncode, 0, r.stdout)


if __name__ == "__main__":
    unittest.main()
