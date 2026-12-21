"""Progress display while collecting, and its interplay with the update prompt."""

import os
import re
import shutil
import sys
import tempfile
import unittest

from fixture import Cluster
from helpers import (QMLINT, have, http_server, keypair, run, run_pty, screen, set_version,
                     sign, with_key)

PTY = sys.platform != "win32"


class TestProgress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def pty(self, *args, answers=(), exe=QMLINT, env=None):
        cmd = [sys.executable, exe, "--color", "never"] + list(args)
        return run_pty(cmd, self.c.env(**(env or {})), list(answers))

    def test_no_animation_without_terminal(self):
        p = run(self.c, "dc1", "ws11")                      # one guest per node
        self.assertNotIn("[+]", p.stderr)
        self.assertNotIn("\x1b[", p.stderr)
        self.assertRegex(p.stderr, r"✓ Collected 2 VMs \(of 21 guests\) on 2 nodes in [\d.]+s "
                                   r"\(cluster [\d.]+s · pve1 [\d.]+s · pve2 [\d.]+s ssh"
                                   r"(, no API call)?\)")

    @unittest.skipUnless(PTY, "needs a pty")
    def test_live_block_collapses_to_summary(self):
        raw = self.pty("--no-update-check", "dc1", "ws11", env={"QMLINT_TEST_SSH_DELAY": "0.4"})
        self.assertIn("[+] Collecting data", raw)
        self.assertIn("via SSH", raw)
        self.assertIn("\x1b[?25l", raw)                    # cursor hidden while drawing ...
        self.assertIn("\x1b[?25h", raw)                    # ... and restored
        final = screen(raw)
        self.assertNotIn("[+] Collecting data", final)     # block removed
        self.assertIn("✓ Collected 2 VMs (of 21 guests) on 2 nodes", final)
        self.assertIn("101  dc1", final)

    @unittest.skipUnless(PTY, "needs a pty")
    def test_verbose_keeps_block(self):
        final = screen(self.pty("--no-update-check", "-v", "dc1", "ws11"))
        for s in ("[+] Collecting data", "✔ Cluster config", "✔ Guest status", "✔ pve1",
                  "✔ pve2", "✔ Storage media"):
            self.assertIn(s, final)
        self.assertLess(final.index("✔ Storage media"), final.index("✓ Collected"))


@unittest.skipUnless(PTY and have("ssh-keygen"), "needs a pty and ssh-keygen")
class TestPromptOrder(unittest.TestCase):
    """A quick update answer comes before the progress block, a slow one interrupts it."""

    def setUp(self):
        self.c = Cluster()
        self.tmp = tempfile.mkdtemp()
        key, pub = keypair(self.tmp)
        self.inst = os.path.join(self.tmp, "qmlint")
        with_key(QMLINT, self.inst, pub)
        set_version(self.inst, "1.0.0")
        self.rel = os.path.join(self.tmp, "rel")
        os.makedirs(self.rel)
        path = os.path.join(self.rel, "qmlint")
        with_key(QMLINT, path, pub)
        set_version(path, "9.9.0")
        sign(key, path)
        with open(os.path.join(self.rel, "VERSION"), "w") as f:
            f.write("9.9.0\n")

    def tearDown(self):
        self.c.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_with_server(self, delay):
        srv, url = http_server(self.rel, delay=delay)
        try:
            return run_pty([sys.executable, self.inst, "--color", "never", "dc1"],
                           self.c.env(QMLINT_RELEASE_BASE=url, QMLINT_TEST_PVESH_DELAY="0.5",
                                      QMLINT_TEST_SSH_DELAY="2.0"),
                           [("[y/N]", "n")])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fast_check_prompts_before_progress(self):
        raw = self.run_with_server(0)
        self.assertIn("9.9.0 available", raw)
        self.assertLess(raw.index("[y/N]"), raw.index("[+] Collecting data"))
        self.assertIn("101  dc1", screen(raw))

    def test_slow_check_interrupts_progress_cleanly(self):
        raw = self.run_with_server(1.2)
        self.assertLess(raw.index("[+] Collecting data"), raw.index("[y/N]"))
        final = screen(raw)
        self.assertIn("9.9.0 available", final)
        self.assertNotIn("[+] Collecting data", final)
        self.assertIn("✓ Collected 1 VM (of 21 guests)", final)
        self.assertIn("101  dc1", final)


if __name__ == "__main__":
    unittest.main()
