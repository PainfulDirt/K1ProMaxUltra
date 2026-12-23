"""Test fixture for the BusyBox sh ops scripts in custom/.

The scripts prefix every absolute path with $R (K1MAX_ROOT), so a test runs
them against a temporary fake root:

    with tempfile.TemporaryDirectory() as tmp:
        fr = FakeRoot(tmp)
        fr.custom_copy(["check-updates.sh"])
        with FakeMoonraker(fr) as mr:
            fr.write("fake/print_state", "standby")
            res = run_sh(fr.custom("check-updates.sh"), [], fr.env())

The PATH a script sees holds only the stub dir, a busybox applet dir and
symlinks to git and python3, so nothing reaches the real system: ip,
ifconfig, ping, crond, reboot and passwd exist only as stubs.
"""
import http.server
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CUSTOM_SRC = os.path.join(REPO_ROOT, "custom")
BUSYBOX = shutil.which("busybox")
# The shell the scripts run under. Not `busybox sh`: Ubuntu's busybox ash
# (FEATURE_SH_STANDALONE) runs its own applets before searching PATH, so the
# stubs below would be bypassed and the real ip, crond, ifconfig or reboot
# applet would run. dash is an Almquist shell like ash and honours PATH; the
# other applets (sed, grep, find, tar...) still come from busybox.
SHELL = shutil.which("dash") or "/bin/sh"

# never real, always stubs (they would touch the network or the machine)
DANGEROUS = ("ip", "ifconfig", "ping", "crond", "reboot", "passwd",
             "poweroff", "halt", "shutdown", "init", "ifup", "ifdown",
             "route", "udhcpc", "killall", "killall5", "pkill", "su", "sudo")
# busybox applets that exec another command: the host's tools are used,
# because busybox would run its own applet of that name before PATH
SPAWNERS = ("env", "xargs", "setsid", "nohup", "nice", "timeout", "chroot",
            "chpst", "start-stop-daemon", "flock", "time")
# used when busybox is not installed
FALLBACK_TOOLS = (
    "sh", "awk", "basename", "cat", "chmod", "cmp", "cp", "cut", "date",
    "df", "dirname", "du", "env", "expr", "find", "grep", "gzip", "head",
    "id", "kill", "ln", "ls", "mkdir", "mktemp", "mv", "od", "printf",
    "readlink", "realpath", "rm", "rmdir", "sed", "seq", "setsid", "sleep",
    "sort", "stat", "tail", "tar", "tee", "touch", "tr", "true", "false",
    "uniq", "wc", "xargs")

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_TERMINAL_PROMPT": "0",
}


