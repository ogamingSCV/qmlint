"""NICs on SDN VNets: tags ([tags] vnet), colors, and the hint for VLANs set by hand."""

import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

from fixture import Cluster
from helpers import details, load_qmlint, run

Q = load_qmlint()


def config(**vnets):
    """The applied SDN state as PVE writes it."""
    return {"version": 3, "controllers": {"ids": {}}, "subnets": {"ids": {}},
            "zones": {"ids": {
                "unifi": {"type": "vlan", "bridge": "vmbr0", "ipam": "pve"},
                "dc2": {"type": "vlan", "bridge": "vmbr0", "nodes": {"pve2": 1}},
                "other": {"type": "vlan", "bridge": "vmbr1"},
                "vx": {"type": "vxlan", "peers": "10.0.0.1"}, "nat": {"type": "simple"},
                "stack": {"type": "qinq", "bridge": "vmbr0", "tag": 100}}},
            "vnets": {"ids": dict((n, {"type": "vnet", "zone": z, "tag": t}) if t else
                                  (n, {"type": "vnet", "zone": z}) for n, (z, t) in vnets.items())}}


VNETS = {"servers": ("unifi", 20), "iot": ("unifi", 40), "overlay": ("vx", 11000),
         "natnet": ("nat", None), "double": ("stack", 30), "prod": ("unifi", 50)}


class Guest(object):
    detected = docker = podman = None
    node = "pve1"


class VnetCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "sdn"))
        self.sdn(config(**VNETS))
        for p in (patch.object(Q, "PVE_DIR", self.tmp.name), patch.object(Q, "SDN", {})):
            p.start()
            self.addCleanup(p.stop)

    def sdn(self, cfg):
        with open(os.path.join(self.tmp.name, "sdn", ".running-config"), "w") as f:
            f.write(cfg if isinstance(cfg, str) else json.dumps(cfg))
        Q.SDN.clear()

    def tags(self, mode, tags, *nets):
        conf = dict(("net%d" % i, "name=eth%d,%s" % (i, n)) for i, n in enumerate(nets))
        conf["tags"] = tags
        with patch.object(Q, "TAG_VNET", mode):
            new, finding = Q.normalized_tags(Guest(), conf)
            self.assertEqual(Q.ordered_tags(new), new)          # auto-sort agrees
            self.assertEqual(Q.normalized_tags(Guest(), dict(conf, tags=";".join(new))),
                             (new, None))                       # stable after a fix
        return ";".join(new)


