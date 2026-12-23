#!/usr/bin/env python3
"""The MIPS (K1) binary under qemu-user in a container, against the fake
Moonraker, through idle (idle clock after 5 s) -> a live print start (new
start_report.py status) -> starting (old plugin) -> printing -> paused ->
done (print-done page: camera picture fetched and decoded on the MIPS code)
-> error -> idle: qemu_smoke.py MIPS_BINARY WORKDIR
QEMU_DIR = a folder with qemu-mipsel-static (e.g. from Debian's
qemu-user-static package). In a container because qemu-user passes host
devices through: on the host the binary would open the PC's /dev/fb0. No
framebuffer or touch in there: this proves start-up, the Moonraker
traffic and that it stays up, not the drawing."""
import os, sys, time, subprocess, urllib.request, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import simlib
binary = sys.argv[1]; work = sys.argv[2]
s = simlib.Sim(binary, work, port=7299, scenario="idle",
               extra_cfg={"k1max": {"start_report_path": "{work}/print_starts.jsonl",
                                    "clock_after_sec": "5"}})
import shutil
if os.path.isdir(s.work): shutil.rmtree(s.work)
os.makedirs(s.work); s._write_cfg()
fake = subprocess.Popen(["python3", "-I", simlib.FAKE, "--port", "7299", "--scenario", "idle", "--work", s.work],
                        stdout=open(os.path.join(s.work, "fake.log"), "w"), stderr=subprocess.STDOUT)
s._wait_http()
env = dict(os.environ, CONFIG_FILE=os.path.join(s.work, "grumpyscreen.cfg"),
           CONFIG_OVERRIDE_FILE=os.path.join(s.work, "grumpyscreen.ini"), HOME=s.work)
wpa = os.path.join(s.work, "wpa"); os.makedirs(wpa)
wp = subprocess.Popen(["python3", "-I", simlib.WPA, "--dir", wpa, "--known", "K1-Lab:secret"],
                      stdout=open(os.path.join(s.work, "wpa.log"), "w"), stderr=subprocess.STDOUT)
time.sleep(0.3)
Q = os.environ["QEMU_DIR"]
bdir = os.path.dirname(os.path.abspath(binary))
name = "gs-qemu-%d" % os.getpid()
app = subprocess.Popen(["docker", "run", "--rm", "--name", name, "--network", "host",
                        "-v", Q + ":" + Q + ":ro", "-v", bdir + ":" + bdir + ":ro", "-v", s.work + ":" + s.work,
                        "-w", s.work,
                        "-e", "CONFIG_FILE=" + env["CONFIG_FILE"], "-e", "CONFIG_OVERRIDE_FILE=" + env["CONFIG_OVERRIDE_FILE"],
                        "-e", "HOME=" + s.work, "-e", "WPA_SUPPLICANT_SOCKET=" + wpa,
                        "debian:bookworm-slim", Q + "/qemu-mipsel-static", "-cpu", "24Kf", os.path.abspath(binary)],
                       stdout=open(os.path.join(s.work, "app.log"), "w"), stderr=subprocess.STDOUT)
def scen(n):
    urllib.request.urlopen("http://127.0.0.1:7299/sim/scenario?name=" + n, timeout=5).read()
try:
    for scn, t in [("idle", 12), ("start_live", 6), ("+step", 6), ("starting", 8), ("printing", 15),
                   ("paused", 6), ("done", 25), ("error", 8), ("idle", 10)]:
        if scn == "+step":
            urllib.request.urlopen("http://127.0.0.1:7299/sim/start?step=9&into=30", timeout=5).read()
        else:
            scen(scn)
        time.sleep(t)
        print(scn, "alive" if app.poll() is None else "EXITED %s" % app.returncode, flush=True)
    hist = json.loads(urllib.request.urlopen("http://127.0.0.1:7299/sim/log", timeout=5).read())
    import collections
    print("rpcs:", dict(collections.Counter(h.get("method") for h in hist)))
finally:
    subprocess.run(["docker", "kill", name], capture_output=True)
    fake.terminate(); wp.terminate(); time.sleep(0.5); fake.kill(); wp.kill()
    log = json.loads(urllib.request.urlopen("http://127.0.0.1:7299/sim/log", timeout=2).read()) if False else None
print(open(os.path.join(s.work, "app.log")).read()[-1500:])
