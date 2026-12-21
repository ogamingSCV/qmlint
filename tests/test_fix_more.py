"""--fix categories cpu, efidisk, tpm, balloon, unlock."""

import os
import unittest

from fixture import CPU_FLAGS, Cluster
from helpers import load_qmlint, run
from test_fix import sets

Q = load_qmlint()
V4 = set(CPU_FLAGS["pve1"].split())
V3 = set(CPU_FLAGS["pve2"].split())


def target(cpu, nodes, win=False, nested=False, tags=(), prefer="host", conf=None):
    Q.NODE_CPUS.clear()
    Q.NODE_CPUS.update(nodes)
    Q.CLUSTER_NODES = len(nodes)
    Q.CPU_CFG["prefer"] = prefer
    vm = Q.VM({"vmid": 1, "node": "n1", "status": "stopped"})
    c = {"scsi0": "ceph:vm-1-disk-0,size=8G", "ostype": "win11" if win else "l26",
         "tags": ";".join(list(tags) + (["nested"] if nested else []))}
    if cpu:
        c["cpu"] = cpu
    c.update(conf or {})
    vm.nxt = c
    return Q.cpu_target(vm, c, {"ceph": {"type": "rbd", "shared": 1}})


class TestCpuTarget(unittest.TestCase):
    def test_identical_cpus_host(self):
        self.assertEqual(target(None, {"n1": V3, "n2": V3})[0], "host")
        self.assertEqual(target(None, {"n1": V4})[0], "host")

    def test_prefer_level(self):
        self.assertEqual(target(None, {"n1": V3, "n2": V3}, prefer="level")[0], "x86-64-v3")

    def test_different_cpus_common_level(self):
        self.assertEqual(target("kvm64", {"n1": V4, "n2": V3})[0], "x86-64-v3")
        self.assertEqual(target("host", {"n1": V4, "n2": V3})[0], "x86-64-v3")

    def test_windows_not_host(self):
        self.assertEqual(target(None, {"n1": V4}, win=True)[0], "x86-64-v4")
        self.assertEqual(target(None, {"n1": V4}, win=True, nested=True)[0], "host")

    def test_nested_flag_only(self):
        self.assertEqual(target("x86-64-v3", {"n1": V4, "n2": V3}, nested=True)[0],
                         "x86-64-v3,flags=+nested-virt")
        self.assertEqual(target("EPYC-Rome", {"n1": V4, "n2": V3}, nested=True)[0],
                         "EPYC-Rome,flags=+nested-virt")

    def test_keeps_other_options(self):
        self.assertEqual(target("kvm64,hidden=1", {"n1": V4, "n2": V3})[0],
                         "x86-64-v3,hidden=1")

    def test_compliant_untouched(self):
        self.assertEqual(target("x86-64-v3", {"n1": V4, "n2": V3}), (None, None))


class FixCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()

    def tearDown(self):
        self.c.close()


class TestNewFixes(FixCase):
    def test_apply(self):
        p = run(self.c, "--fix", input="yes\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        s = sets(self.c)
        self.assertEqual(s[101]["cpu"], "x86-64-v3")
        self.assertEqual(s[108]["cpu"], "x86-64-v3")              # host, but CPUs differ
        self.assertNotIn("cpu", s.get(102, {}))                     # v2-AES is fine
        self.assertEqual(s[109]["efidisk0"], "local-zfs:1,efitype=4m,pre-enrolled-keys=0")
        self.assertEqual(s[109]["tpmstate0"], "local-zfs:1,version=v2.0")
        self.assertIn("balloon", s[109]["delete"].split(","))
        conf = self.c.conf(109)
        self.assertIn("efidisk0: local-zfs:vm-109-disk-", conf)
        self.assertNotIn("lock:", conf)                              # no task: removed
        self.assertIn("lock: backup", self.c.conf(310))              # vzdump running: kept
        self.assertIn("lock 'backup' left as is: task vzdump is running on pve1", p.stdout)
        log = run(self.c, "log", "kiosk11").stdout
        self.assertRegex(log, r"efidisk0\s+\(unset\) → local-zfs:vm-109-disk-\d+")
        self.assertIn("(unlocked) migrate", log)

    def test_only_unlock(self):
        p = run(self.c, "--fix", "--only", "unlock", input="yes\n")
        self.assertIn("lock: migrate → removed", p.stdout)
        self.assertEqual(sets(self.c), {})
        self.assertNotIn("lock:", self.c.conf(109))
        self.assertIn("Logged as run", p.stdout)

    def test_unlock_rechecks_tasks(self):
        """A task that starts between plan and 'yes' keeps the lock."""
        p = run(self.c, "--fix", "kiosk11", "--only", "unlock", input="yes\n",
                env={"QMLINT_TEST_TASKS_LATE": "1"})
        self.assertIn("lock: migrate → removed", p.stdout)
        self.assertIn("lock 'migrate' kept - task qmigrate is running on pve1", p.stdout)
        self.assertIn("lock: migrate", self.c.conf(109))

    def test_unlock_unknown_tasks(self):
        self.c.patch_state(lambda st: st["api"].pop("/cluster/tasks"))
        p = run(self.c, "--fix", "--only", "unlock", input="yes\n")
        self.assertIn("cluster task list not readable", p.stdout)
        self.assertIn("lock: migrate", self.c.conf(109))

    def test_suspended_never_unlocked(self):
        path = os.path.join(self.c.pve, "nodes", "pve1", "qemu-server", "109.conf")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("lock: migrate", "lock: suspended"))
        p = run(self.c, "--fix", "--only", "unlock", input="yes\n")
        self.assertIn("lock: suspended", self.c.conf(109))
        self.assertNotIn("[unlock]", p.stdout)

    def test_balloon_not_for_passthrough(self):
        path = os.path.join(self.c.pve, "nodes", "pve1", "qemu-server", "104.conf")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("balloon: 0\n", "balloon: 0\nhostpci0: 0000:01:00.0\n"))
        p = run(self.c, "--fix", "securemail", "--only", "balloon", input="yes\n")
        self.assertNotIn("balloon: 0 →", p.stdout)
        self.assertNotIn("balloon device disabled", run(self.c, "securemail", "-v").stdout)

    def test_undo_restores_balloon(self):
        run(self.c, "--fix", "securemail", "--only", "balloon", input="yes\n")
        p = run(self.c, "undo", "last", input="yes\n")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("balloon: 0", self.c.conf(104))

    def test_win11_by_tag(self):
        out = run(self.c, "kiosk11", "-v").stdout
        self.assertIn("Windows 11 without TPM state", out)


if __name__ == "__main__":
    unittest.main()
