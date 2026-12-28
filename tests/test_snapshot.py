"""Snapshot check (Snap column, -v, exceptions) and the explicit --only snapshot category."""

import os
import re
import sys
import unittest

from fixture import Cluster
from helpers import LAUNCH, QMLINT, details, row, run, run_pty


def deletes(cluster):
    return [c["path"] for c in cluster.calls() if c["method"] == "delete"]


class TestSnapshotReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()
        cls.out = run(cls.c, "-v").stdout

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_column(self):
        self.assertIn("Snap", self.out)
        self.assertRegex(row(self.out, 104), r"3 100d")
        self.assertRegex(row(self.out, 300), r"\b1 10d\b")
        self.assertRegex(row(self.out, 311), r"1 120d")

    def test_findings(self):
        d = details(self.out, 104)
        self.assertIn("✗ snapshot 'pre-upgrade' is 100 days old", d)
        self.assertIn(", with RAM)", d)
        self.assertIn("~ snapshot 'weekly' is 40 days old", d)
        self.assertNotIn("'fresh' is", d)
        self.assertIn("snapshots: pre-upgrade (100d, RAM), weekly (40d), fresh (2d)", d)
        self.assertIn("✓ OK", row(self.out, 300))                 # 10 days: fine

    def test_column_hidden_without_snapshots(self):
        out = run(self.c, "dc1").stdout
        self.assertNotIn("Snap", out)

    def test_config_limits_and_count(self):
        conf = os.path.join(self.c.dir, "snap.conf")
        with open(conf, "w") as f:
            f.write("[snapshots]\nwarn_days = 1\nmax_days = 200\nmax_count = 2\n")
        d = details(run(self.c, "securemail", "-v", "--config", conf).stdout, 104)
        self.assertIn("~ snapshot 'pre-upgrade' is 100 days old", d)
        self.assertIn("~ snapshot 'fresh' is 2 days old", d)
        self.assertIn("~ 3 snapshots (more than 2)", d)

    def test_explain(self):
        out = run(self.c, "explain", "snap").stdout
        self.assertIn("not a backup", out)
        self.assertIn("--only snapshot", out)


class SnapFixCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()

    def tearDown(self):
        self.c.close()

    def pty(self, args, answers):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never"] + args,
                       self.c.env(), answers)


class TestSnapshotFix(SnapFixCase):
    def test_plain_fix_never_deletes(self):
        p = run(self.c, "--fix", input="yes\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(deletes(self.c), [])
        self.assertNotIn("[snapshot]", p.stdout)

    def test_needs_terminal(self):
        p = run(self.c, "--fix", "--only", "snapshot", input="y\ny\nyes\n")
        self.assertIn("needs a terminal - nothing done", p.stdout)
        self.assertEqual(deletes(self.c), [])

    def test_select_and_confirm(self):
        out = self.pty(["--fix", "securemail", "wiki", "--only", "snapshot"],
                       [("Select?", "y"), ("Select?", "n"), ("Select?", "n"),
                        ("action(s): ", "yes\n")])
        self.assertIn("Deleting a snapshot is irreversible", out)
        self.assertIn("delete snapshot 'pre-upgrade'", out)
        self.assertIn("with RAM: before 7.8", out)
        self.assertIn("✓ 104 securemail.example.com: snapshot 'pre-upgrade' deleted", out)
        self.assertEqual(deletes(self.c), ["/nodes/pve1/qemu/104/snapshot/pre-upgrade"])
        with open(os.path.join(self.c.pve, "nodes", "pve1", "qemu-server", "104.conf")) as f:
            self.assertNotIn("[pre-upgrade]", f.read())
        log = run(self.c, "log").stdout
        self.assertIn("(snapshot deleted) pre-upgrade", log)

    def test_no_yes_no_delete(self):
        out = self.pty(["--fix", "securemail", "--only", "snapshot"],
                       [("Select?", "y"), ("Select?", "y"), ("action(s): ", "no\n")])
        self.assertIn("Aborted, nothing changed.", out)
        self.assertEqual(deletes(self.c), [])

    def test_accept_keeps_snapshot(self):
        out = self.pty(["--fix", "securemail", "--only", "snapshot"],
                       [("Select?", "a"), ("Select?", "n"), ("Reason", "keep\n"), ("Valid until", "\n")])
        self.assertIn("° accepted:", out)
        p = run(self.c, "securemail", "-v")
        self.assertNotIn("✗ snapshot 'pre-upgrade'", details(p.stdout, 104))
        out = self.pty(["--fix", "securemail", "--only", "snapshot"], [("Select?", "q")])
        self.assertNotIn("'pre-upgrade'", out.split("Only: snapshot")[1])

    def test_accept_command_by_name(self):
        p = run(self.c, "accept", "securemail", "snap", "weekly", input="\n")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        d = details(run(self.c, "securemail", "-v").stdout, 104)
        self.assertNotIn("~ snapshot 'weekly'", d)
        self.assertIn("✗ snapshot 'pre-upgrade'", d)

    def test_mixed_with_normal_category(self):
        out = self.pty(["--fix", "securemail", "--only", "cdrom,snapshot"],
                       [("anything else aborts: ", "yes\n"), ("Select?", "q")])
        self.assertIn("→ empty (eject)", out)
        self.assertIn("Nothing selected, nothing changed.", out)
        self.assertEqual(deletes(self.c), [])

    def test_task_failure_reported(self):
        self.c.patch_state(lambda st: st.__setitem__(
            "task_fail", {"UPID:pve1:fake:delsnapshot:104": "snapshot is busy"}))
        out = self.pty(["--fix", "securemail", "--only", "snapshot"],
                       [("Select?", "y"), ("Select?", "n"), ("action(s): ", "yes\n")])
        self.assertIn("not deleted: task failed: snapshot is busy", out)
        self.assertNotIn("(snapshot deleted)", run(self.c, "log").stdout)

    def test_menu_lists_explicit(self):
        p = run(self.c, "--fix", "securemail", "--only", input="\n")
        self.assertIn("explicit - asked item by item", p.stdout)
        self.assertRegex(p.stdout, r"snapshot\s+delete old snapshots\s+1 guest\(s\),\s+2 change")

    def test_unknown_category(self):
        p = run(self.c, "--fix", "--only", "snapshots")
        self.assertIn("explicit, --only: snapshot", p.stderr)


if __name__ == "__main__":
    unittest.main()
