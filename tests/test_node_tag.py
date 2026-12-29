"""[tags] node = yes: every guest carries the name of the node it is on."""

import json
import os
import re
import types
import unittest
from unittest.mock import patch

from helpers import load_qmlint, run
from test_autotag import AutotagCase, NO_LIMIT

Q = load_qmlint()


class TestNormalize(unittest.TestCase):
    def setUp(self):
        for name, value in (("TAG_NODE", True), ("TAG_VNET", "vlan"), ("NODES", {}),
                            ("cluster_nodes", lambda: ["pve01", "PVE02", "docker", "servers"]),
                            ("sdn_vnets", lambda: {})):
            p = patch.object(Q, name, value)
            p.start()
            self.addCleanup(p.stop)

    def tags(self, old, node="pve01", net="virtio=AA,bridge=vmbr0,tag=20"):
        g = types.SimpleNamespace(detected={"tag": "debian13", "label": "Debian 13"}, node=node)
        new, finding = Q.normalized_tags(g, {"tags": old, "net0": net})
        self.assertEqual(Q.ordered_tags(new, g.detected), new)          # the order check agrees
        return ";".join(new), finding[1] if finding else None

    def test_right_before_the_vlans(self):
        self.assertEqual(self.tags("prod;debian13;web;vlan20"),
                         ("prod;debian13;web;pve01;vlan20", "Node tag missing -> pve01"))
        self.assertEqual(self.tags("prod;debian13;web;pve01;vlan20")[1], None)

    def test_replaced_after_a_migration(self):
        self.assertEqual(self.tags("debian13;web;pve01;vlan20", "PVE02"),
                         ("debian13;web;pve02;vlan20", "Node tag pve01 is out of date -> pve02"))
        self.assertEqual(self.tags("pve01;PVE02;debian13;vlan20")[0], "debian13;pve01;vlan20")

    def test_a_name_with_a_meaning_is_not_used(self):
        self.assertEqual(self.tags("debian13;docker;vlan20", "docker"),
                         ("debian13;docker;vlan20", None))
        vnets = {"servers": {"type": "vlan", "number": 30, "bridge": "vmbr0", "nodes": set(),
                             "zone": "z"}}
        with patch.object(Q, "sdn_vnets", lambda: vnets), patch.object(Q, "TAG_VNET", "both"):
            self.assertIsNone(Q.node_tag("servers"))
            self.assertEqual(self.tags("debian13;pve01;servers;vlan30", net="virtio=AA,bridge=servers")[1],
                             "Tag order differs from canonical order")

    def test_off_means_a_manual_tag(self):
        with patch.object(Q, "TAG_NODE", False):
            self.assertEqual(self.tags("debian13;pve01;web;vlan20", "PVE02"),
                             ("debian13;pve01;web;vlan20", None))

    def test_only_the_node_does_not_count_for_the_limit(self):
        work = [(1, "web;pve01", "web;pve02"), (2, None, "pve01"), (3, "web;pve01", "db;pve02")]
        self.assertEqual(Q.autotag_counted(work), work[2:])


class TestCluster(AutotagCase):
    def tag_line(self, vmid):
        return re.search(r"(?m)^tags: (.*)$", self.c.conf(vmid).split("\n[")[0]).group(1).split(";")

    def test_off_by_default(self):
        self.qmlint("autotag", "run")
        self.assertNotIn("pve1", self.tag_line(103))

    def test_follows_the_guest(self):
        """All guests of a node move at once: no block, although the limit is 1 guest."""
        self.config(NO_LIMIT)
        self.qmlint("autotag", "run")                        # everything else is correct
        self.config("node = yes\nautotag_max_guests = 1\nautotag_max_percent = 1\n")
        self.on()
        self.qmlint("autotag", "run", "--_timer")
        self.assertIsNone(self.state()["blocked"])
        self.assertGreater(self.state()["changed"], 5)
        self.assertIn("pve1", self.tag_line(103))

        nodes = os.path.join(self.c.pve, "nodes")
        os.rename(os.path.join(nodes, "pve1", "qemu-server", "103.conf"),
                  os.path.join(nodes, "pve2", "qemu-server", "103.conf"))
        path = os.path.join(self.c.pve, ".vmlist")
        with open(path) as f:
            vmlist = json.load(f)
        vmlist["ids"]["103"]["node"] = "pve2"
        with open(path, "w") as f:
            json.dump(vmlist, f)
        self.c.patch_state(lambda st: [r.update(node="pve2") for r in st["api"].get(
            "/cluster/resources", []) if r.get("vmid") == 103])
        self.on()
        self.assertRegex(self.qmlint("autotag", "run", "--_timer"),
                         r"^103 \S+: tags: \S*pve1\S* → \S*pve2\S*\n$")

    def test_a_guest_that_moved_meanwhile_is_left_for_the_next_run(self):
        g = types.SimpleNamespace(vmid=1, node="pve1", error=None, source=None)
        cur = types.SimpleNamespace(vmid=1, node="pve2", error=None, cur={}, nxt={"tags": "a"})
        with patch.object(Q, "_Guests", lambda: {1: cur}):
            self.assertEqual(Q.tag_work([g], lambda g, c: ["b"]), [])
            g.node = "pve2"
            self.assertEqual(Q.tag_work([g], lambda g, c: ["b"]), [(cur, "a", "b")])

    def test_fix(self):
        self.config("node = yes\n")
        p = run(self.c, "--fix", "103", "--only", "tag", "--config", self.conf, input="yes\n")
        self.assertIn("pve1", self.tag_line(103), p.stdout)

    def test_bad_value(self):
        self.config("node = maybe\n")
        p = run(self.c, "autotag", "--config", self.conf)
        self.assertIn("[tags] node must be yes or no", p.stderr + p.stdout)


if __name__ == "__main__":
    unittest.main()
