"""Tests of the SSH part of custom/k1max-boot.sh and custom/security-check.sh
(O1, O2, FG4). Everything runs in a fake root: no real ~/.ssh or /etc.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_security.py'
"""
import os
import subprocess
import tempfile
import unittest

from tests.ops_fixture import (SHELL, FakeMoonraker, FakeRoot, file_mode,
                               run_sh)

KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAaaaaaaaaaaaaaaaaaa a@pc"
KEY_B = "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYbbbbbbbbbb b@pi"
KEY_RSA = "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQCrrrrrrrrrrrrr r@pc"
KEY_SK = ("sk-ecdsa-sha2-nistp256@openssh.com AAAAInNrLWVjZHNhLXNoYTItbmlzd"
          "HAyNTZAb3BlbnNzaC5jb20ssssss s@pc")
AUTH = "/root/.ssh/authorized_keys"
SRC = "/usr/data/k1max/authorized_keys"
MARKER = "/usr/data/printer_data/config/k1max_ssh_keys_only"
DEFAULTS = "/etc/default/dropbear"
HEADER = ("# managed by k1max-boot.sh (keys-only: delete "
          "config/k1max_ssh_keys_only and reboot to undo)")
MOONRAKER = "/usr/data/printer_data/config/moonraker.conf"
DROPBEAR_PS = ("  PID USER       VSZ STAT COMMAND\n"
               "  123 root      1000 S    /usr/sbin/dropbear -R %s\n"
               "  456 root      2000 S    klippy.py\n")


class SecTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        fr = self.fr = FakeRoot(self._tmp.name)
        fr.custom_copy(["k1max-boot.sh", "security-check.sh"])
        fr.write("/etc/passwd", "root:x:0:0:root:/root:/bin/sh\n"
                 "nobody:x:65534:65534::/home:/bin/false\n")
        fr.stub("S50dropbear", path="/etc/init.d/S50dropbear",
                body='# start-stop-daemon ... dropbear $DROPBEAR_ARGS\nexit 0')
        fr.stub("ps", 'cat "%s" 2> /dev/null' % fr.path("/fake/ps"))
        fr.stub("netstat", 'cat "%s" 2> /dev/null' % fr.path("/fake/netstat"))

    def tearDown(self):
        self._tmp.cleanup()

    def ssh(self):
        return run_sh(self.fr.custom("k1max-boot.sh"), ["ssh"], self.fr.env(),
                      cwd=self.fr.tmp)

    def check(self):
        return run_sh(self.fr.custom("security-check.sh"), [], self.fr.env(),
                      cwd=self.fr.tmp)

    def log(self):
        p = "/usr/data/printer_data/logs/k1max_boot.log"
        return self.fr.read(p) if self.fr.exists(p) else ""

    def restarts(self):
        return [c for c in self.fr.calls("S50dropbear") if c == "restart"]


class TestKeys(SecTest):
    def test_keys_merged_not_replaced(self):
        self.fr.write(AUTH, "# mine\n" + KEY_A + "\n")
        self.fr.write(SRC, KEY_A + "\n" + KEY_B + "\n# comment\nnot a key\n")
        res = self.ssh()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.fr.read(AUTH).splitlines(),
                         ["# mine", KEY_A, KEY_B])
        self.assertEqual(file_mode(self.fr.path(AUTH)), 0o600)
        self.assertEqual(file_mode(self.fr.path("/root/.ssh")), 0o700)
        self.ssh()
        self.assertEqual(self.fr.read(AUTH).splitlines(),
                         ["# mine", KEY_A, KEY_B])

    def test_last_line_without_newline_kept_intact(self):
        self.fr.write(AUTH, KEY_A)
        self.fr.write(SRC, KEY_B + "\n")
        self.ssh()
        self.assertEqual(self.fr.read(AUTH).splitlines(), [KEY_A, KEY_B])

    def test_keys_created_from_source(self):
        self.fr.write(SRC, KEY_B + "\n")
        self.ssh()
        self.assertEqual(self.fr.read(AUTH), KEY_B + "\n")

    def test_root_home_from_passwd(self):
        self.fr.write("/etc/passwd", "root:x:0:0:root:/home/root:/bin/sh\n")
        self.fr.write(SRC, KEY_A + "\n")
        self.ssh()
        self.assertEqual(self.fr.read("/home/root/.ssh/authorized_keys"),
                         KEY_A + "\n")
        self.assertFalse(self.fr.exists(AUTH))


