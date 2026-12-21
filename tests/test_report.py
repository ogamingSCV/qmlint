"""Report tests against the simulated cluster (read-only, one cluster for all tests)."""

import os
import sys
import tempfile
import unittest

from fixture import Cluster
from helpers import details, row, run

LINUX = sys.platform.startswith("linux")


class TestReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()
        p = run(cls.c, "-v", "--wide")
        cls.rc, cls.out, cls.err = p.returncode, p.stdout, p.stderr

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_runs_and_counts(self):
        self.assertEqual(self.rc, 0, self.err)
        self.assertIn("Collected 10 VMs, 11 CTs on 2 nodes", self.err)
        self.assertIn("── Windows (4)", self.out)
        self.assertIn("── Linux (4)", self.out)
        self.assertIn("── BSD / appliances (2)", self.out)
        self.assertIn("10 VMs:", self.out)

    def test_templates_skipped(self):
        self.assertIsNone(row(self.out, 900))
        self.assertIsNone(row(self.out, 399))

    def test_bad_windows_vm(self):
        r = row(self.out, 101)
        for s in ("dc1.example.com", "agent off", "sata0", "e1000", "kvm64*", "ISO",
                  "ide2;sata0;net0", "lsi", "✗"):
            self.assertIn(s, r)
        d = details(self.out, 101)
        self.assertIn("sata0 on SATA -> move to SCSI, install vioscsi driver first", d)
        self.assertIn("cache not allowed on this storage: sata0 (writeback)", d)
        self.assertIn("start at boot disabled on a prod VM", d)

    def test_agent_detection_tag_and_balloon(self):
        r = row(self.out, 102)
        self.assertIn("Server 2019", r)
        d = details(self.out, 102)
        self.assertIn("OS tag 'win2k22' does not match Server 2019 -> 'win2k19'", d)
        self.assertIn("balloon driver not active in guest (ballooning configured", d)
        self.assertIn("SCSI controller virtio-scsi-pci -> virtio-scsi-single", d)

    def test_pending_and_hdd_storage(self):
        r = row(self.out, 103)
        self.assertIn("Debian 12", r)
        self.assertIn("scsi0;net0→scsi0", r)
        self.assertIn("⟳", r)
        d = details(self.out, 103)
        self.assertIn("HDD-backed storage, ssd=1 should be removed: scsi1", d)
        self.assertIn("OS tag 'debian11' does not match Debian 12 -> 'debian12'", d)
        self.assertIn("disks excluded from backup (backup=0): scsi1", d)
        self.assertIn("pending: boot, scsi0", d)

    def test_appliance_and_bsd(self):
        self.assertIn("appliance", row(self.out, 104))
        d = details(self.out, 104)
        self.assertIn("ISO local:iso/openbsd79.iso inserted", d)
        self.assertNotIn("OS tag", d)
        self.assertNotIn("no connection", d)
        self.assertIn("agent ok, no info", row(self.out, 105))

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_outdated_qemu_local(self):
        if not self.c.outdated_qemu:
            self.skipTest("cannot simulate a deleted QEMU binary on this system")
        self.assertIn("Q!", row(self.out, 106))
        self.assertIn("runs an outdated QEMU binary", details(self.out, 106))

    def test_unused_disk(self):
        self.assertIn("+1u", row(self.out, 106))

    def test_compliant_remote_windows11(self):
        r = row(self.out, 107)
        self.assertIn("Windows 11", r)
        self.assertIn("✓ OK", r)

    def test_stopped_test_vm(self):
        r = row(self.out, 108)
        self.assertIn("stopped", r)
        d = details(self.out, 108)
        self.assertIn("start at boot enabled on a test/dev VM", d)
        self.assertIn("not included in any enabled backup job", d)
        self.assertIn("node CPUs differ (pve1 v4 · pve2 v3)", d)
        self.assertIn("would fail if the disks ever move; use x86-64-v3", d)
        self.assertIn("KSM disabled for this VM", d)

    def test_remote_eol_legacy_boot_and_qemu(self):
        r = row(self.out, 201)
        for s in ("Debian 10 EOL", "legacy:cdn", "virtio0"):
            self.assertIn(s, r)
        if self.c.outdated_qemu_pve2:           # deleted-binary QEMU possible here (Linux)
            self.assertIn("Q!", r)

    def test_storage_media(self):
        for s in ("local-zfs@pve1       ssd", "hddpool@pve1         hdd",
                  "local-lvm@pve1       hdd", "ceph@pve2            ssd"):
            self.assertIn(s, self.out)


class TestTargetsAndConfig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_short_name_vmid_and_prefix(self):
        p = run(self.c, "dc1", "107", "legac")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIsNotNone(row(p.stdout, 101))
        self.assertIsNotNone(row(p.stdout, 107))
        self.assertIsNotNone(row(p.stdout, 201))
        self.assertIsNone(row(p.stdout, 102))

    def test_ambiguous_and_unknown(self):
        p = run(self.c, "dc")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("ambiguous", p.stderr)
        p = run(self.c, "nosuchvm")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("No VM or container matches", p.stderr)

    def test_config_ignore_hide_storage_and_tags(self):
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as f:
            f.write("[checks]\nignore = onboot, ksm\n[display]\nhide = startup\n"
                    "[storage]\nhddpool = ssd\n[tags]\nnonprod = lab\n")
        try:
            p = run(self.c, "--config", f.name, "-v")
        finally:
            os.unlink(f.name)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("start at boot", p.stdout)
        self.assertNotIn("KSM disabled", p.stdout)
        self.assertNotIn("Startup", p.stdout.splitlines()[1] if p.stdout else "")
        self.assertNotIn("should be removed", details(p.stdout, 103))

    def test_unknown_config_values_warn(self):
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as f:
            f.write("[checks]\nignore = nonsense\n")
        try:
            p = run(self.c, "--config", f.name, "dc1")
        finally:
            os.unlink(f.name)
        self.assertIn("unknown check 'nonsense'", p.stderr)

    def test_api_fallback_without_config_files(self):
        empty = tempfile.mkdtemp()
        p = run(self.c, "web01", env={"QMLINT_PVE_DIR": empty})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("scsi0;net0→scsi0", row(p.stdout, 103))

    def test_print_config_and_version(self):
        p = run(self.c, "--print-config")
        self.assertIn("[storage]", p.stdout)
        p = run(self.c, "--version")
        self.assertRegex(p.stdout.strip(), r"^qmlint \d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
