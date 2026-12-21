"""Checks of every systemd unit in pi/systemd/: runs as k1pi, at a lower
priority than the LiDAR service, with a memory cap and the sandbox options.

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_units.py' -v
"""
import configparser
import glob
import os
import unittest

from tests.pi_util import PI_DIR

UNITS = sorted(glob.glob(os.path.join(PI_DIR, "systemd", "*.service")))


def load(path):
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    with open(path, encoding="utf-8") as f:
        cp.read_file(f)
    return cp


class TestUnits(unittest.TestCase):
    def test_units_exist(self):
        self.assertIn(os.path.join(PI_DIR, "systemd", "k1-watch.service"), UNITS)

    def test_every_unit(self):
        for path in UNITS:
            with self.subTest(unit=os.path.basename(path)):
                svc = load(path)["Service"]
                self.assertEqual(svc.get("User"), "k1pi")
                self.assertGreaterEqual(int(svc.get("Nice")), 10)
                self.assertGreaterEqual(int(svc.get("OOMScoreAdjust")), 300)
                self.assertTrue(svc.get("MemoryMax"))
                self.assertEqual(svc.get("IOSchedulingClass"), "idle")
                self.assertEqual(svc.get("NoNewPrivileges"), "yes")
                self.assertEqual(svc.get("ProtectSystem"), "strict")
                self.assertTrue(svc.get("EnvironmentFile", "")
                                .endswith("/etc/k1-pi/k1-pi.env"))

    def test_k1_watch(self):
        cp = load(os.path.join(PI_DIR, "systemd", "k1-watch.service"))
        svc = cp["Service"]
        expected = {
            "User": "k1pi", "WorkingDirectory": "/opt/k1-pi",
            "EnvironmentFile": "/etc/k1-pi/k1-pi.env",
            "ExecStart": "/usr/bin/python3 -m k1pi.watch",
            "Restart": "on-failure", "RestartSec": "30",
            "Nice": "10", "CPUWeight": "20", "IOSchedulingClass": "idle",
            "MemoryMax": "64M", "OOMScoreAdjust": "300",
            "NoNewPrivileges": "yes", "ProtectSystem": "strict",
            "ProtectHome": "yes", "PrivateTmp": "yes",
            "StateDirectory": "k1-pi", "RuntimeDirectory": "k1-pi",
            "RuntimeDirectoryPreserve": "yes",
        }
        for key, value in expected.items():
            self.assertEqual(svc.get(key), value, key)
        self.assertIn("network-online.target", cp["Unit"].get("After"))
        self.assertEqual(cp["Install"].get("WantedBy"), "multi-user.target")


    def test_k1_timelapse(self):
        cp = load(os.path.join(PI_DIR, "systemd", "k1-timelapse.service"))
        svc = cp["Service"]
        expected = {
            "ExecStart": "/usr/bin/python3 -m k1pi.timelapse",
            "MemoryMax": "384M", "MemoryHigh": "320M", "CPUQuota": "200%",
            "OOMScoreAdjust": "500", "WorkingDirectory": "/opt/k1-pi",
            "ProtectHome": "yes", "PrivateTmp": "yes", "StateDirectory": "k1-pi",
        }
        for key, value in expected.items():
            self.assertEqual(svc.get(key), value, key)


    def test_k1_detector(self):
        cp = load(os.path.join(PI_DIR, "systemd", "k1-detector.service"))
        svc = cp["Service"]
        expected = {
            "ExecStart": "/opt/k1-pi/venv-detector/bin/python -m k1pi.detector",
            "Nice": "15", "CPUQuota": "100%", "MemoryHigh": "448M",
            "MemoryMax": "512M", "OOMScoreAdjust": "800",
            "WorkingDirectory": "/opt/k1-pi", "ProtectHome": "yes",
            "PrivateTmp": "yes", "StateDirectory": "k1-pi",
            "Restart": "on-failure",
        }
        for key, value in expected.items():
            self.assertEqual(svc.get(key), value, key)
        # I4: an OOM kill at every model load must not loop forever
        unit = cp["Unit"]
        self.assertEqual(unit.get("StartLimitIntervalSec"), "3600")
        self.assertEqual(unit.get("StartLimitBurst"), "3")
        # the gate that sets MemoryMax is described where the limit is set
        with open(os.path.join(PI_DIR, "systemd", "k1-detector.service"),
                  encoding="utf-8") as f:
            text = f.read()
        self.assertIn("systemd-run --scope -p MemoryMax=512M", text)
        self.assertIn("--image", text)


if __name__ == "__main__":
    unittest.main()
