"""Drive a GrumpyScreen simulator build headless against the fake Moonraker.

    with Sim(binary, workdir, cfg_extra=...) as s:
        s.scenario("printing")
        s.click(400, 240); s.wait(500)
        s.shot("home.png")
"""
import configparser
import os
import shutil
import signal
import subprocess
import time
import urllib.request

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAKE = os.path.join(ROOT, "fake-moonraker", "fake_moonraker.py")
WPA = os.path.join(ROOT, "src", "tools", "fake_wpa_supplicant.py")
PRINTER_CFG = os.path.join(ROOT, "printer-ro", "grumpyscreen.cfg")
PRINTER_INI = os.path.join(ROOT, "printer-ro", "grumpyscreen.ini")


class Sim:
    def __init__(self, binary, work, port=7199, scenario="idle", extra_cfg=None):
        port = int(os.environ.get("GS_PORT", port))  # two walks side by side
        self.binary = os.path.abspath(binary)
        self.work = os.path.abspath(work)
        self.port = port
        self.first_scenario = scenario
        self.extra_cfg = extra_cfg or {}
        self.ctl = os.path.join(self.work, "ctl")
        self.procs = []

    # -- lifecycle -------------------------------------------------------------
    def __enter__(self):
        try:
            return self._start()
        except BaseException:
            self.__exit__()
            raise

    def _start(self):
        if os.path.isdir(self.work):
            shutil.rmtree(self.work)
        os.makedirs(self.work)
        self._write_cfg()
        self.fake = subprocess.Popen(
            ["python3", "-I", FAKE, "--port", str(self.port), "--scenario", self.first_scenario,
             "--work", self.work], stdout=open(os.path.join(self.work, "fake.log"), "w"),
            stderr=subprocess.STDOUT)
        self.procs.append(self.fake)
        self._wait_http()
        wpa = os.path.join(self.work, "wpa")
        os.makedirs(wpa)
        self.procs.append(subprocess.Popen(
            ["python3", "-I", WPA, "--dir", wpa, "--known", "K1-Lab:secret"],
            stdout=open(os.path.join(self.work, "wpa.log"), "w"), stderr=subprocess.STDOUT))
        time.sleep(0.3)
        env = dict(os.environ, SDL_VIDEODRIVER="offscreen", GS_SIM_CTL=self.ctl,
                   WPA_SUPPLICANT_SOCKET=wpa,
                   CONFIG_FILE=os.path.join(self.work, "grumpyscreen.cfg"),
                   CONFIG_OVERRIDE_FILE=os.path.join(self.work, "grumpyscreen.ini"),
                   HOME=self.work)
        argv = [self.binary]
        if os.environ.get("GS_GDB"):  # a backtrace in app.log if it crashes
            argv = ["gdb", "-q", "-batch", "-ex", "run", "-ex", "bt 30", "--args", self.binary]
            if os.environ.get("GS_GDB") != "1":  # a command file
                argv = ["gdb", "-q", "-batch", "-x", os.environ["GS_GDB"], "--args", self.binary]
                if os.environ["GS_GDB"].endswith(".py"):
                    argv = ["gdb", "-q", "-batch", "-ex", "source " + os.environ["GS_GDB"], "--args", self.binary]
        self.app = subprocess.Popen(argv, cwd=self.work, env=env,
                                    stdout=open(os.path.join(self.work, "app.log"), "w"),
                                    stderr=subprocess.STDOUT)
        self.procs.append(self.app)
        time.sleep(1.5)
        self.cmd("wait 1500")
        return self

    def __exit__(self, *a):
        for p in reversed(self.procs):
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
                try:
                    p.wait(3)
                except subprocess.TimeoutExpired:
                    p.kill()

    def _write_cfg(self):
        cp = configparser.RawConfigParser()
        cp.optionxform = str
        cp.read(PRINTER_CFG)
        cp.set("moonraker", "host", "127.0.0.1")
        cp.set("moonraker", "port", str(self.port))
        cp.set("ui", "display_sleep_sec", "-1")
        # the camera of the fake (never the real printer's); the idle clock
        # off unless a run asks for it (it would cover timed screenshots)
        if not cp.has_section("k1max"):
            cp.add_section("k1max")
        cp.set("k1max", "snapshot_url", "http://127.0.0.1:%d/webcam/?action=snapshot" % self.port)
        cp.set("k1max", "clock_after_sec", "0")
        for sec, kv in self.extra_cfg.items():
            if not cp.has_section(sec):
                cp.add_section(sec)
            for k, v in kv.items():
                cp.set(sec, k, v.replace("{work}", self.work).replace("{port}", str(self.port)))
        with open(os.path.join(self.work, "grumpyscreen.cfg"), "w") as f:
            cp.write(f)
        shutil.copy(PRINTER_INI, os.path.join(self.work, "grumpyscreen.ini"))

    def _wait_http(self):
        for _ in range(50):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/sim/log" % self.port, timeout=1).read()
                return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("fake moonraker did not start")

    # -- control ---------------------------------------------------------------
    def cmd(self, *lines, timeout=float(os.environ.get("GS_TIMEOUT", "30"))):
        done = self.ctl + ".done"
        if os.path.exists(done):
            os.unlink(done)
        tmp = self.ctl + ".tmp"
        with open(tmp, "w") as f:
            f.write("\n".join(lines) + "\n")
        os.rename(tmp, self.ctl)
        t0 = time.time()
        while not os.path.exists(done):
            if self.app.poll() is not None:
                raise RuntimeError("simulator exited (%s), see %s/app.log" % (self.app.returncode, self.work))
            if time.time() - t0 > timeout:
                raise RuntimeError("simulator did not answer: " + " / ".join(lines))
            time.sleep(0.02)
        os.unlink(done)

    def click(self, x, y, wait=400):
        self.cmd("click %d %d" % (x, y), "wait %d" % wait)

    def drag(self, x1, y1, x2, y2, wait=600):
        self.cmd("drag %d %d %d %d" % (x1, y1, x2, y2), "wait %d" % wait)

    def wait(self, ms):
        self.cmd("wait %d" % ms)

    def shot(self, png):
        ppm = os.path.join(self.work, "shot.ppm")
        self.cmd("shot " + ppm)
        os.makedirs(os.path.dirname(os.path.abspath(png)), exist_ok=True)
        Image.open(ppm).save(png)
        name = os.path.splitext(os.path.basename(png))[0]
        if os.environ.get("GS_LINT_DIR") and not name.startswith("_"):  # layout lint of the frame (not of probes)
            d = os.environ["GS_LINT_DIR"]
            os.makedirs(d, exist_ok=True)
            self.lint(os.path.join(d, name + ".txt"))
        return png

    def lint(self, path):
        """layout findings of the frame on screen (sim_driver.cpp lint())"""
        self.cmd("lint " + os.path.abspath(path))
        return open(path).read()

    def scenario(self, name, wait=1200):
        urllib.request.urlopen("http://127.0.0.1:%d/sim/scenario?name=%s" % (self.port, name),
                               timeout=5).read()
        self.wait(wait)

    def console(self, msg):
        urllib.request.urlopen("http://127.0.0.1:%d/sim/console?msg=%s" % (
            self.port, urllib.request.quote(msg)), timeout=5).read()

    def fail(self, prefix, msg):
        urllib.request.urlopen("http://127.0.0.1:%d/sim/fail?prefix=%s&msg=%s" % (
            self.port, urllib.request.quote(prefix), urllib.request.quote(msg)), timeout=5).read()

    def log(self):
        import json
        return json.loads(urllib.request.urlopen("http://127.0.0.1:%d/sim/log" % self.port,
                                                 timeout=5).read())

    def scripts(self):
        return [h["params"].get("script") for h in self.log()
                if h["method"] == "printer.gcode.script" and h.get("params")]
