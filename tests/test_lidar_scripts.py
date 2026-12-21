"""LiDAR scripts and units (W3): the Pi unit hardened, install.sh reading
custom/k1max-net.env (L5, L4). Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_lidar_scripts.py'
"""
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


if __name__ == "__main__":
    unittest.main()
