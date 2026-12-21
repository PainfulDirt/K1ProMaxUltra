"""Tests of custom/prepush-scan.sh (O4), each in a temporary git repo.

Fake secrets are built at runtime from pieces, so this file itself passes
`prepush-scan.sh --tree` and betterleaks.

    python3 -I -m unittest discover -s tests -t . -p 'test_ops_prepush.py'
"""
import os
import subprocess
import tempfile
import unittest

from tests.ops_fixture import (REPO_ROOT, FakeRoot, file_mode, git, run_sh)

SCAN = os.path.join(REPO_ROOT, "custom", "prepush-scan.sh")
ZERO = "0" * 40


def fake_github_token():
    return "gh" + "p_" + "A" * 36


def fake_private_key():
    body = "MIIE" + "x" * 60
    return ("-----BEGIN " + "OPENSSH PRIVATE" + " KEY-----\n" + body +
            "\n-----END " + "OPENSSH PRIVATE" + " KEY-----\n"), body


class PrepushTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fr = FakeRoot(self._tmp.name)
        self.repo = os.path.join(self.fr.tmp, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "master")
        self.commit("README", "hello\n")
        self.base = self.head()

    def tearDown(self):
        self._tmp.cleanup()

    def head(self):
        return git(self.repo, "rev-parse", "HEAD")

    def commit(self, name, text, force=False):
        path = os.path.join(self.repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        git(self.repo, "add", "-f" if force else "--", name)
        git(self.repo, "commit", "-q", "-m", "add " + name)
        return self.head()

    def scan(self, args, stdin=None, **env):
        return run_sh(SCAN, args, self.fr.env(**env), stdin=stdin,
                      cwd=self.repo)

    def scan_new(self, **env):
        return self.scan(["--range", "%s..HEAD" % self.base], **env)


class TestRules(PrepushTest):
    def test_clean_range_passes(self):
        self.commit("notes.txt", "nothing to see\nsecret santa list\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.stdout + res.stderr, "")

    def test_private_key_blocked_not_printed(self):
        key, body = fake_private_key()
        self.commit("keys.txt", key)
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("prepush-scan: private-key keys.txt:1", res.stdout)
        self.assertNotIn(body, res.stdout + res.stderr)
        self.assertNotIn("PRIVATE KEY", res.stdout + res.stderr)

    def test_github_token_blocked(self):
        tok = fake_github_token()
        self.commit("a/conf.txt", "x\nGH=" + tok + "\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("github-token a/conf.txt:2", res.stdout)
        self.assertNotIn(tok, res.stdout + res.stderr)

    def test_assignment_blocked(self):
        self.commit("m.conf", "pass" + "word: hunter2hunter2\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("assignment m.conf:1", res.stdout)
        self.assertNotIn("hunter2", res.stdout + res.stderr)

    def test_assignment_non_literal_values_ignored(self):
        # identifiers, attribute access and calls are code, not secrets
        self.commit("pi/k1pi/config.py", "".join([
            '            telegram_token=env_str(\n',
            '            telegram_token=env_str(environ, "K1PI_TELEGRAM_TOKEN",'
            ' d.telegram_token),\n',
            '            x_token=env_str(environ, "K1PI_X_TOKEN", d.x_token),\n',
            '            api_key=env_str(environ, "K1PI_MOONRAKER_API_KEY",'
            ' d.api_key),\n',
            '    tok' + 'en = cfg.token\n',
            '    secret = self.settings.get_secret(name)\n',
            '    tok' + 'en = cfg_token_value\n',
            '    f(tok' + 'en=default_token_value, x=1)\n',
        ]))
        res = self.scan_new()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_assignment_quoted_literal_blocked(self):
        self.commit("c.py", "".join([
            "x = 1\n",
            "    api" + "_key = 'hunter2hunter2'\n",
            "    f(tok" + 'en="hunter3hunter3", x=1)\n',
            '    telegram_tok' + 'en = "hunter4hunter4"\n',
        ]))
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        for n in (2, 3, 4):
            self.assertIn("assignment c.py:%d" % n, res.stdout)
        self.assertNotIn("assignment c.py:1", res.stdout)
        self.assertNotIn("hunter", res.stdout + res.stderr)

    def test_assignment_unquoted_literal_in_config_blocked(self):
        self.commit("m.cfg", "[x]\ntok" + "en: hunter2hunter2\n")
        self.commit("s.sh", "TOK" + "EN=hunter2hunter2\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("assignment m.cfg:2", res.stdout)
        self.assertIn("assignment s.sh:1", res.stdout)

    def test_assignment_placeholder_and_expansion_ignored(self):
        self.commit("t.py", "n(settings(tok" + 'en="tk_placeholder"), x)\n'
                    "TOK" + 'EN="$K1PI_TOKEN_VALUE"\n')
        res = self.scan_new()
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_moonraker_placeholder_allowed(self):
        self.commit("notifier.conf", "url: {secrets.k1max_notify.url}\n"
                    "api" + "_key: {secrets.x.y}\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_allow_marker(self):
        self.commit("m.conf", "pass" + "word: hunter2hunter2  "
                    "# prepush-scan:allow\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_wifi_psk_blocked(self):
        self.commit("wpa.conf", "network={\n\tps" + "k=abcdefgh123\n}\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("wifi-psk wpa.conf:2", res.stdout)

    def test_removed_line_not_reported(self):
        self.commit("m.conf", "pass" + "word: hunter2hunter2\n")
        base = self.head()
        self.commit("m.conf", "nothing\n")
        res = self.scan(["--range", "%s..HEAD" % base])
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_forbidden_file_blocked(self):
        self.commit("moonraker.secrets", "[x]\n", force=True)
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("forbidden-file moonraker.secrets", res.stdout)

    def test_forbidden_empty_file_blocked(self):
        self.commit("pi/.env", "", force=True)
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("forbidden-file pi/.env", res.stdout)

    def test_dropbear_key_file_blocked(self):
        # review finding 7: dropbearkey output is binary, no PEM header
        self.commit("custom/k1max_github_ecdsa", "\x00\x00\x00\x13ecdsa\x01",
                    force=True)
        res = self.scan_new()
        self.assertEqual(res.returncode, 1)
        self.assertIn("forbidden-file custom/k1max_github_ecdsa", res.stdout)

    def test_dropbear_pub_key_file_allowed(self):
        self.commit("custom/k1max_pi_ecdsa.pub",
                    "ecdsa-sha2-nistp256 AAAAE2VjZHNh x@y\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_pub_key_file_allowed(self):
        self.commit("id_ecdsa.pub", "ecdsa-sha2-nistp256 AAAAE2VjZHNh x@y\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_bad_range_is_error(self):
        res = self.scan(["--range", "nosuchref..HEAD"])
        self.assertEqual(res.returncode, 2)

    def test_usage_error(self):
        res = self.scan(["--range"])
        self.assertEqual(res.returncode, 2)


class TestHookMode(PrepushTest):
    def test_hook_mode_new_branch(self):
        self.commit("t.txt", "T=" + fake_github_token() + "\n")
        line = "refs/heads/x %s refs/heads/x %s\n" % (self.head(), ZERO)
        res = self.scan(["origin", "file:///nowhere"], stdin=line)
        self.assertEqual(res.returncode, 1)
        self.assertIn("github-token t.txt:1", res.stdout)

    def test_hook_mode_update_range(self):
        old = self.commit("t.txt", "T=" + fake_github_token() + "\n")
        self.commit("u.txt", "fine\n")
        line = "refs/heads/m %s refs/heads/m %s\n" % (self.head(), old)
        res = self.scan(["origin", "file:///nowhere"], stdin=line)
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_hook_mode_delete_ignored(self):
        self.commit("t.txt", "T=" + fake_github_token() + "\n")
        line = "(delete) %s refs/heads/x %s\n" % (ZERO, self.head())
        res = self.scan([], stdin=line)
        self.assertEqual(res.returncode, 0, res.stdout)

    def test_betterleaks_used_when_present(self):
        self.fr.stub("betterleaks", "echo 'leak found (redacted)'; exit 1")
        self.commit("u.txt", "fine\n")
        res = self.scan_new(K1MAX_NO_BETTERLEAKS=None)
        self.assertEqual(res.returncode, 1)
        self.assertIn("betterleaks", res.stdout + res.stderr)
        self.assertEqual(len(self.fr.calls("betterleaks")), 1)
        self.assertIn("--redact", self.fr.calls("betterleaks")[0])

    def test_betterleaks_skipped_when_disabled(self):
        self.fr.stub("betterleaks", "exit 1")
        self.commit("u.txt", "fine\n")
        res = self.scan_new()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.fr.calls("betterleaks"), [])

    def test_install_hook(self):
        res = self.scan(["--install-hook", self.repo])
        self.assertEqual(res.returncode, 0, res.stderr)
        hook = os.path.join(self.repo, ".git", "hooks", "pre-push")
        self.assertEqual(file_mode(hook), 0o755)
        with open(hook) as f:
            self.assertIn("prepush-scan.sh", f.read())
        # reinstalling over our own hook is fine
        self.assertEqual(self.scan(["--install-hook", self.repo]).returncode, 0)

    def test_install_hook_keeps_foreign_hook(self):
        hook = os.path.join(self.repo, ".git", "hooks", "pre-push")
        with open(hook, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        res = self.scan(["--install-hook", self.repo])
        self.assertEqual(res.returncode, 2)
        with open(hook) as f:
            self.assertEqual(f.read(), "#!/bin/sh\nexit 0\n")

    def test_installed_hook_blocks_push(self):
        self.scan(["--install-hook", self.repo])
        bare = os.path.join(self.fr.tmp, "remote.git")
        git(self.fr.tmp, "init", "-q", "--bare", bare)
        self.commit("t.txt", "T=" + fake_github_token() + "\n")
        env = self.fr.env()
        res = subprocess.run(["git", "push", "-q", bare, "master"],
                             cwd=self.repo, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, universal_newlines=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("github-token t.txt:1", res.stdout + res.stderr)


class TestThisRepo(unittest.TestCase):
    def test_tree_mode_on_this_repo_is_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            fr = FakeRoot(tmp)
            res = run_sh(SCAN, ["--tree"], fr.env(), cwd=REPO_ROOT)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
