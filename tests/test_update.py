"""Signed self-update: check, prompt, verification, restart."""

import os
import shutil
import socket
import sys
import tempfile
import time
import unittest

from fixture import Cluster
from helpers import (QMLINT, have, http_server, keypair, run, run_pty, set_version, sign,
                     with_key)

HAVE_TOOLS = have("ssh-keygen")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@unittest.skipUnless(HAVE_TOOLS, "needs ssh-keygen")
class UpdateCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()
        cls.keydir = tempfile.mkdtemp()
        cls.key, cls.pub = keypair(cls.keydir)
        cls.otherkey, _ = keypair(cls.keydir, "other")

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        shutil.rmtree(cls.keydir, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.inst = os.path.join(self.tmp, "qmlint")
        with_key(QMLINT, self.inst, self.pub)
        set_version(self.inst, "1.0.0")
        self.rel = os.path.join(self.tmp, "rel")
        os.makedirs(self.rel)
        self.srv, self.url = http_server(self.rel)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def release(self, version, advertised=None, key=None, namespace="qmlint", tamper=False):
        path = os.path.join(self.rel, "qmlint")
        with_key(QMLINT, path, self.pub)
        set_version(path, version)
        sign(key or self.key, path, namespace)
        if tamper:
            with open(path, "a") as f:
                f.write("\n# tampered\n")
        with open(os.path.join(self.rel, "VERSION"), "w") as f:
            f.write((advertised or version) + "\n")

    def installed(self):
        with open(self.inst) as f:
            return next(l for l in f if l.startswith("__version__")).split('"')[1]

    def q(self, *args, **kw):
        env = dict(kw.pop("env", {}), QMLINT_RELEASE_BASE=kw.pop("url", self.url))
        return run(self.c, *args, exe=self.inst, update_check=True, env=env, **kw)


class TestUpdateCommand(UpdateCase):
    def test_valid_update(self):
        self.release("9.9.0")
        p = self.q("--update", "--yes")
        self.assertIn("Updated to qmlint 9.9.0 (signature verified)", p.stdout)
        self.assertEqual(self.installed(), "9.9.0")

    def test_up_to_date(self):
        self.release("1.0.0")
        self.assertIn("up to date", self.q("--update").stdout)

    def test_tampered_file_rejected(self):
        self.release("9.9.0", tamper=True)
        p = self.q("--update", "--yes")
        self.assertIn("signature verification FAILED", p.stdout)
        self.assertEqual(self.installed(), "1.0.0")

    def test_git_namespace_signature_rejected(self):
        self.release("9.9.0", namespace="git")
        self.assertIn("namespace", self.q("--update", "--yes").stdout)
        self.assertEqual(self.installed(), "1.0.0")

    def test_foreign_key_rejected(self):
        self.release("9.9.0", key=self.otherkey)
        self.assertIn("signature verification FAILED", self.q("--update", "--yes").stdout)
        self.assertEqual(self.installed(), "1.0.0")

    def test_downgrade_rejected(self):
        self.release("0.9.0", advertised="9.9.0")
        self.assertIn("not published yet or older", self.q("--update", "--yes").stdout)
        self.assertEqual(self.installed(), "1.0.0")

    def test_no_terminal_no_install_without_yes(self):
        self.release("9.9.0")
        p = self.q("--update")
        self.assertIn("is available", p.stderr)
        self.assertEqual(self.installed(), "1.0.0")

    def test_offline(self):
        p = self.q("--update", url="http://127.0.0.1:%d/" % free_port())
        self.assertIn("update check failed", p.stdout)


class TestUpdateDuringRun(UpdateCase):
    def test_notice_without_terminal(self):
        self.release("9.9.0")
        p = self.q("dc1")
        self.assertIsNotNone(p.stdout)
        self.assertIn("qmlint 9.9.0 is available (installed: 1.0.0)", p.stderr)
        self.assertEqual(self.installed(), "1.0.0")

    def test_disabled_in_config(self):
        self.release("9.9.0")
        conf = os.path.join(self.tmp, "q.conf")
        with open(conf, "w") as f:
            f.write("[update]\nenabled = no\n")
        p = self.q("--config", conf, "dc1")
        self.assertNotIn("available", p.stderr)

    def test_slow_server_does_not_delay(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.srv, self.url = http_server(self.rel, delay=8)
        self.release("9.9.0")
        start = time.time()
        p = self.q("dc1")
        self.assertLess(time.time() - start, 7)
        self.assertIn("101 ", p.stdout)

    def pty(self, keys):
        cmd = [sys.executable, self.inst, "--color", "never", "dc1"]
        env = self.c.env(QMLINT_RELEASE_BASE=self.url)
        return run_pty(cmd, env, [("[y/N]", keys)])

    def test_prompt_yes_installs_and_restarts(self):
        self.release("9.9.0")
        out = self.pty("y")
        self.assertIn("1.0.0 → 9.9.0 available", out)
        self.assertIn("Updated to qmlint 9.9.0", out)
        self.assertIn("Now running qmlint 9.9.0", out)
        self.assertEqual(out.count("✓ Collected"), 1)        # first collection discarded
        self.assertIn("101  dc1", out)
        self.assertEqual(self.installed(), "9.9.0")

    def test_prompt_no_continues(self):
        self.release("9.9.0")
        out = self.pty("n")
        self.assertIn("101  dc1", out)
        self.assertEqual(self.installed(), "1.0.0")


if __name__ == "__main__":
    unittest.main()
