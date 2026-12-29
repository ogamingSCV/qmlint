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
        for name, value in (("TAG_NODE", "yes"), ("TAG_VNET", "vlan"), ("NODES", {}),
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
        with patch.object(Q, "TAG_NODE", "no"):
            self.assertEqual(self.tags("debian13;pve01;web;vlan20", "PVE02"),
                             ("debian13;pve01;web;vlan20", None))

    def test_remove(self):
        with patch.object(Q, "TAG_NODE", "remove"):
            self.assertEqual(self.tags("debian13;web;pve01;PVE02;vlan20"),
                             ("debian13;web;vlan20",
                              "Node tag pve01,PVE02 -> remove ([tags] node = remove)"))
            self.assertEqual(self.tags("debian13;docker;web;vlan20"),       # a node is named docker
                             ("debian13;docker;web;vlan20", None))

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

    def test_on_and_removed_again(self):
        """For a migration job: yes, remove, no - afterwards everything is as before."""
        self.qmlint("autotag", "run")
        ids = [101, 102, 103]
        before = [self.c.conf(i) for i in ids]
        self.config("node = yes\nautotag_max_guests = 1\nautotag_max_percent = 1\n")
        self.on()
        self.qmlint("autotag", "run", "--_timer")
        self.assertIn("pve1", self.tag_line(103))
        self.config("node = remove\nautotag_max_guests = 1\nautotag_max_percent = 1\n")
        self.on()
        self.qmlint("autotag", "run", "--_timer")            # does not count for the limit
        self.assertIsNone(self.state()["blocked"])
        tags = lambda text: re.findall(r"(?m)^tags: (.*)$", text.split("\n[")[0])
        self.assertEqual([tags(self.c.conf(i)) for i in ids], [tags(t) for t in before])
        self.assertIn("All tags are correct", self.qmlint("autotag", "run"))

    def set_tags(self, tags):
        path = os.path.join(self.c.pve, "nodes", "pve1", "qemu-server", "101.conf")
        with open(path) as f:
            head, sep, rest = f.read().partition("\n[")
        head = re.sub(r"(?m)^tags: .*\n?", "", head).rstrip("\n")
        with open(path, "w") as f:
            f.write(head + "\ntags: %s\n" % tags + sep + rest)

    def test_the_only_tag(self):
        """No tag left: the option is deleted, not set to an empty value. Undo brings it back."""
        g = types.SimpleNamespace(detected=None, node="pve1", kind="qemu", vmid=101, exempt=False)
        with patch.object(Q, "TAG_NODE", "remove"), patch.object(Q, "cluster_nodes", lambda: ["pve1"]), \
                patch.object(Q, "NODES", {}):
            seen = []
            Q._tag_item(g, {"tags": "pve1"}, lambda *a, **k: seen.append(a))
            self.assertEqual(seen[0][2], "tags: pve1 → (none)")
            conf = {"tags": "pve1"}
            seen[0][4](conf)
            self.assertEqual(conf, {})
            calls = []
            cur = types.SimpleNamespace(vmid=101, node="pve1", kind="qemu", cur={},
                                        nxt={"tags": "pve1"}, name="a", short="a")
            with patch.object(Q, "pvesh", lambda *a, **k: calls.append(a)), \
                    patch.object(Q, "_Guests", lambda: {101: cur}), \
                    patch.object(Q, "ChangeLog") as log:
                Q.write_tags([(cur, "pve1", "")], "autotag", "x")
            self.assertEqual(calls[0][2], {"delete": "tags"})
            log.return_value.record.assert_called_once_with(cur, [("tags", "pve1", None, "")])

    def test_no_leaves_own_node_names_alone(self):
        self.qmlint("autotag", "run")
        self.set_tags("pve1;pve2;zz")
        self.config("node = no\nautotag_max_guests = 0\nautotag_max_percent = 0\n")
        self.qmlint("autotag", "run")
        self.assertLessEqual({"pve1", "pve2", "zz"}, set(self.tag_line(101)))

    def test_bad_value(self):
        self.config("node = maybe\n")
        p = run(self.c, "autotag", "--config", self.conf)
        self.assertIn("[tags] node must be one of: yes, no, remove", p.stderr + p.stdout)


if __name__ == "__main__":
    unittest.main()