def git(cwd, *args, check=True):
    """Run git in cwd with a clean config; return stdout."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "HOME": cwd, "LC_ALL": "C"}
    env.update(GIT_ENV)
    res = subprocess.run(["git"] + list(args), cwd=cwd, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True)
    if check and res.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), res.stderr))
    return res.stdout.strip()


class FakeRoot:
    """A fake printer root (K1MAX_ROOT) plus stub and tool dirs next to it."""

    def __init__(self, tmpdir):
        self.tmp = os.path.realpath(tmpdir)
        self.root = os.path.join(self.tmp, "root")
        self.stubs = os.path.join(self.tmp, "stubs")
        self.bin = os.path.join(self.tmp, "bin")
        self.calls_dir = os.path.join(self.root, "calls")
        self.home = os.path.join(self.tmp, "home")
        self.moonraker_url = "http://127.0.0.1:9"
        self.custom_dir = self.path("/usr/data/pellcorp-overrides/custom")
        for d in (self.root, self.stubs, self.bin, self.calls_dir, self.home,
                  self.path("/tmp"), self.path("/fake"),
                  self.path("/usr/data/printer_data/config"),
                  self.path("/usr/data/printer_data/logs"),
                  self.path("/usr/data/backups"), self.custom_dir):
            os.makedirs(d, exist_ok=True)
        self._make_bin()
        for name in DANGEROUS:
            self.stub(name, "exit 0")

    def _make_bin(self):
        if BUSYBOX:
            out = subprocess.run([BUSYBOX, "--list"], stdout=subprocess.PIPE,
                                 universal_newlines=True).stdout
            for name in out.split():
                if name in DANGEROUS or name in ("sh", "ash", "hush") or "/" in name:
                    continue
                os.symlink(BUSYBOX, os.path.join(self.bin, name))
            # nested "sh x.sh" must not reach busybox ash either, nor a
            # command started by a busybox applet that execs (applets first)
            os.symlink(SHELL, os.path.join(self.bin, "sh"))
            for name in SPAWNERS:
                p = shutil.which(name)
                dst = os.path.join(self.bin, name)
                if os.path.lexists(dst):
                    os.remove(dst)
                if p:
                    os.symlink(p, dst)
        else:
            for name in FALLBACK_TOOLS:
                p = shutil.which(name)
                if p:
                    os.symlink(p, os.path.join(self.bin, name))
        for name in ("git", "python3"):
            p = shutil.which(name)
            dst = os.path.join(self.bin, name)
            if p and not os.path.lexists(dst):
                os.symlink(p, dst)

    # --- paths -------------------------------------------------------------
    def path(self, p):
        """The fake-root path of the printer path p ("/usr/data/...")."""
        return os.path.join(self.root, p.lstrip("/"))

    def custom(self, name=""):
        return os.path.join(self.custom_dir, name) if name else self.custom_dir

    def write(self, p, text, mode=None):
        full = self.path(p)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
        if mode is not None:
            os.chmod(full, mode)
        return full

    def read(self, p):
        with open(self.path(p)) as f:
            return f.read()

    def exists(self, p):
        return os.path.lexists(self.path(p))

    def custom_copy(self, names):
        """Copy the named custom/ files plus k1max-lib.sh into the fake
        custom dir; returns that dir."""
        for name in set(list(names) + ["k1max-lib.sh"]):
            dst = self.custom(name)
            shutil.copy2(os.path.join(CUSTOM_SRC, name), dst)
            os.chmod(dst, 0o755)
        return self.custom_dir

    # --- stubs -------------------------------------------------------------
    def stub(self, name, body="exit 0", path=None):
        """Write an executable stub that appends its argv (one line per call)
        to calls/<name>, then runs body. path: a printer path to put it at
        instead of the stub dir."""
        dst = self.path(path) if path else os.path.join(self.stubs, name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        log = os.path.join(self.calls_dir, name)
        with open(dst, "w") as f:
            f.write("#!/bin/sh\nprintf '%%s\\n' \"$*\" >> '%s'\n%s\n"
                    % (log, body))
        os.chmod(dst, 0o755)
        return dst

    def calls(self, name):
        try:
            with open(os.path.join(self.calls_dir, name)) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    # --- git ---------------------------------------------------------------
    def git_tracking_repo(self, path, behind=0, detached=False, upstream=True):
        """A clone at the printer path `path` of a bare file:// origin.
        behind: commits on the origin the clone has not fetched yet."""
        name = os.path.basename(path.rstrip("/"))
        origins = os.path.join(self.tmp, "origins")
        os.makedirs(origins, exist_ok=True)
        bare = os.path.join(origins, name + ".git")
        seed = os.path.join(origins, name + ".seed")
        git(origins, "init", "-q", "--bare", "-b", "master", bare)
        git(origins, "init", "-q", "-b", "master", seed)
        with open(os.path.join(seed, "README"), "w") as f:
            f.write("seed\n")
        git(seed, "add", "README")
        git(seed, "commit", "-q", "-m", "initial")
        git(seed, "push", "-q", "file://" + bare, "master")
        dst = self.path(path)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        git(origins, "clone", "-q", "file://" + bare, dst)
        for i in range(behind):
            with open(os.path.join(seed, "README"), "a") as f:
                f.write("change %d\n" % i)
            git(seed, "commit", "-q", "-am", "upstream change %d" % (i + 1))
        if behind:
            git(seed, "push", "-q", "file://" + bare, "master")
        if detached:
            git(dst, "checkout", "-q", "--detach", "HEAD")
        if not upstream:
            git(dst, "branch", "--unset-upstream")
        return dst

    def git(self, path, *args, check=True):
        return git(self.path(path), *args, check=check)

    # --- environment -------------------------------------------------------
    def env(self, **extra):
        """The environment for a script run; extra=None removes a key."""
        env = {
            "PATH": self.stubs + ":" + self.bin,
            "HOME": self.home,
            "LC_ALL": "C",
            "TZ": "UTC",
            "K1MAX_ROOT": self.root,
            "K1MAX_CUSTOM": self.custom_dir,
            "K1MAX_MOONRAKER": self.moonraker_url,
            "K1MAX_POLL": "0",
            "K1MAX_NO_BETTERLEAKS": "1",
        }
        env.update(GIT_ENV)
        for k, v in extra.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = str(v)
        return env


class FakeMoonraker:
    """Moonraker on 127.0.0.1:<free port>. Each request re-reads
    fake/print_state (default "standby") and fake/klippy_state
    ("<state> | <message>", default "ready"), fake/idle_timeout (default
    "Idle"; "Printing" = G-code runs, e.g. a calibration); the word "down" in either file
    makes that endpoint answer 503. Posted G-code scripts go to .scripts."""

    def __init__(self, root):
        self.fr = root if isinstance(root, FakeRoot) else None
        self.root = root.root if isinstance(root, FakeRoot) else root
        self.scripts = []
        self.server = None
        self.thread = None
        self.url = None

    def _read(self, name, default):
        try:
            with open(os.path.join(self.root, "fake", name)) as f:
                return f.read().strip() or default
        except FileNotFoundError:
            return default

    def __enter__(self):
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/printer/objects/query"):
                    st = outer._read("print_state", "standby")
                    if st == "down":
                        return self._send(503, {"error": "down"})
                    return self._send(200, {"result": {"status": {
                        "print_stats": {"state": st},
                        "idle_timeout": {"state": outer._read(
                            "idle_timeout", "Idle")}}}})
                if self.path.startswith("/printer/info"):
                    ks = outer._read("klippy_state", "ready")
                    if ks == "down":
                        return self._send(503, {"error": "down"})
                    state, _, msg = ks.partition("|")
                    return self._send(200, {"result": {
                        "state": state.strip(),
                        "state_message": msg.strip()}})
                self._send(404, {"error": "not found"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(n)
                if self.path.startswith("/printer/gcode/script"):
                    try:
                        outer.scripts.append(json.loads(data.decode())["script"])
                    except (ValueError, KeyError):
                        return self._send(400, {"error": "bad request"})
                    return self._send(200, {"result": "ok"})
                self._send(404, {"error": "not found"})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        if self.fr is not None:
            self.fr.moonraker_url = self.url
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        return False


def run_sh(script, args=(), env=None, stdin=None, timeout=60, cwd=None):
    """Run script with SHELL (dash, see above); returns a CompletedProcess
    with text stdout and stderr."""
    return subprocess.run([SHELL, script] + list(args), env=env,
                          input=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True,
                          timeout=timeout, cwd=cwd)


def sh_snippet(fr, code, env=None, timeout=60, stdin=None, in_custom=False):
    """Source the fake custom dir's k1max-lib.sh with K1MAX_SOURCE_ONLY=1,
    call k1_init, then run code. in_custom: put the snippet into the custom
    dir, so a script sourced by it finds k1max-lib.sh next to $0."""
    fd, path = tempfile.mkstemp(prefix="snippet-", suffix=".sh",
                                dir=fr.custom_dir if in_custom else fr.tmp)
    with os.fdopen(fd, "w") as f:
        f.write('K1MAX_SOURCE_ONLY=1\n. "%s"\nk1_init\n%s\n'
                % (fr.custom("k1max-lib.sh"), code))
    return run_sh(path, [], env if env is not None else fr.env(),
                  stdin=stdin, timeout=timeout, cwd=fr.tmp)


def file_mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class UpdateFixture:
    """A fake root prepared for custom/update.sh: Pellcorp and Kalico
    checkouts with file:// origins, and stubs for config-overrides.sh, the
    installer, S55klipper_service and k1max-boot.sh.

    The installer stub exits $FAKE_RC (default 0), prints "please power
    cycle" with FAKE_FW=1, writes $FAKE_PRINT_STATE to fake/print_state, and
    runs the shell code in fake/installer_extra (cwd = the Pellcorp dir).
    The S55 stub copies fake/klippy_state_after_<n> to fake/klippy_state on
    its n-th start or restart. k1max-boot.sh `check` exits $FAKE_CHECK_RC."""

    LOG = "/usr/data/printer_data/logs/k1max_update.log"

    def __init__(self, tmpdir):
        fr = self.fr = FakeRoot(tmpdir)
        fr.custom_copy(["update.sh"])
        fr.git_tracking_repo("/usr/data/pellcorp", behind=1)
        fr.git_tracking_repo("/usr/data/klipper")
        fake = fr.path("/fake")
        fr.stub("config-overrides",
                path="/usr/data/pellcorp/tools/config-overrides.sh")
        fr.stub("installer", path="/usr/data/pellcorp/installer.sh", body="""