class TestKeysOnly(SecTest):
    def test_keys_only_needs_key(self):
        self.fr.write(MARKER, "")
        res = self.ssh()
        self.assertEqual(res.returncode, 0)
        self.assertFalse(self.fr.exists(DEFAULTS))
        self.assertIn("refusing keys-only: no key in", self.log())
        self.assertEqual(self.restarts(), [])

    def test_keys_only_needs_init_support(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_B + "\n")
        self.fr.write("/etc/init.d/S50dropbear", "#!/bin/sh\nexit 0\n",
                      mode=0o755)
        self.ssh()
        self.assertFalse(self.fr.exists(DEFAULTS))
        self.assertIn("refusing keys-only: S50dropbear does not read "
                      "DROPBEAR_ARGS", self.log())

    def test_keys_only_applied_once(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_B + "\n")
        self.ssh()
        self.assertEqual(self.fr.read(DEFAULTS),
                         HEADER + '\nDROPBEAR_ARGS="-s"\n')
        self.assertEqual(self.restarts(), ["restart"])
        self.ssh()
        self.assertEqual(self.restarts(), ["restart"])

    def test_marker_removed_undoes(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_B + "\n")
        self.ssh()
        os.remove(self.fr.path(MARKER))
        self.ssh()
        self.assertFalse(self.fr.exists(DEFAULTS))
        self.assertEqual(self.restarts(), ["restart", "restart"])
        self.assertEqual(self.fr.read(AUTH), KEY_B + "\n")   # keys stay

    # review finding 2: only key types the running dropbear accepts count,
    # and only from the managed list $K1DIR/authorized_keys
    def assert_refused(self, why):
        self.assertFalse(self.fr.exists(DEFAULTS))
        self.assertEqual(self.restarts(), [])
        self.assertIn("refusing keys-only: " + why, self.log())
        self.assertIn("password login stays on", self.log())

    def test_keys_only_refuses_ed25519_on_old_dropbear(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_A + "\n" + KEY_SK + "\n")
        self.fr.stub("dropbear", 'echo "Dropbear server v2019.78 '
                     'https://matt.ucc.asn.au/dropbear/dropbear.html"\n'
                     'echo "-r keyfile  Specify hostkeys (repeatable)"\n'
                     'echo "  - dss /etc/dropbear/dropbear_dss_host_key"\n'
                     'echo "  - rsa /etc/dropbear/dropbear_rsa_host_key"\n'
                     'echo "  - ecdsa /etc/dropbear/dropbear_ecdsa_host_key"'
                     ' >&2\nexit 0')
        self.ssh()
        self.assert_refused("no key in " )
        self.assertIn("ecdsa-sha2-*", self.log())

    def test_keys_only_refuses_ed25519_without_dropbear(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_A + "\n")
        self.ssh()
        self.assert_refused("no key in ")

    def test_keys_only_ed25519_when_dropbear_supports_it(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_A + "\n")
        self.fr.stub("dropbear", 'echo "  - ed25519 /etc/dropbear/'
                     'dropbear_ed25519_host_key" >&2\nexit 0')
        self.ssh()
        self.assertTrue(self.fr.exists(DEFAULTS))
        self.assertEqual(self.restarts(), ["restart"])
        self.assertEqual(self.fr.calls("dropbear"), ["-h"])

    def test_keys_only_rsa_accepted(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, "# my key\n" + KEY_RSA + "\n")
        self.ssh()
        self.assertTrue(self.fr.exists(DEFAULTS))

    def test_keys_only_ignores_keys_outside_managed_list(self):
        # a stale or foreign ecdsa key in root's file does not count
        self.fr.write(MARKER, "")
        self.fr.write(AUTH, KEY_B + "\n")
        self.fr.write(SRC, "# no keys yet\n")
        self.ssh()
        self.assert_refused("no key in ")

    # review finding 3: the restart survives the SSH session it runs from
    def run_detached(self, args):
        # own process group, so `kill -HUP 0` in a stub reaches only it
        return subprocess.run([SHELL, self.fr.custom("k1max-boot.sh")] + args,
                              env=self.fr.env(), cwd=self.fr.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=30,
                              start_new_session=True)

    def test_restart_survives_session_hangup(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_B + "\n")
        done = self.fr.path("/fake/restart_done")
        # like S50dropbear's killall ending the SSH session: the caller's
        # process group gets SIGHUP in the middle of the restart
        self.fr.stub("S50dropbear", path="/etc/init.d/S50dropbear",
                     body='# dropbear $DROPBEAR_ARGS\n'
                     'case "$1" in restart) kill -HUP 0; sleep 1; '
                     'echo ok > "%s" ;; esac\nexit 0' % done)
        self.fr.write("/fake/netstat",
                      "tcp 0 0 0.0.0.0:22 0.0.0.0:* LISTEN\n")
        self.run_detached(["ssh"])
        for _ in range(50):
            if os.path.exists(done):
                break
            subprocess.run(["sleep", "0.1"])
        self.assertTrue(os.path.exists(done), "restart was killed")
        self.assertEqual(self.fr.calls("S50dropbear"), ["restart"])

    def test_restart_retries_start_when_not_listening(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_B + "\n")
        self.ssh()
        self.assertEqual(self.fr.calls("S50dropbear"), ["restart", "start"])

    def test_restart_no_retry_when_listening(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_B + "\n")
        self.fr.write("/fake/netstat",
                      "Proto Recv-Q Send-Q Local Address Foreign Address State\n"
                      "tcp 0 0 :::22 :::* LISTEN\n")
        self.ssh()
        self.assertEqual(self.fr.calls("S50dropbear"), ["restart"])

    def test_unmanaged_defaults_untouched(self):
        self.fr.write(DEFAULTS, 'DROPBEAR_ARGS="-p 2222"\n')
        self.fr.write(AUTH, KEY_A + "\n")
        self.ssh()
        self.assertEqual(self.fr.read(DEFAULTS), 'DROPBEAR_ARGS="-p 2222"\n')
        self.fr.write(MARKER, "")
        self.ssh()
        self.assertEqual(self.fr.read(DEFAULTS), 'DROPBEAR_ARGS="-p 2222"\n')
        self.assertEqual(self.restarts(), [])
        self.assertIn("not managed by k1max-boot.sh", self.log())

    def test_ssh_not_in_links_mode(self):
        self.fr.write(MARKER, "")
        self.fr.write(SRC, KEY_A + "\n")
        run_sh(self.fr.custom("k1max-boot.sh"), ["links"], self.fr.env(),
               cwd=self.fr.tmp)
        self.assertFalse(self.fr.exists(AUTH))
        self.assertFalse(self.fr.exists(DEFAULTS))


