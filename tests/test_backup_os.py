"""Backup rule (prod required, others optional) and the --os filter."""

import os
import unittest

from fixture import Cluster
from helpers import details, row, run


class TestBackupRule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()
        jobs = os.path.join(cls.c.pve, "jobs.cfg")
        with open(jobs) as f:
            text = f.read()
        with open(jobs, "w") as f:                   # 106 (prod) out of the job as well
            f.write(text.replace("exclude 108,305", "exclude 106,108,305"))
        cls.out = run(cls.c, "-v").stdout

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_prod_required(self):
        d = details(self.out, 106)
        self.assertIn("✗ prod, but not included in any enabled backup job", d)

    def test_others_optional(self):
        self.assertIn("~ not included in any enabled backup job", details(self.out, 108))
        self.assertIn("~ not included in any enabled backup job", details(self.out, 305))

    def test_accept_makes_it_green(self):
        c = Cluster()
        try:
            run(c, "accept", "testbox", "backup", input="\n")
            out = run(c, "testbox", "-v").stdout
            self.assertIn("° not included in any enabled backup job", details(out, 108))
            self.assertNotIn("~ not included", details(out, 108))
        finally:
            c.close()


class TestOsFilter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_windows(self):
        out = run(self.c, "--os", "windows").stdout
        for vmid in (101, 102, 107, 109):
            self.assertIsNotNone(row(out, vmid), vmid)
        for vmid in (103, 104, 300):
            self.assertIsNone(row(out, vmid), vmid)

    def test_linux_includes_cts(self):
        out = run(self.c, "--os", "linux").stdout
        self.assertIsNotNone(row(out, 103))
        self.assertIsNotNone(row(out, 300))
        self.assertIsNone(row(out, 101))

    def test_list_and_fix(self):
        p = run(self.c, "--os", "bsd,windows", "--vm", "--fix", "--only", "cdrom", input="\n")
        self.assertIn("ide2: local:iso/openbsd79.iso → empty (eject)", p.stdout)        # 104 (bsd)
        self.assertIn("ide2: local:iso/virtio-win", p.stdout)           # 101 (windows)
        self.assertIsNone(row(p.stdout, 103))

    def test_unknown(self):
        p = run(self.c, "--os", "macos")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("unknown OS family macos", p.stderr)


if __name__ == "__main__":
    unittest.main()
