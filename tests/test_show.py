"""qmlint show <vm> and qmlint explain [check]."""

import os
import tempfile
import unittest

from fixture import BIN, Cluster
from helpers import load_qmlint, run

Q = load_qmlint()


class TestExplain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_every_check_has_a_text(self):
        self.assertEqual(set(Q.CHECK_KEYS), set(Q.CHECK_INFO))
        for k, (title, col, what, why, fix, cat) in Q.CHECK_INFO.items():
            self.assertTrue(title and col and what and why and fix, k)
            self.assertTrue(cat is None or cat in Q.ALL_CATEGORIES, k)

    def test_list(self):
        p = run(self.c, "explain")
        self.assertEqual(p.returncode, 0)
        for k in Q.CHECK_KEYS:
            self.assertRegex(p.stdout, r"\n  %s\s" % k)

    def test_single_check_fixable_and_manual(self):
        out = run(self.c, "explain", "discard", "balloon").stdout
        self.assertIn("discard - Discard", out)
        for label in ("What", "Why", "Fix", "Auto", "Ignore"):
            self.assertIn("\n%s" % label, out)
        self.assertIn("qmlint --fix --only discard", out)
        self.assertIn("not changed by qmlint (manual)", out)

    def test_unknown_check(self):
        p = run(self.c, "explain", "nonsense")
        self.assertEqual(p.returncode, 2)
        self.assertIn("Unknown check 'nonsense'", p.stdout)

    def test_works_without_pvesh(self):
        path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if d != BIN)
        p = run(self.c, "explain", "cache", env={"PATH": path})
        self.assertEqual(p.returncode, 0, p.stderr)


class TestShow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()
        cls.out = run(cls.c, "show", "dc10").stdout

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_header_and_facts(self):
        self.assertIn("dc10.example.com  (VMID 102 · pve1 · running · Windows)", self.out)
        for s in ("Guest OS    Server 2019  · agent 9.2.0  · ostype win10",
                  "Tags        prod, win2k22, dc", "Backup      backup-daily",
                  "HA          requested started · state started on pve1 · group prefer-pve1",
                  "Replication pve2"):
            self.assertIn(s, self.out)

    def test_every_check_listed_once_at_least(self):
        for k in Q.VM_CHECK_KEYS:
            self.assertIn(Q.CHECK_INFO[k][0], self.out, k)

    def test_findings_with_fix_hints(self):
        self.assertRegex(self.out, r"✗ OS tag\s+OS tag 'win2k22' does not match")
        self.assertIn("→ qmlint --fix dc10 --only tag", self.out)
        self.assertIn("→ qmlint --fix dc10 --only discard", self.out)
        self.assertIn("→ manual, see: qmlint explain balloon", self.out)

    def test_passed_checks_show_values(self):
        self.assertRegex(self.out, r"✓ Guest OS end of life\s+Server 2019, supported until 2029")
        self.assertRegex(self.out, r"✓ Start at boot\s+started by HA")
        self.assertRegex(self.out, r"✓ IO thread\s+n/a")

    def test_several_vms_in_given_order(self):
        out = run(self.c, "show", "ws11", "dc1").stdout
        self.assertLess(out.index("ws11.example.com"), out.index("dc1.example.com"))

    def test_ignored_check(self):
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as f:
            f.write("[checks]\nignore = ssd\n")
        try:
            out = run(self.c, "--config", f.name, "show", "dc10").stdout
        finally:
            os.unlink(f.name)
        self.assertRegex(out, r"- SSD emulation\s+ignored by config")

    def test_usage_errors(self):
        p = run(self.c, "show")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Usage: qmlint show <vm|ct>", p.stderr)
        p = run(self.c, "show", "dc10", "--fix")
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