class TestSecurityCheck(SecTest):
    def setUp(self):
        super().setUp()
        self.fr.write(AUTH, KEY_A + "\n" + KEY_B + "\n")
        self.fr.write("/fake/ps", DROPBEAR_PS % "-s")
        self.fr.write("/fake/netstat",
                      "Proto Recv-Q Send-Q Local Address  Foreign Address State\n"
                      "tcp 0 0 0.0.0.0:7125 0.0.0.0:* LISTEN\n"
                      "tcp 0 0 127.0.0.1:7100 0.0.0.0:* LISTEN\n")
        self.trusted("127.0.0.1", "10.0.1.5", "192.168.50.1")

    def trusted(self, *entries, extra=""):
        self.fr.write(MOONRAKER, "[server]\nhost: 0.0.0.0\n\n"
                      "[authorization]\nforce_logins: false\n"
                      "trusted_clients:\n" +
                      "".join("    %s\n" % e for e in entries) +
                      "cors_domains:\n    *.local\n" + extra)

    def test_check_warns_password_login(self):
        self.fr.write("/fake/ps", DROPBEAR_PS % "-p 22")
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("WARN SSH password login is enabled", res.stdout)

    def test_check_ok_keys_only(self):
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertNotIn("WARN", res.stdout)
        self.assertNotIn("not trusted", res.stdout)
        self.assertIn("INFO 2 authorized key(s)", res.stdout)
        self.assertIn("INFO listening on 0.0.0.0:7125", res.stdout)
        self.assertNotIn("7100", res.stdout)
        self.assertIn("INFO root password not checked (never read)",
                      res.stdout)
        self.assertNotIn("*.local", res.stdout)

    def test_check_lists_ipv6_wildcard_listeners(self):
        # review finding 11: :::port also accepts IPv4 (dual stack)
        self.fr.write("/fake/netstat",
                      "Proto Recv-Q Send-Q Local Address  Foreign Address State\n"
                      "tcp 0 0 0.0.0.0:7125 0.0.0.0:* LISTEN\n"
                      "tcp 0 0 :::4408 :::* LISTEN\n"
                      "tcp 0 0 ::1:7200 :::* LISTEN\n")
        res = self.check()
        self.assertIn("INFO listening on 0.0.0.0:7125", res.stdout)
        self.assertIn("INFO listening on :::4408", res.stdout)
        self.assertNotIn("7200", res.stdout)

    def test_check_warns_wide_trust(self):
        self.trusted("127.0.0.1", "10.0.0.0/8", "192.168.50.1")
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("WARN Moonraker trusts 10.0.0.0/8", res.stdout)

    def test_check_trust_levels(self):
        self.trusted("0.0.0.0/0", "*", "10.0.1.0/24", "10.0.1.7/32",
                     "192.168.50.1  # the Pi")
        res = self.check()
        self.assertIn("WARN Moonraker trusts 0.0.0.0/0", res.stdout)
        self.assertIn("WARN Moonraker trusts *", res.stdout)
        self.assertIn("INFO whole subnet trusted: 10.0.1.0/24", res.stdout)
        self.assertIn("OK Moonraker trusts 10.0.1.7/32", res.stdout)
        self.assertNotIn("not trusted", res.stdout)

    def test_check_inline_trusted_clients(self):
        self.fr.write(MOONRAKER, "[authorization]\ntrusted_clients: "
                      "192.168.0.0/16\n")
        res = self.check()
        self.assertIn("WARN Moonraker trusts 192.168.0.0/16", res.stdout)

    def test_check_notes_missing_pi(self):
        self.trusted("127.0.0.1", "10.0.1.5")
        res = self.check()
        self.assertIn("INFO Pi 192.168.50.1 not trusted: W6 services need "
                      "their API key", res.stdout)

    def test_check_never_prints_other_lines(self):
        self.trusted("127.0.0.1", extra="[foo]\napi" + "_key: SECRETVALUE1\n"
                     "trusted_clients: 10.9.9.9\n")
        res = self.check()
        self.assertNotIn("SECRETVALUE1", res.stdout + res.stderr)
        self.assertNotIn("10.9.9.9", res.stdout)

    def test_check_marker_without_keys_only(self):
        self.fr.write("/fake/ps", DROPBEAR_PS % "-p 22")
        self.fr.write(MARKER, "")
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("WARN keys-only requested", res.stdout)

    def test_check_changes_nothing(self):
        before = sorted(os.listdir(self.fr.root))
        self.check()
        self.assertEqual(sorted(os.listdir(self.fr.root)), before)
        self.assertEqual(self.fr.calls("S50dropbear"), [])


class TestUpdatesMd(SecTest):
    def test_updates_md_security_section(self):
        self.fr.custom_copy(["check-updates.sh"])
        self.fr.git_tracking_repo("/usr/data/pellcorp")
        self.fr.git_tracking_repo("/usr/data/klipper")
        self.fr.write("/fake/ps", DROPBEAR_PS % "-p 22")
        with FakeMoonraker(self.fr):
            res = run_sh(self.fr.custom("check-updates.sh"), [],
                         self.fr.env(), cwd=self.fr.tmp)
        self.assertEqual(res.returncode, 0, res.stderr)
        text = self.fr.read("/usr/data/printer_data/config/UPDATES.md")
        sec = text[text.index("## Security"):]
        self.assertIn("WARN SSH password login is enabled", sec)
        self.assertIn("INFO root password not checked", sec)


if __name__ == "__main__":
    unittest.main()
