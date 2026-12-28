"""setup.sh (installer) and release.sh (maintainer release) end to end."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from fixture import BIN
from helpers import (QMLINT, RELEASE, ROOT, SETUP, have, http_server, keypair, run_pty,
                     set_version, sign, with_key)


@unittest.skipUnless(have("bash", "ssh-keygen") and (have("curl") or have("wget")),
                     "needs bash, ssh-keygen, curl/wget")
class TestSetup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.key, self.pub = keypair(self.tmp)
        self.dist = os.path.join(self.tmp, "dist")
        os.makedirs(self.dist)
        with_key(QMLINT, os.path.join(self.dist, "qmlint"), self.pub)
        set_version(os.path.join(self.dist, "qmlint"), "7.7.7")
        sign(self.key, os.path.join(self.dist, "qmlint"))
        self.setup = os.path.join(self.tmp, "setup.sh")
        with_key(SETUP, self.setup, self.pub)
        self.srv, self.url = http_server(self.dist)
        self.dest = os.path.join(self.tmp, "sbin", "qmlint")
        self.conf = os.path.join(self.tmp, "etc", "qmlint.conf")
        self.compl = os.path.join(self.tmp, "completion", "qmlint")
        self.units = os.path.join(self.tmp, "systemd")
        os.makedirs(self.units)
        os.makedirs(os.path.dirname(self.conf))
        os.makedirs(os.path.dirname(self.compl))
        os.makedirs(os.path.dirname(self.dest))

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def setup_sh(self, *args, path=None):
        env = dict(os.environ, QMLINT_RELEASE_BASE=self.url, QMLINT_DEST=self.dest,
                   QMLINT_CONF=self.conf, QMLINT_COMPLETION=self.compl,
                   QMLINT_SYSTEMD_DIR=self.units,
                   QMLINT_NO_ONBOARDING="1",
                   PATH=path or (BIN + os.pathsep + os.environ["PATH"]))
        return subprocess.run(["bash", self.setup] + list(args), stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, universal_newlines=True, env=env,
                               stdin=subprocess.DEVNULL, timeout=60)

    def test_fresh_install(self):
        p = self.setup_sh()
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("Signature valid (qmlint 7.7.7)", p.stdout)
        self.assertTrue(os.access(self.dest, os.X_OK))
        with open(self.conf) as f:
            self.assertIn("[storage]", f.read())
        with open(self.compl) as f:
            self.assertIn("complete -F _qmlint qmlint", f.read())
        self.assertEqual(os.listdir(self.units), [])        # the timer is never installed here

    def test_rerun_keeps_config(self):
        self.setup_sh()
        with open(self.conf, "a") as f:
            f.write("\n# mine\n")
        p = self.setup_sh()
        self.assertIn("Keeping existing config", p.stdout)
        with open(self.conf) as f:
            self.assertIn("# mine", f.read())

    def test_tampered_release_not_installed(self):
        with open(os.path.join(self.dist, "qmlint"), "a") as f:
            f.write("\n# evil\n")
        p = self.setup_sh()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Signature verification FAILED", p.stdout)
        self.assertFalse(os.path.exists(self.dest))

    def test_refuses_non_pve_host(self):
        path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if d != BIN)
        p = self.setup_sh(path=path)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not a Proxmox VE host", p.stdout)
        p = self.setup_sh("--force", path=path)
        self.assertEqual(p.returncode, 0, p.stdout)


@unittest.skipUnless(have("bash", "git", "perl", "ssh-keygen", "ssh-agent", "ssh-add"),
                     "needs bash, git, perl, ssh-keygen, ssh-agent")
class TestReleasePrompt(unittest.TestCase):
    """The question of release.sh in a real terminal, with the bash of this machine."""
    def ask(self, key):
        with open(os.path.join(ROOT, "release.sh")) as f:
            text = f.read()
        part = text[text.index("# One key is enough"):text.index("# A file changed while")]
        script = 'set -euo pipefail\ndie() { echo "died: $*"; exit 1; }\n%s\necho "go on"' % part
        return run_pty(["bash", "-c", script], dict(os.environ), [("[y/N]", key)], timeout=10)

    def test_one_key(self):
        for key in ("y", "Y"):
            self.assertIn("go on", self.ask(key))
        for key in ("n", "x", "\n"):
            out = self.ask(key)
            self.assertIn("died: Aborted.", out)
            self.assertNotIn("go on", out)


class TestRelease(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.key, self.pub = keypair(self.tmp)
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        tools = os.path.join(self.tmp, "bin")
        os.makedirs(tools)
        self.ghlog = os.path.join(self.tmp, "gh.log")
        with open(os.path.join(tools, "gh"), "w") as f:
            f.write('#!/bin/sh\necho "$@" >> "%s"\nexit 0\n' % self.ghlog)
        os.chmod(os.path.join(tools, "gh"), 0o755)
        agent = subprocess.run(["ssh-agent", "-s"], stdout=subprocess.PIPE,
                               universal_newlines=True, check=True).stdout
        self.sock = re.search(r"SSH_AUTH_SOCK=([^;]+);", agent).group(1)
        self.agent_pid = int(re.search(r"SSH_AGENT_PID=(\d+);", agent).group(1))
        self.env = dict(os.environ, HOME=home, GIT_CONFIG_NOSYSTEM="1",
                        SSH_AUTH_SOCK=self.sock, QMLINT_RELEASE_SKIP_TESTS="1",
                        PATH=tools + os.pathsep + os.environ["PATH"])
        subprocess.run(["ssh-add", "-q", self.key], env=self.env, check=True)

        origin = os.path.join(self.tmp, "origin.git")
        self.work = os.path.join(self.tmp, "work")
        self.git("init", "-q", "--bare", origin, cwd=self.tmp)
        self.git("init", "-q", "-b", "main", self.work, cwd=self.tmp)
        for k, v in (("user.name", "t"), ("user.email", "t@example.com"),
                     ("user.signingkey", self.pub), ("gpg.format", "ssh"),
                     ("gpg.ssh.program", "ssh-keygen"), ("commit.gpgsign", "false"),
                     ("tag.gpgsign", "false")):
            self.git("config", k, v)
        for name in ("qmlint", "setup.sh", "release.sh"):
            with_key(os.path.join(ROOT, name), os.path.join(self.work, name), self.pub)
        with open(os.path.join(self.work, "VERSION"), "w") as f:
            f.write("1.0.0\n")
        shutil.copy(os.path.join(ROOT, ".gitignore"), os.path.join(self.work, ".gitignore"))
        set_version(os.path.join(self.work, "qmlint"), "1.0.0")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")
        self.git("remote", "add", "origin", origin)
        self.git("push", "-q", "-u", "origin", "main")

    def tearDown(self):
        try:
            os.kill(self.agent_pid, 15)
        except OSError:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args, cwd=None):
        return subprocess.run(["git"] + list(args), cwd=cwd or self.work, env=getattr(
            self, "env", None), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, check=True).stdout

    def release(self, arg):
        return subprocess.run(["bash", "./release.sh", arg], cwd=self.work, input="y\n",
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, env=self.env, timeout=120)

    def test_first_release_and_patch(self):
        p = self.release("1.0.0")
        self.assertEqual(p.returncode, 0, p.stdout)
        p = self.release("patch")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("Release v1.0.1 published", p.stdout)
        tags = self.git("ls-remote", "--tags", "origin")
        self.assertIn("refs/tags/v1.0.0", tags)
        self.assertIn("refs/tags/v1.0.1", tags)
        self.assertEqual(self.git("show", "origin/main:VERSION").strip(), "1.0.1")
        self.assertIn('__version__ = "1.0.1"', self.git("show", "origin/main:qmlint"))
        with open(self.ghlog) as f:
            log = f.read()
        self.assertIn("release create v1.0.1 dist/qmlint dist/qmlint.sig dist/VERSION "
                      "dist/setup.sh", log)
        allowed = os.path.join(self.tmp, "allowed")
        with open(allowed, "w") as f:
            f.write('qmlint-release namespaces="qmlint" %s\n' % self.pub)
        with open(os.path.join(self.work, "dist", "qmlint"), "rb") as f:
            v = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", allowed, "-I",
                                "qmlint-release", "-n", "qmlint", "-s",
                                os.path.join(self.work, "dist", "qmlint.sig")], stdin=f,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(v.returncode, 0)

    def test_failed_signing_reverts_bump(self):
        subprocess.run(["ssh-add", "-q", "-D"], env=self.env, check=True)
        p = self.release("minor")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Version bump reverted", p.stdout)
        self.assertEqual(self.git("status", "--porcelain").strip(), "")
        self.assertNotIn("v1.1.0", self.git("tag"))

    def test_dirty_tree_refused(self):
        with open(os.path.join(self.work, "qmlint"), "a") as f:
            f.write("# wip\n")
        p = self.release("patch")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Working tree not clean", p.stdout)

    def test_key_not_embedded_refused(self):
        other, otherpub = keypair(self.tmp, "other")
        self.git("config", "user.signingkey", otherpub)
        p = self.release("patch")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not in RELEASE_KEYS", p.stdout)


if __name__ == "__main__":
    unittest.main()
