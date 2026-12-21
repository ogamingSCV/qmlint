"""Unit tests for qmlint's parsing and helper functions."""

import os
import re
import tempfile
import unittest

from helpers import SETUP, KEY_RE, load_qmlint

Q = load_qmlint()


class TestOptions(unittest.TestCase):
    def test_parse_and_build_roundtrip(self):
        s = "local-zfs:vm-100-disk-0,cache=writeback,discard=on,size=32G"
        first, opts = Q.parse_opts(s)
        self.assertEqual(first, "local-zfs:vm-100-disk-0")
        self.assertEqual(opts["cache"], "writeback")
        self.assertEqual(Q.build_opts(first, opts), s)

    def test_file_key_and_flags(self):
        first, opts = Q.parse_opts("file=local:iso/x.iso,media=cdrom")
        self.assertEqual(first, "local:iso/x.iso")
        self.assertEqual(opts, {"media": "cdrom"})

    def test_machine(self):
        self.assertEqual(Q.parse_machine(None), ("i440fx", None, {}))
        self.assertEqual(Q.parse_machine("q35")[:2], ("q35", None))
        self.assertEqual(Q.parse_machine("pc-q35-11.0+pve2")[:2], ("q35", "11.0+pve2"))
        base, ver, opts = Q.parse_machine("type=pc-q35-9.0,viommu=intel")
        self.assertEqual((base, ver, opts), ("q35", "9.0", {"viommu": "intel"}))

    def test_boot(self):
        self.assertIsNone(Q.parse_boot("cdn"))
        self.assertIsNone(Q.parse_boot(None))
        self.assertEqual(Q.parse_boot("order=scsi0;ide2;net0"), ["scsi0", "ide2", "net0"])
        self.assertEqual(Q.parse_boot("order="), [])

    def test_agent(self):
        for val, exp in (("1", True), ("0", False), (None, False),
                         ("enabled=1,fstrim_cloned_disks=1", True), ("0,type=virtio", False)):
            self.assertEqual(Q.agent_enabled(val), exp, val)

    def test_tags(self):
        self.assertEqual(Q.parse_tags("prod;win2k19 dc,x"), ["prod", "win2k19", "dc", "x"])
        self.assertEqual(Q.os_tags(["prod", "win2k19", "debian12", "rhel9", "dc"]),
                         ["win2k19", "debian12", "rhel9"])


class TestDetectOS(unittest.TestCase):
    def check(self, info, label, ostype, tag):
        d = Q.detect_os(info)
        self.assertEqual((d["label"], d["ostype"], d["tag"]), (label, ostype, tag))

    def test_windows(self):
        self.check({"id": "mswindows", "kernel-release": "17763", "variant-id": "server",
                    "pretty-name": "Windows Server 2019 Standard"}, "Server 2019", "win10", "win2k19")
        self.check({"id": "mswindows", "kernel-release": "20348", "variant-id": "server"},
                   "Server 2022", "win11", "win2k22")
        # Windows 11 that reports itself as "Windows 10" (known agent bug)
        self.check({"id": "mswindows", "kernel-release": "26100", "variant-id": "client",
                    "pretty-name": "Windows 10 Pro"}, "Windows 11", "win11", "win11")

    def test_linux_short_names_and_tags(self):
        self.check({"id": "rhel", "name": "Red Hat Enterprise Linux", "version-id": "9.4"},
                   "RHEL 9.4", "l26", "rhel9")
        self.check({"id": "ubuntu", "name": "Ubuntu", "version-id": "24.04"},
                   "Ubuntu 24.04", "l26", "ubuntu24")
        self.check({"id": "almalinux", "name": "AlmaLinux", "version-id": "9.5"},
                   "Alma 9.5", "l26", "alma9")
        self.check({"id": "debian", "name": "Debian GNU/Linux", "version-id": "13"},
                   "Debian 13", "l26", "debian13")

    def test_eol(self):
        d = Q.detect_os({"id": "debian", "name": "Debian GNU/Linux", "version-id": "10"})
        self.assertEqual(str(d["eol"]), "2024-06-30")


