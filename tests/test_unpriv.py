"""--fix --only unpriv: privileged CT -> unprivileged via backup + restore, rollback, undo."""

import os
import sys
import unittest

from fixture import Cluster
from helpers import LAUNCH, QMLINT, run, run_pty


class UnprivCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.conf = os.path.join(self.c.pve, "qmlint", "qmlint.conf")

    def tearDown(self):
        self.c.close()

    def pty(self, args, answers, **env):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never"] + args,
                       self.c.env(**env), answers, timeout=90)

    def set_storage(self, sid="nas"):
        os.makedirs(os.path.dirname(self.conf), exist_ok=True)
        with open(self.conf, "w") as f:
            f.write("[unpriv]\nstorage = %s\n" % sid)

    def creates(self):
        return [(c["path"], c["params"]) for c in self.c.calls() if c["method"] == "create"
                and c["path"].endswith(("/vzdump", "/lxc"))]

    def convert(self, **env):
        self.set_storage()
        return self.pty(["--fix", "cirunner", "--only", "unpriv"],
                        [("Select?", "y"), ("action(s): ", "yes\n"), ("[d] delete now", "k")], **env)


class TestUnpriv(UnprivCase):
    def test_plan_and_refusals(self):
        out = self.pty(["--fix", "--only", "unpriv"], [("Select?", "q")])
        self.assertIn("privileged → unprivileged (backup + restore, 36 GiB of volumes, DOWNTIME)",
                      out)
        self.assertIn("303 vpn: not converted - raw lxc.* lines", out)

    def test_storage_prompt_saved(self):
        out = self.pty(["--fix", "cirunner", "--only", "unpriv"],
                       [("Select?", "y"), ("Storage name", "nas\n"), ("action(s): ", "no\n")])
        self.assertIn("Backup storage for the conversions", out)
        self.assertRegex(out, r"\n   local\s+dir")
        self.assertRegex(out, r"\n   nas\s+nfs")
        self.assertNotRegex(out, r"\n   ceph\s")
        with open(self.conf) as f:
            self.assertIn("storage = nas", f.read())
        self.assertEqual(self.creates(), [])

    def test_convert(self):
        out = self.convert()
        self.assertIn("backup: nas:backup/vzdump-lxc-307-", out)
        self.assertIn("✓ unprivileged, running, systemd running", out)
        (dump, dp), (rest, rp) = self.creates()
        self.assertEqual(dump, "/nodes/pve2/vzdump")
        self.assertEqual((dp["mode"], dp["storage"]), ("stop", "nas"))
        self.assertNotIn("protected", dp)            # set afterwards (PBS 'Verify New' race)
        self.assertIn(" (protected)", out)
        self.assertEqual(rest, "/nodes/pve2/lxc")
        self.assertEqual((rp["unprivileged"], rp["force"], rp["rootfs"], rp["mp0"]),
                         ("1", "1", "ceph:16", "ceph:20,mp=/builds,backup=1"))
        conf = self.c.conf(307)
        self.assertIn("unprivileged: 1", conf)
        self.assertIn("features: nesting=1", conf)
        log = run(self.c, "log").stdout
        self.assertIn("unprivileged (unset) → 1", log)
        self.assertIn("(unpriv backup) nas:backup/vzdump-lxc-307-", log)

    def test_backup_failure_changes_nothing(self):
        self.c.patch_state(lambda st: st.__setitem__(
            "task_fail", {"UPID:pve2:fake:vzdump:307": "no space left"}))
        out = self.convert()
        self.assertIn("backup failed: task failed: no space left - nothing changed", out)
        self.assertNotIn("unprivileged", self.c.conf(307))
        self.assertEqual([p for p, _ in self.creates()], ["/nodes/pve2/vzdump"])

    def test_restore_failure_rolls_back(self):
        self.c.patch_state(lambda st: st.__setitem__(
            "task_fail", {"UPID:pve2:fake:vzrestore:307:u": "unpack error"}))
        out = self.convert()
        self.assertIn("restore failed: task failed: unpack error - restoring the original "
                      "backup", out)
        self.assertIn("original (privileged) CT restored", out)
        self.assertNotIn("unprivileged: 1", self.c.conf(307))
        self.assertEqual([p["unprivileged"] for _, p in self.creates()[1:]], ["1", "0"])

    def test_protect_retried(self):
        self.c.patch_state(lambda st: st.__setitem__("protect_fail", 2))
        out = self.convert(QMLINT_PROTECT_WAIT="0.1")
        self.assertIn(" (protected)", out)
        self.assertIn("✓ unprivileged", out)

    def test_protect_fails_conversion_continues(self):
        self.c.patch_state(lambda st: st.__setitem__("protect_fail", 99))
        out = self.convert(QMLINT_PROTECT_WAIT="0.01")
        self.assertIn("NOT protected (protect it by hand", out)
        self.assertIn("✓ unprivileged", out)
        self.assertIn("unprivileged: 1", self.c.conf(307))

    def test_degraded_is_ok(self):
        out = self.convert(QMLINT_TEST_SYSTEMD="degraded")
        self.assertIn("✓ unprivileged, running, systemd degraded", out)

    def test_undo_restores_archive(self):
        self.convert()
        p = run(self.c, "undo", "last", input="yes\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("changes made inside the CT since then are LOST", p.stdout)
        self.assertIn("restored (privileged)", p.stdout)
        self.assertNotIn("unprivileged: 1", self.c.conf(307))
        self.assertEqual(self.creates()[-1][1]["unprivileged"], "0")
        p = run(self.c, "redo", "last", input="yes\n")
        self.assertIn("convert it again with 'qmlint --fix --only unpriv'", p.stdout)


if __name__ == "__main__":
    unittest.main()
