"""Tests of the LiDAR trend page publisher (pi/k1pi/trend_publish.py,
contract "LiDAR trend page") and Moonraker.upload.

Run from the repo root:
    python3 -I -m unittest discover -s tests -t . -p 'test_pi_trend_publish.py' -v
"""
import configparser
import json
import logging
import os
import tempfile
import unittest
from unittest import mock

from tests.pi_util import PI_DIR, FakeOpener
from k1pi import trend_publish  # noqa: E402
from k1pi.moonraker import Moonraker, MoonrakerError  # noqa: E402

PAGE = b"<!doctype html><title>LiDAR trend</title>\n"


class FakeClient:
    def __init__(self, error=None):
        self.uploads = []
        self.error = error

    def upload(self, filename, data, root="config", path=""):
        self.uploads.append({"filename": filename, "data": data, "root": root,
                             "path": path})
        if self.error:
            raise self.error
        return {"action": "create_file"}


class PublishCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.page = os.path.join(self._tmp.name, "trend.html")
        with open(self.page, "wb") as f:
            f.write(PAGE)
        os.utime(self.page, (1000, 1000))
        self.stamp = os.path.join(self._tmp.name, "state", "trend-publish.stamp")
        p = mock.patch.object(trend_publish, "STAMP_FILE", self.stamp)
        p.start()
        self.addCleanup(p.stop)
        trend_publish._published.clear()

    def tearDown(self):
        self._tmp.cleanup()


class TestPublish(PublishCase):
    def test_publish_uploads_multipart(self):
        client = FakeClient()
        self.assertTrue(trend_publish.publish(self.page, client))
        self.assertEqual(client.uploads, [{"filename": "trend.html", "data": PAGE,
                                           "root": "config", "path": "lidar"}])

    def test_publish_missing_file_returns_false(self):
        client = FakeClient()
        self.assertFalse(trend_publish.publish(
            os.path.join(self._tmp.name, "nope.html"), client))
        self.assertEqual(client.uploads, [])

    def test_publish_skips_unchanged(self):
        client = FakeClient()
        self.assertTrue(trend_publish.publish(self.page, client))
        self.assertTrue(trend_publish.publish(self.page, client))
        self.assertEqual(len(client.uploads), 1)
        # a new process (the oneshot unit) remembers it through the stamp
        trend_publish._published.clear()
        self.assertTrue(trend_publish.publish(self.page, client))
        self.assertEqual(len(client.uploads), 1)
        # a change uploads again
        os.utime(self.page, (2000, 2000))
        self.assertTrue(trend_publish.publish(self.page, client))
        self.assertEqual(len(client.uploads), 2)

    def test_publish_upload_error_returns_false(self):
        for error in (OSError("boom"), MoonrakerError("/server/files/upload: HTTP 500")):
            client = FakeClient(error)
            with self.assertLogs("k1pi.trend_publish", "WARNING") as cm:
                self.assertFalse(trend_publish.publish(self.page, client))
            self.assertEqual(len(cm.output), 1)
            # not remembered: the next call tries again
            client.error = None
            self.assertTrue(trend_publish.publish(self.page, client))
            self.assertEqual(len(client.uploads), 2)
            trend_publish._published.clear()
            os.remove(self.stamp)

    def test_main(self):
        client = FakeClient()
        with mock.patch.object(trend_publish, "Moonraker",
                               return_value=client) as mr:
            rc = trend_publish.main([self.page], {"K1PI_PRINTER_URL": "http://p:7125"})
        self.assertEqual(rc, 0)
        mr.assert_called_once_with("http://p:7125", "", timeout=30.0)
        self.assertEqual(len(client.uploads), 1)
        with mock.patch.object(trend_publish, "Moonraker",
                               return_value=FakeClient(OSError("x"))), \
                self.assertLogs("k1pi.trend_publish", "WARNING"):
            os.utime(self.page, (3000, 3000))
            self.assertEqual(trend_publish.main([self.page], {}), 1)


class TestMoonrakerUpload(unittest.TestCase):
    def test_upload_is_multipart(self):
        opener = FakeOpener(json.dumps(
            {"result": {"action": "create_file"}}).encode())
        client = Moonraker("http://printer:7125", api_key="k" * 32, opener=opener)
        result = client.upload("trend.html", PAGE, root="config", path="lidar")
        self.assertEqual(result, {"action": "create_file"})
        url, method, headers, body = opener.calls[0]
        self.assertEqual((url, method),
                         ("http://printer:7125/server/files/upload", "POST"))
        ctype = FakeOpener.header(opener.calls[0], "Content-Type")
        self.assertTrue(ctype.startswith("multipart/form-data; boundary="), ctype)
        boundary = ctype.split("boundary=", 1)[1].encode()
        parts = body.split(b"--" + boundary)
        self.assertEqual(parts[0], b"")
        self.assertEqual(parts[-1], b"--\r\n")
        fields = parts[1:-1]
        self.assertEqual(len(fields), 3)
        self.assertIn(b'name="root"\r\n\r\nconfig\r\n', fields[0])
        self.assertIn(b'name="path"\r\n\r\nlidar\r\n', fields[1])
        # the file goes last
        self.assertIn(b'name="file"; filename="trend.html"', fields[2])
        self.assertTrue(fields[2].endswith(b"\r\n\r\n" + PAGE + b"\r\n"))
        self.assertNotIn(boundary, PAGE)

    def test_upload_error(self):
        client = Moonraker("http://printer:7125", opener=FakeOpener(OSError("x")))
        with self.assertRaises(MoonrakerError) as cm:
            client.upload("trend.html", PAGE, path="lidar")
        self.assertEqual(str(cm.exception), "/server/files/upload: OSError")


class TestUnits(unittest.TestCase):
    def load(self, name):
        cp = configparser.ConfigParser(strict=False, interpolation=None)
        cp.optionxform = str
        with open(os.path.join(PI_DIR, "systemd", name), encoding="utf-8") as f:
            cp.read_file(f)
        return cp

    def test_path_unit(self):
        cp = self.load("k1-trend-publish.path")
        self.assertEqual(cp["Path"].get("PathModified"),
                         "/var/lib/k1-lidar/trend.html")
        self.assertEqual(cp["Path"].get("Unit"), "k1-trend-publish.service")
        self.assertTrue(cp["Install"].get("WantedBy"))

    def test_service_unit(self):
        svc = self.load("k1-trend-publish.service")["Service"]
        self.assertEqual(svc.get("Type"), "oneshot")
        self.assertEqual(svc.get("User"), "k1pi")
        self.assertEqual(svc.get("MemoryMax"), "32M")
        self.assertEqual(svc.get("ExecStart"), "/usr/bin/python3 -m k1pi.trend_publish")
        # a oneshot must not remove the RuntimeDirectory the others share
        self.assertIsNone(svc.get("RuntimeDirectory"))


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