class TestConfigFiles(unittest.TestCase):
    def test_read_conf_with_pending_delete_and_snapshot(self):
        tmp = tempfile.mkdtemp()
        d = os.path.join(tmp, "nodes", "n1", "qemu-server")
        os.makedirs(d)
        with open(os.path.join(d, "100.conf"), "w") as f:
            f.write("#description\nboot: order=scsi0;net0\nonboot: 1\nscsi0: a,size=1G\n\n"
                    "[PENDING]\nboot: order=scsi0\ndelete: onboot,!tags\n\n"
                    "[snap1]\nscsi0: old\n")
        q = load_qmlint()
        q.PVE_DIR = tmp
        cur, pend, deletes = q.read_conf_file("n1", 100)
        self.assertEqual(cur["scsi0"], "a,size=1G")
        self.assertEqual(pend, {"boot": "order=scsi0"})
        self.assertEqual(deletes, {"onboot", "tags"})

    def test_set_keys_keeps_comments(self):
        text = Q.CONFIG_TEMPLATE
        new = Q.set_keys(text, "storage", {"san01": "ssd", "nas": "hdd"}, drop=lambda k: True)
        block = new[new.index("[storage]"):new.index("[tags]")]
        self.assertIn("# Storage media for shared storages", block)
        self.assertIn("nas = hdd", block)
        self.assertIn("san01 = ssd", block)
        again = Q.set_keys(new, "storage", {"san01": "hdd"}, drop=lambda k: True)
        block = again[again.index("[storage]"):again.index("[tags]")]
        self.assertNotIn("nas = hdd", block)
        self.assertIn("san01 = hdd", block)
        # new section at the end; drop only bare keys (node settings stay)
        n = Q.set_keys(again, "node:pve1", {"local-zfs": "ssd", "update.proxy": "http://p"})
        n = Q.set_keys(n, "node:pve1", {"local-zfs": "hdd"}, drop=lambda k: "." not in k)
        self.assertTrue(n.endswith("[node:pve1]\nupdate.proxy = http://p\nlocal-zfs = hdd\n"))

    def test_config_template_loads_cleanly(self):
        q = load_qmlint()
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as f:
            # activate every example line of the template
            f.write(re.sub(r"^#(\w[^\n]*=)", r"\1", q.CONFIG_TEMPLATE, flags=re.M))
        try:
            self.assertTrue(q.load_config(f.name))
        finally:
            os.unlink(f.name)
        self.assertEqual(q.STORAGE_MEDIA.get("san01"), "ssd")
        self.assertIn("ssd", q.IGNORE)
        self.assertEqual(q.WIN_TAGS["Server 2019"], "win2k19")
        self.assertEqual(q.EOL_DATES[("debian", "12")], "2028-06-30")


class TestRelease(unittest.TestCase):
    def test_versions(self):
        self.assertLess(Q._vtuple("1.9.0"), Q._vtuple("1.10.0"))
        self.assertGreater(Q._vtuple("2.0.0"), Q._vtuple("1.99.99"))
        self.assertRegex(Q.__version__, r"^\d+\.\d+\.\d+$")

    def test_release_keys_match_setup_sh(self):
        with open(SETUP) as f:
            setup_keys = set(KEY_RE.findall(f.read()))
        self.assertTrue(Q.RELEASE_KEYS)
        self.assertEqual(set(Q.RELEASE_KEYS), setup_keys)

    def test_version_file_matches_script(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "VERSION")
        if os.path.exists(path):
            with open(path) as f:
                self.assertEqual(f.read().strip(), Q.__version__)



class TestTagMismatch(unittest.TestCase):
    def test_version_missing_is_optional(self):
        for tags, exp in ((["debian"], "debian13"), (["ubuntu"], "ubuntu26"),
                          (["deb"], "debian12"), (["windows"], "win2k22"),
                          (["almalinux"], "alma9"), (["alpine"], "alpine3.22")):
            self.assertEqual(Q.tag_mismatch(tags, exp, "x")[0], Q.OPT, tags)
        self.assertIn("without version -> 'debian13'", Q.tag_mismatch(["debian"], "debian13",
                                                                       "Debian 13")[1])

    def test_wrong_is_bad(self):
        for tags, exp in ((["debian12"], "debian13"), (["ubuntu"], "debian13"),
                          (["debian", "debian12"], "debian13"), (["win2k19"], "win2k22")):
            self.assertEqual(Q.tag_mismatch(tags, exp, "x")[0], Q.BAD, tags)


if __name__ == "__main__":
    unittest.main()
