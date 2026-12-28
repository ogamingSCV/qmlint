"""Explicit --only categories: unused, nic, diskbackup, bus, winscsi, machine, raw,
privnesting. Asked item by item in a terminal, then 'yes'."""

import os
import sys
import unittest

from fixture import Cluster
from helpers import LAUNCH, QMLINT, details, run, run_pty
from test_fix import sets


class ExplicitCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()

    def tearDown(self):
        self.c.close()

    def pty(self, args, answers, **env):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never"] + args,
                       self.c.env(**env), answers)

    def edit(self, vmid, node, kind, fn):
        path = os.path.join(self.c.pve, "nodes", node, kind, "%d.conf" % vmid)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(fn(text))

    def run_one(self, args, n_select=1, extra=()):
        return self.pty(args, [("Select?", "y")] * n_select + list(extra) +
                        [("action(s): ", "yes\n")])


class TestConfigCategories(ExplicitCase):
    def test_nic_keeps_mac(self):
        out = self.run_one(["--fix", "dc1", "--only", "nic"])
        self.assertIn("netkvm", out)                                   # warning
        self.assertIn("net0: model e1000 → virtio (MAC kept)", out)
        self.assertEqual(sets(self.c)[101]["net0"], "virtio=BC:24:11:00:01:01,bridge=vmbr0")
        self.assertIn("net0", run(self.c, "log").stdout)                # undoable change

    def test_diskbackup(self):
        out = self.run_one(["--fix", "web01", "--only", "diskbackup"])
        self.assertIn("scsi1: backup=0 → backup=1", out)
        self.assertNotIn("backup=0", sets(self.c)[103]["scsi1"])
        p = run(self.c, "undo", "last", input="yes\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_machine_windows_keeps_version(self):
        out = self.run_one(["--fix", "dc1", "--only", "machine"])
        self.assertIn("ens18 -> enp6s18", out)                         # category warning
        self.assertIn("new chipset/devices", out)                      # Windows note
        self.assertEqual(sets(self.c)[101]["machine"], "pc-q35-9.2+pve1")

    def test_machine_linux(self):
        self.run_one(["--fix", "legacy", "--only", "machine"])
        self.assertEqual(sets(self.c)[201]["machine"], "q35")

    def test_machine_in_details(self):
        d = details(run(self.c, "legacy", "-v").stdout, 201)
        self.assertIn("machine i440fx → q35 would change: NIC names change", d)
        self.assertIn("ens18 -> enp6s18", run(self.c, "explain", "machine").stdout)

    def test_privnesting(self):
        out = self.run_one(["--fix", "vpn", "--only", "privnesting"])
        self.assertIn("features: nesting=1 → (none)", out)
        self.assertEqual(sets(self.c)[303]["delete"], "features")

    def test_winscsi(self):
        self.edit(101, "pve1", "qemu-server",
                  lambda t: t.replace("sata0:", "scsi0:").replace("order=ide2;sata0", "order=scsi0"))
        p = run(self.c, "--fix", "dc1", "--only", "scsihw", input="\n")
        self.assertIn("then --only winscsi", p.stdout)
        out = self.run_one(["--fix", "dc1", "--only", "winscsi"])
        self.assertIn("scsihw: lsi → virtio-scsi-single (boot disk on SCSI)", out)
        self.assertEqual(sets(self.c)[101]["scsihw"], "virtio-scsi-single")


class TestActionCategories(ExplicitCase):
    def test_unused_with_size(self):
        out = self.run_one(["--fix", "app01", "--only", "unused"])
        self.assertIn("destroys the volume", out)
        self.assertIn("delete unused0: local-zfs:vm-106-disk-9 (10.0 GiB)", out)
        self.assertEqual(sets(self.c)[106], {"delete": "unused0"})
        self.assertNotIn("unused0", self.c.conf(106).split("[")[0])
        self.assertIn("(volume deleted) unused0 local-zfs:vm-106-disk-9", run(self.c, "log").stdout)

    def test_unused_ct(self):
        out = self.run_one(["--fix", "wiki", "--only", "unused"])
        self.assertIn("(size unknown)", out)
        self.assertEqual(sets(self.c)[311], {"delete": "unused0"})

    def test_raw_removes_lines(self):
        out = self.run_one(["--fix", "vpn", "--only", "raw"], n_select=2)
        self.assertIn("removed 'lxc.apparmor.profile: unconfined'", out)
        conf = self.c.conf(303)
        self.assertNotIn("lxc.apparmor.profile", conf)
        self.assertNotIn("lxc.cap.drop", conf)
        self.assertIn("lxc.cgroup2.devices.allow: c 10:200 rwm", conf)   # device line stays
        self.assertIn("(raw removed) lxc.cap.drop:", run(self.c, "log").stdout)

    def test_bus_stopped_vm(self):
        self.edit(108, "pve1", "qemu-server", lambda t: t.replace(
            "boot: order=scsi0", "boot: order=sata1;scsi0").replace(
            "scsihw:", "sata1: local-zfs:vm-108-disk-1,model=OLD,size=4G\nscsihw:"))
        out = self.run_one(["--fix", "testbox", "--only", "bus"])
        self.assertIn("sata1 → scsi1", out)
        conf = self.c.conf(108)
        self.assertIn("scsi1: local-zfs:vm-108-disk-1,size=4G", conf)
        self.assertIn("boot: order=scsi1;scsi0", conf)
        self.assertNotIn("sata1", conf)
        self.assertIn("(bus) sata1 → scsi1", run(self.c, "log").stdout)

    def test_bus_running_needs_now(self):
        out = self.run_one(["--fix", "dc1", "--only", "bus"])
        self.assertIn("is running - skipped (stop it first, or use --now)", out)
        self.assertIn("sata0:", self.c.conf(101))

    def test_bus_running_with_now(self):
        out = self.run_one(["--fix", "dc1", "--only", "bus", "--now"])
        self.assertIn("vioscsi driver must be installed", out)
        self.assertIn("running again", out)
        conf = self.c.conf(101)
        self.assertIn("scsi0: local-zfs:vm-101-disk-0", conf)
        self.assertIn("boot: order=ide2;scsi0;net0", conf)
        acts = [c["path"].rsplit("/", 1)[-1] for c in self.c.calls() if "/status/" in c["path"]]
        self.assertEqual(acts, ["shutdown", "start"])

    def test_accept_from_explicit(self):
        out = self.pty(["--fix", "web01", "--only", "diskbackup"],
                       [("Select?", "a"), ("Reason", "scratch disk\n"), ("Valid until", "\n")])
        self.assertIn("° accepted:", out)
        self.assertIn("° disks excluded from backup", details(run(self.c, "web01", "-v").stdout, 103))


if __name__ == "__main__":
    unittest.main()
