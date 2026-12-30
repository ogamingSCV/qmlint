"""[tags] snapshots = yes: auto-tagging tags guests with their number of snapshots."""

import re
import types
import unittest
from unittest.mock import patch

from helpers import load_qmlint, run
from test_autotag import AutotagCase, NO_LIMIT

Q = load_qmlint()
NET = "virtio=AA,bridge=vmbr0,tag=20"


class TestNormalize(unittest.TestCase):
    def setUp(self):
        for name, value in (("TAG_SNAPSHOTS", "yes"), ("sdn_vnets", lambda: {})):
            p = patch.object(Q, name, value)
            p.start()
            self.addCleanup(p.stop)

    def guest(self, *names):
        return types.SimpleNamespace(detected={"tag": "debian13", "label": "Debian 13"},
                                     node="pve01", snapshots=[{"name": n} for n in names])

    def auto(self, old, *names):
        g = self.guest(*names)
        new = Q.normalized_tags(g, {"tags": old, "net0": NET}, snap=Q.snap_tags(g))[0]
        self.assertEqual(Q.ordered_tags(new, g.detected), new)          # the order check agrees
        return ";".join(new)

    def test_right_after_the_vlans(self):
        self.assertEqual(self.auto("debian13;web;vlan20", "a", "b", "c"),
                         "debian13;web;vlan20;snap3")
        with patch.object(Q, "TAG_ORDER", ["vlan", "environment", "os", "runtime", "manual"]):
            self.assertEqual(self.auto("web", "a"), "vlan20;snap1;debian13;web")

    def test_number_follows_and_disappears(self):
        self.assertEqual(self.auto("debian13;vlan20;snap3", "a"), "debian13;vlan20;snap1")
        self.assertEqual(self.auto("debian13;vlan20;snap3"), "debian13;vlan20")
        self.assertEqual(self.auto("debian13;vlan20", "vzdump"), "debian13;vlan20")

    def test_only_snap_and_a_number_is_managed(self):
        self.assertEqual(self.auto("debian13;snapshot;snapserver;snap;vlan20", "a"),
                         "debian13;snapshot;snapserver;snap;vlan20;snap1")

    def test_remove_and_no(self):
        with patch.object(Q, "TAG_SNAPSHOTS", "remove"):
            self.assertEqual(self.auto("debian13;vlan20;snap3", "a"), "debian13;vlan20")
        with patch.object(Q, "TAG_SNAPSHOTS", "no"):
            self.assertEqual(self.auto("debian13;snap3;vlan20", "a"), "debian13;snap3;vlan20")
            self.assertIsNone(Q.color_rule("snap3"))

    def test_no_finding_for_a_missing_or_wrong_number(self):
        for tags in ("debian13;vlan20", "debian13;vlan20;snap7"):
            self.assertEqual(Q.normalized_tags(self.guest("a"), {"tags": tags, "net0": NET}),
                             (tags.split(";"), None))

    def test_color(self):
        self.assertEqual(Q.color_rule("snap12"), "F59E0B:111827")
        self.assertIsNone(Q.color_rule("snapserver"))
        with patch.dict(Q.TAG_COLOR_RULES, {"snap*": "111111:FFFFFF"}):
            self.assertEqual(Q.color_rule("snap12"), "111111:FFFFFF")

    def test_does_not_count_for_the_limit(self):
        work = [(1, "web;snap1", "web;snap2"), (2, None, "snap1"), (3, "web;snap1", "db")]
        self.assertEqual(Q.autotag_counted(work), work[2:])


class TestCluster(AutotagCase):
    def tags(self, vmid):
        m = re.search(r"(?m)^tags: (.*)$", self.c.conf(vmid).split("\n[")[0])
        return m.group(1).split(";") if m else []

    def auto(self, mode):
        self.config("snapshots = %s\nautotag_max_guests = 1\nautotag_max_percent = 1\n" % mode)
        self.on()
        self.qmlint("autotag", "run", "--_timer")
        self.assertIsNone(self.state()["blocked"])

    def test_yes_remove_no(self):
        self.config(NO_LIMIT)
        self.qmlint("autotag", "run")
        before = self.tags(104)
        self.auto("yes")
        self.assertEqual(self.tags(104), before + ["snap3"])
        self.assertFalse([t for t in self.tags(103) if t.startswith("snap")])
        self.auto("remove")
        self.assertEqual(self.tags(104), before)

    def test_fix_does_not_write_it(self):
        self.config("snapshots = yes\n")
        run(self.c, "--fix", "--only", "tag", "--config", self.conf, input="yes\n")
        self.assertNotIn("snap3", self.tags(104))

    def test_bad_value(self):
        self.config("snapshots = maybe\n")
        p = run(self.c, "autotag", "--config", self.conf)
        self.assertIn("[tags] snapshots must be one of: yes, no, remove", p.stderr + p.stdout)


if __name__ == "__main__":
    unittest.main()
