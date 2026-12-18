"""HA state: column, checks, interplay with start at boot and --now."""

import os
import tempfile
import unittest

from fixture import Cluster
from helpers import details, row, run


def header(out):
    return next((l for l in out.splitlines() if l.startswith("ID ")), "")


class TestHAReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()
        p = run(cls.c, "-v", "--wide")
        cls.out, cls.err = p.stdout, p.stderr

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_column_and_values(self):
        self.assertIn(" HA ", header(self.out))
        self.assertRegex(row(self.out, 102), r"  ✓  ")          # HA started
        self.assertIn(" ign ", row(self.out, 103))
        self.assertIn(" err!", row(self.out, 201))              # error + local disks
        self.assertIn("✓ OK", row(self.out, 107))               # HA on Ceph: compliant

    def test_onboot_neutral_for_ha(self):
        self.assertRegex(row(self.out, 102), r" ha  ")
        self.assertNotIn("start at boot", details(self.out, 102))

    def test_details_line(self):
        self.assertIn("HA: requested started · state started on pve1 · group prefer-pve1 · "
                      "max_restart 1 · replication -> pve2", details(self.out, 102))

    def test_replicated_local_zfs_is_fine(self):
        self.assertNotIn("without replication", details(self.out, 102))

    def test_error_and_local_storage(self):
        d = details(self.out, 201)
        self.assertIn("HA state 'error'", d)
        self.assertIn("HA-managed, but disks on local storage (local-zfs) without replication", d)

    def test_ignored(self):
        self.assertIn("HA does not manage this VM right now (requested state 'ignored')",
                      details(self.out, 103))

    def test_prod_recommendation_only_with_shared_storage(self):
        self.assertIn("prod VM not HA-managed, all disks on shared/replicated storage",
                      details(self.out, 106))
        self.assertNotIn("consider adding it to HA", details(self.out, 101))   # local disks


class TestHAOther(unittest.TestCase):
    def test_no_column_without_ha(self):
        with Cluster(single=True) as c:
            p = run(c)
            self.assertNotIn(" HA ", header(p.stdout))

    def test_ignore_ha(self):
        with Cluster() as c, tempfile.NamedTemporaryFile("w", suffix=".conf",
                                                         delete=False) as f:
            f.write("[checks]\nignore = ha\n")
            f.close()
            p = run(c, "-v", "--config", f.name)
            os.unlink(f.name)
            self.assertNotIn("HA state 'error'", p.stdout)
            self.assertNotIn("consider adding it to HA", p.stdout)

    def test_fix_leaves_onboot_of_ha_vms_alone(self):
        with Cluster() as c:
            path = os.path.join(c.pve, "nodes", "pve1", "qemu-server", "102.conf")
            with open(path) as fh:
                text = fh.read().replace("onboot: 1", "onboot: 0")
            with open(path, "w") as fh:
                fh.write(text)
            p = run(c, "--fix", "dc10", "--only", "onboot", input="yes\n")
            self.assertIn("Nothing to change", p.stdout)

    def test_now_warns_about_ha(self):
        with Cluster() as c:
            p = run(c, "--fix", "dc10", "--only", "discard", "--now", input="yes\nno\n")
            self.assertIn("HA-managed: stop/start go through the HA manager", p.stdout)


if __name__ == "__main__":
    unittest.main()