class TestModes(VnetCase):
    def test_each_mode(self):
        for mode, want in (("vlan", "web;vlan20"), ("name", "web;servers"),
                           ("both", "web;vlan20;servers"), ("no", "web")):
            self.assertEqual(self.tags(mode, "web", "bridge=servers"), want, mode)

    def test_bridge_with_vlan_is_the_same_in_every_mode(self):
        for mode in Q.VNET_MODES:
            self.assertEqual(self.tags(mode, "web", "bridge=vmbr0,tag=20"), "web;vlan20", mode)

    def test_order_name_after_its_number(self):
        self.assertEqual(self.tags("both", "iot;servers;web", "bridge=iot", "bridge=servers",
                                   "bridge=vmbr0,tag=30"),
                         "web;vlan20;servers;vlan30;vlan40;iot")

    def test_switching_modes_replaces(self):
        self.assertEqual(self.tags("name", "web;vlan20", "bridge=servers"), "web;servers")
        self.assertEqual(self.tags("both", "web;servers", "bridge=servers"), "web;vlan20;servers")

    def test_moved_to_another_vnet(self):
        self.assertEqual(self.tags("both", "web;vlan20;servers", "bridge=iot"), "web;vlan40;iot")
        # with one NIC that cannot be classified nothing is removed
        self.assertEqual(self.tags("both", "vlan20;servers", "bridge=iot", "bridge=vmbr0"),
                         "vlan20;servers;vlan40;iot")

    def test_name_is_a_manual_tag_in_vlan_mode(self):
        self.assertEqual(self.tags("vlan", "servers;web", "bridge=iot"), "servers;web;vlan40")

    def test_zone_types(self):
        self.assertEqual(self.tags("vlan", "", "bridge=overlay"), "vxlan11000")
        self.assertEqual(self.tags("both", "", "bridge=overlay"), "vxlan11000;overlay")
        for net, name in (("natnet", "natnet"), ("double", "double")):
            self.assertEqual(self.tags("vlan", "vlan9", "bridge=" + net), "vlan9")
            self.assertEqual(self.tags("name", "vlan9", "bridge=" + net), name)

    def test_vlan_inside_a_vnet_is_not_guessed(self):
        self.assertEqual(self.tags("vlan", "vlan9", "bridge=servers,tag=5"), "vlan9")
        self.assertEqual(self.tags("both", "vlan9", "bridge=servers,trunks=5;6"), "vlan9;servers")
        self.assertEqual(self.tags("no", "vlan9", "bridge=servers,tag=5"), "vlan9")

    def test_name_with_another_meaning_uses_the_number(self):
        self.assertEqual(self.tags("name", "", "bridge=prod"), "vlan50")
        for name in ("docker", "debian12", "vlan30", "appliance", "nested", "Test"):
            self.assertIsNone(Q.vnet_name_tag(name), name)

    def test_documented_table(self):
        """The combinations in the config template and the README."""
        rows = re.findall(r"(?m)^#   (yes|no) +(vlan|name|both|no) +(\S+) +(\S+) ", Q.CONFIG_TEMPLATE)
        self.assertEqual(len(rows), 6)
        for vlan, vnet, nic, sdn in rows:
            with patch.object(Q, "TAG_VLAN", vlan == "yes"):
                for net, want in (("bridge=vmbr0,tag=20", nic), ("bridge=servers", sdn)):
                    want = "" if want == "-" else ";" + want
                    self.assertEqual(self.tags(vnet, "web", net), "web" + want, (vlan, vnet))
                    if not want:                           # '-': left alone
                        self.assertEqual(self.tags(vnet, "web;vlan9", net), "web;vlan9")

    def test_only_vnets(self):
        with patch.object(Q, "TAG_VLAN", False):
            self.assertEqual(self.tags("name", "web;vlan20", "bridge=servers"), "web;servers")
            self.assertEqual(self.tags("name", "web", "bridge=servers", "bridge=vmbr0,tag=30"),
                             "web;servers")

    def test_own_vxlan_tag_without_vxlan_zone(self):
        self.sdn(config(servers=("unifi", 20)))
        self.assertEqual(self.tags("vlan", "vxlan5;web", "bridge=servers"), "vxlan5;web;vlan20")

    def test_no_or_broken_sdn_changes_nothing(self):
        for cfg in ("", "{", "[]", "{}", '{"zones": {"ids": {}}, "vnets": {"ids": {"a": 1}}}'):
            self.sdn(cfg)
            self.assertEqual(Q.sdn_vnets(), {})
            self.assertEqual(self.tags("both", "vlan9", "bridge=servers"), "vlan9")


class TestColors(VnetCase):
    def test_name_like_its_vlan(self):
        vlan = Q.TAG_COLOR_RULES["vlan*"]
        with patch.object(Q, "TAG_VNET", "both"):
            for tag in ("servers", "natnet", "overlay", "vxlan11000"):
                self.assertEqual(Q.color_rule(tag), vlan, tag)
            with patch.dict(Q.TAG_COLOR_RULES, {"vlan20": "111111:FFFFFF"}):
                self.assertEqual(Q.color_rule("servers"), "111111:FFFFFF")
                self.assertEqual(Q.color_rule("iot"), vlan)
            with patch.dict(Q.TAG_COLOR_RULES, {"servers": "222222:FFFFFF"}):
                self.assertEqual(Q.color_rule("servers"), "222222:FFFFFF")
        self.assertIsNone(Q.color_rule("servers"))               # a manual tag by default


