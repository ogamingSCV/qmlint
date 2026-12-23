"""Tag normalization, including conservative detection and guided fix."""
import os
import unittest
from unittest.mock import patch
from helpers import load_qmlint, run
from fixture import Cluster

Q = load_qmlint()


class TestTagNormalization(unittest.TestCase):
    def guest(self, kind=Q.CT, os_id="ubuntu", major="24", runtime=True):
        g = kind({"vmid": 100, "name": "guest"})
        g.detected = {"id": os_id, "tag": os_id + major, "label": os_id + " " + major} if os_id else None
        if kind is Q.CT:
            g.docker = runtime
        return g

    def test_confirmed_ubuntu_alias_runtime_and_vlans(self):
        g = self.guest()
        conf = {"tags": "vlan40;manual;22.04;prod;ubuntu22.04;vlan1;ansible",
                "net0": "name=eth0,bridge=vmbr0,tag=40",
                "net1": "name=eth1,bridge=vmbr0,tag=2",
                "net2": "name=eth2,bridge=vmbr0,tag=40"}
        new, finding = Q.normalized_tags(g, conf)
        self.assertEqual(new, ["prod", "ubuntu24", "docker", "manual", "ansible", "vlan2", "vlan40"])
        self.assertEqual(finding[0], Q.BAD)
        conf["tags"] = ";".join(new)
        self.assertIsNone(Q.normalized_tags(g, conf)[1])

    def test_unknown_os_and_trunk_preserve_tags(self):
        g = self.guest(os_id=None, runtime=None)
        conf = {"tags": "vlan10;22.04;docker;manual;test;debian12",
                "net0": "name=eth0,bridge=vmbr0,trunks=20;30",
                "net1": "name=eth1,bridge=vmbr0,tag=2"}
        new, _ = Q.normalized_tags(g, conf)
        self.assertEqual(new, ["test", "debian12", "docker", "22.04", "manual", "vlan2", "vlan10"])

    def test_non_ubuntu_numeric_tag_and_no_docker_evidence(self):
        g = self.guest(Q.VM, os_id="debian", major="13")
        new, _ = Q.normalized_tags(g, {"tags": "22.04;debian12;docker;prod;vlan2",
                                      "net0": "virtio=aa,bridge=vmbr0"})
        self.assertEqual(new, ["prod", "debian13", "docker", "22.04", "vlan2"])

    def test_ct_docker_missing(self):
        g = self.guest()
        new, finding = Q.normalized_tags(g, {"tags": "prod;ubuntu24"})
        self.assertEqual(new, ["prod", "ubuntu24", "docker"])
        self.assertIn("Docker runtime tag", finding[1])
        g.docker = False
        self.assertEqual(Q.normalized_tags(g, {"tags": "prod;ubuntu24;docker"})[1], None)

    def test_vlan_option(self):
        with Cluster() as c:
            path = os.path.join(c.pve, "nodes", "pve1", "qemu-server", "103.conf")
            with open(path) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text.replace("net0: virtio=BC:24:11:00:01:03,bridge=vmbr0",
                                     "net0: virtio=BC:24:11:00:01:03,bridge=vmbr0,tag=20", 1)
                        .replace("tags: web;debian11", "tags: web;debian11;vlan7", 1))
            conf = os.path.join(c.dir, "vlan.conf")
            for value, tags in (("no", "debian12;web;vlan7"), ("yes", "debian12;web;vlan20")):
                with open(conf, "w") as f:
                    f.write("[tags]\nvlan = %s\n" % value)
                p = run(c, "--fix", "web01", "--only", "tag", "--config", conf, input="yes\n")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn("tags: %s\n" % tags, c.conf(103))

    def test_vm_order_guided_fix(self):
        with Cluster() as c:
            p = run(c, "--fix", "web01", "--only", "tag", input="yes\n")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("tags: debian12;web", c.conf(103))

    def test_pve_alphabetical_no_order_only_repeated_fix(self):
        g = self.guest()
        conf = {"tags": "docker;prod;ubuntu24;vlan20", "net0": "name=eth0,bridge=vmbr0,tag=20"}
        with patch.object(Q, "TAG_ORDER_SUPPORTED", False):
            self.assertEqual(Q.normalized_tags(g, conf), (conf["tags"].split(";"), None))
            conf["tags"] = "docker;prod;ubuntu22;vlan20"
            new, finding = Q.normalized_tags(g, conf)
            self.assertIsNotNone(finding)
            conf["tags"] = ";".join(sorted(new))  # model PVE get_unique_tags
            self.assertIsNone(Q.normalized_tags(g, conf)[1])
        with patch.object(Q, "TAG_ORDER_SUPPORTED", True):
            self.assertIn("Tag order", Q.normalized_tags(g, conf)[1][1])

    def test_named_rhel_family_dotted_stale_tags(self):
        g = self.guest(os_id="debian", major="13", runtime=None)
        conf = {"tags": "prod;debian13;vlan99;docker;podman;centos4;rhel3.33;ubuntu54;debian4"}
        new, finding = Q.normalized_tags(g, conf)
        self.assertEqual(new, ["prod", "debian13", "docker", "podman", "vlan99"])
        self.assertIsNotNone(finding)
        variants = ["rhel9.4", "rocky9.2", "alma8.10", "almalinux9.11", "centos7.123", "ol8.10"]
        manual = ["rhel-data", "rhel3.33-custom", "rocky9.test", "rhel9.4.1", "3.33"]
        conf["tags"] = ";".join(["debian13"] + variants + manual)
        self.assertEqual(Q.normalized_tags(g, conf)[0], ["debian13"] + manual)
        g.detected = None
        self.assertTrue(set(variants).issubset(Q.normalized_tags(g, conf)[0]))
        # Custom configured RHEL major.minor keeps the exact detected canonical tag.
        with patch.dict(Q.TAG_RULES, {"rhel": "rhel{major}.{minor}"}):
            g.detected = Q.detect_os({"id": "rhel", "name": "Red Hat Enterprise Linux", "version-id": "9.4"})
            self.assertEqual(Q.normalized_tags(g, {"tags": "rhel9;rhel9.3"})[0], ["rhel9.4"])