[ -n "$FAKE_PRINT_STATE" ] && echo "$FAKE_PRINT_STATE" > '%(fake)s/print_state'
[ -f '%(fake)s/installer_extra' ] && . '%(fake)s/installer_extra'
[ -n "$FAKE_FW" ] && echo "MCU firmware changed, please power cycle"
echo "installer done"
exit "${FAKE_RC:-0}"
""" % {"fake": fake})
        fr.stub("S55", path="/etc/init.d/S55klipper_service", body="""
case "$1" in
    start|restart)
        n=$(grep -c -E '^(start|restart)' '%(calls)s/S55')
        [ -f '%(fake)s/klippy_state_after_'$n ] &&
            cp '%(fake)s/klippy_state_after_'$n '%(fake)s/klippy_state'
        ;;
esac
exit 0
""" % {"fake": fake, "calls": fr.calls_dir})
        fr.stub("boot", path="/usr/data/pellcorp-overrides/custom/k1max-boot.sh",
                body='[ "$1" = check ] && exit "${FAKE_CHECK_RC:-0}"\nexit 0')
        # a git-ignored part of the checkouts that the update rewrites
        fr.write("/usr/data/klipper/klippy/chelper/c_helper.so", "old-so")
        fr.write("/usr/data/printer_data/config/printer.cfg", "[printer]\n")
        self.mr = FakeMoonraker(fr)

    def __enter__(self):
        self.mr.__enter__()
        return self

    def __exit__(self, *exc):
        return self.mr.__exit__(*exc)

    def run(self, args, timeout=60, **env):
        env.setdefault("K1MAX_CHECK_UPDATES", "true")
        env.setdefault("K1MAX_FREE_MB", "1000")
        return run_sh(self.fr.custom("update.sh"), args, self.fr.env(**env),
                      timeout=timeout, cwd=self.fr.tmp)

    def log(self):
        return self.fr.read(self.LOG) if self.fr.exists(self.LOG) else ""

    def said(self):
        return "\n".join(self.mr.scripts)
