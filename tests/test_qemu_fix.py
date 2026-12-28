"""--fix --only qemu: live migration to another node, restart where that is not possible."""

import sys
import unittest

from fixture import Cluster
from helpers import LAUNCH, QMLINT, run, run_pty


class QemuCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()

    def tearDown(self):
        self.c.close()

    def pty(self, args, answers):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never"] + args,
                       self.c.env(), answers, timeout=90)

    def actions(self):
        return [(c["method"], c["path"].split("/", 4)[-1], c["params"]) for c in self.c.calls()
                if c["path"].endswith(("/migrate", "/reboot", "/shutdown", "/start"))]


class TestQemu(QemuCase):
    def test_plan(self):
        out = self.pty(["--fix", "--only", "qemu"], [("Select?", "n"), ("Select?", "q")])
        self.assertIn("pauses only for the final switch", out.replace("\n!  ", " "))
        self.assertIn("live migration pve1 → pve2 (pause usually < 0.1 s)", out)   # 106 on Ceph
        self.assertIn("RESTART - local disks on local-zfs", out)                     # 201
        self.assertEqual(self.actions(), [])

    def test_migrate(self):
        self.c.patch_state(lambda st: st.setdefault("task_log", {}).update({
            "UPID:pve1:fake:qmigrate:106": ["migration active", "average migration speed: "
                                            "1.1 GiB/s - downtime 37 ms", "TASK OK"]}))
        out = self.pty(["--fix", "app01", "--only", "qemu"],
                       [("Select?", "y"), ("action(s): ", "yes\n")])
        self.assertIn("✓ running on pve2, downtime 37 ms", out)
        self.assertEqual(self.actions(), [("create", "106/migrate",
                                           {"target": "pve2", "online": "1"})])
        self.assertIn("(migrated) pve1 → pve2, downtime 37 ms", run(self.c, "log").stdout)

    def test_restart_local_disks(self):
        out = self.pty(["--fix", "legacy", "--only", "qemu"],
                       [("Select?", "y"), ("action(s): ", "yes\n")])
        self.assertIn("DOWNTIME", out)
        self.assertIn("✓ running again with the current QEMU", out)
        self.assertEqual([a[1] for a in self.actions()], ["201/status/reboot"])
        self.assertEqual(self.actions()[0][2], {"timeout": "300"})

    def test_single_node_restarts(self):
        c2 = Cluster(single=True)
        try:
            out = run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never",
                           "--fix", "app01", "--only", "qemu"], c2.env(), [("Select?", "q")])
            self.assertIn("RESTART - single node", out)
        finally:
            c2.close()

    def test_failed_migration(self):
        self.c.patch_state(lambda st: st.__setitem__(
            "task_fail", {"UPID:pve1:fake:qmigrate:106": "migration aborted"}))
        out = self.pty(["--fix", "app01", "--only", "qemu"],
                       [("Select?", "y"), ("action(s): ", "yes\n")])
        self.assertIn("migration failed: task failed: migration aborted - the VM stays on pve1",
                      out)
        self.assertNotIn("(migrated)", run(self.c, "log").stdout)

    def test_explain(self):
        out = run(self.c, "explain", "qemu").stdout
        self.assertIn("qmlint --fix --only qemu", out)


if __name__ == "__main__":
    unittest.main()
