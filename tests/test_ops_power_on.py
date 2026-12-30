"""custom/power-on.sh: the bed preheat only right after switching on."""
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PowerOnTests(unittest.TestCase):
    def run_it(self, uptime, not_ready=0):
        sent, left = [], [not_ready]

        class H(BaseHTTPRequestHandler):
            def reply(self, r):
                b = json.dumps({"result": r}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                left[0] -= 1
                self.reply({"state": "ready" if left[0] < 0 else "startup"})

            def do_POST(self):
                n = int(self.headers["Content-Length"])
                sent.append(json.loads(self.rfile.read(n))["script"])
                self.reply("ok")

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                os.mkdir(d + "/proc")
                if uptime is not None:
                    with open(d + "/proc/uptime", "w") as f:
                        f.write(uptime)
                env = dict(os.environ, K1MAX_ROOT=d, K1MAX_POLL="0",
                           K1MAX_CUSTOM=ROOT + "/custom",
                           K1MAX_MOONRAKER="http://127.0.0.1:%d"
                           % srv.server_port)
                subprocess.run(["sh", ROOT + "/custom/power-on.sh"], env=env,
                               check=True, timeout=60)
        finally:
            srv.shutdown()
            srv.server_close()
        return sent

    def test_after_switching_on(self):
        self.assertEqual(self.run_it("41.5 80.1\n"), ["_POWER_ON_PREHEAT"])

    def test_waits_for_klipper(self):
        self.assertEqual(self.run_it("41.5 80.1\n", not_ready=3),
                         ["_POWER_ON_PREHEAT"])

    def test_not_long_after_boot_or_without_uptime(self):
        self.assertEqual(self.run_it("4000.0 1.0\n"), [])
        self.assertEqual(self.run_it(None), [])


if __name__ == "__main__":
    unittest.main()