class TestHint(VnetCase):
    def hints(self, net, node="pve1"):
        g = Guest()
        g.node = node
        return [h[3] for h in Q.vnet_hints(g, {"net0": "virtio=AA," + net})]

    def test_only_exact_matches(self):
        self.sdn(config(servers=("unifi", 20), remote=("dc2", 20), else_=("other", 20),
                        overlay=("vx", 60)))
        self.assertEqual(self.hints("bridge=vmbr0,tag=20"), [["servers"]])
        self.assertEqual(self.hints("bridge=vmbr0,tag=20", "pve2"), [["remote", "servers"]])
        for net in ("bridge=vmbr0,tag=21", "bridge=vmbr2,tag=20", "bridge=vmbr0", "bridge=servers",
                    "bridge=vmbr0,tag=60", "bridge=vmbr0,tag=20,trunks=5;6"):
            self.assertEqual(self.hints(net), [], net)


class TestRun(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.addCleanup(self.c.close)
        os.makedirs(os.path.join(self.c.pve, "sdn"))
        self.c.write("sdn/.running-config", json.dumps(config(servers=("unifi", 20))))
        self.net("pve1/qemu-server/103", "bridge=vmbr0", "bridge=vmbr0,tag=20")
        self.net("pve1/lxc/300", "bridge=vmbr0", "bridge=servers")
        self.conf = os.path.join(self.c.dir, "vnet.conf")

    def net(self, guest, old, new):
        path = os.path.join(self.c.pve, "nodes", guest + ".conf")
        with open(path) as f:
            text = f.read()
        self.assertIn(old, text)
        with open(path, "w") as f:
            f.write(re.sub(re.escape(old) + r"\b", new, text))

    def qmlint(self, config_text, *args, **kw):
        with open(self.conf, "w") as f:
            f.write(config_text)
        p = run(self.c, "--config", self.conf, *args, **kw)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_fix_tags_vm_and_ct(self):
        self.qmlint("[tags]\nvnet = both\n", "--fix", "--only", "tag", "web01", "dns01",
                    input="yes\n")
        self.assertRegex(self.c.conf(103), r"(?m)^tags: \S*;vlan20$")
        self.assertRegex(self.c.conf(300), r"(?m)^tags: \S*;vlan20;servers$")

    def test_hint_and_switching_it_off(self):
        hint = "net0: VLAN 20 on vmbr0 is set by hand -> use VNet 'servers'"
        self.assertIn("~ " + hint, details(self.qmlint("", "-v"), 103))
        self.assertNotIn(hint, details(self.qmlint("", "-v"), 300))
        self.assertIn(hint, self.qmlint("", "show", "web01"))
        for off in ("[checks]\nvnet_hint = no\n", "[checks]\nignore = vnet\n"):
            self.assertNotIn(hint, self.qmlint(off, "-v"))

    def test_hint_accepted_for_one_guest(self):
        self.qmlint("", "accept", "web01", "vnet", input="\n")
        self.assertRegex(self.qmlint("", "accepted"), r"web01\s+vnet\s+net0")
        self.assertNotIn("~ net0", details(self.qmlint("", "-v"), 103))

    def test_show_names_the_network(self):
        self.assertIn("net0 virtio vmbr0 · VLAN 20\n", self.qmlint("", "show", "web01"))
        self.net("pve1/qemu-server/103", "bridge=vmbr0,tag=20", "bridge=servers")
        self.assertIn("net0 virtio servers · VNet, VLAN 20 in zone unifi\n",
                      self.qmlint("", "show", "web01"))
        self.assertIn("net0 eth0 servers · VNet, VLAN 20 in zone unifi\n",
                      self.qmlint("", "show", "dns01"))

    def test_vlan_no_alone_turns_everything_off(self):
        for text, want in (("vlan = no\n", ""), ("vlan = no\nvnet = name\n", "servers"),
                           ("vlan = no\nvnet = vlan\n", "vlan20")):
            out = self.qmlint("[tags]\n" + text, "--fix", "--only", "tag", "web01", "dns01",
                              input="no\n")
            self.assertEqual("".join(re.findall(r"debian12;(vlan20|servers)$", out, re.M)), want)

    def test_wrong_values_warn(self):
        with open(self.conf, "w") as f:
            f.write("[tags]\nvnet = maybe\n[checks]\nvnet_hint = perhaps\n")
        p = run(self.c, "--config", self.conf, "web01")
        self.assertIn("[tags] vnet must be one of: vlan, name, both, no", p.stderr)
        self.assertIn("[checks] vnet_hint must be yes/no", p.stderr)


if __name__ == "__main__":
    unittest.main()
