"""[tags] sorting = auto: existing guest tags are put into order at the end of a full run."""

import io
import json
import os
import re
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from fixture import Cluster
from helpers import load_qmlint, run, run_pty, LAUNCH, QMLINT

Q = load_qmlint()


class TestOrderedTags(unittest.TestCase):
    def test_order_only(self):
        tags = "vlan40;web;docker;debian12;vlan7;prod;mail;ansible".split(";")
        self.assertEqual(Q.ordered_tags(tags),
                         "prod;debian12;docker;web;mail;ansible;vlan7;vlan40".split(";"))

    def test_same_tags_same_spelling(self):
        tags = ["VLAN20", "vlan020", "Prod", "x", "x"]
        self.assertEqual(sorted(Q.ordered_tags(tags)), sorted(tags))

    def test_agrees_with_the_check(self):
        """What auto writes must not be reported as a wrong order on the next run."""
        class G(object):
            detected, docker, podman = None, None, None
        for tags in (["web", "podman", "vlan9", "rhel9.4", "docker", "test"], ["b", "a"], []):
            new = Q.ordered_tags(tags)
            self.assertEqual(Q.normalized_tags(G(), {"tags": ";".join(new)}), (new, None))


class SortCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.conf = os.path.join(self.c.dir, "sort.conf")
        self.mode("auto")

    def tearDown(self):
        self.c.close()

    def mode(self, value):
        with open(self.conf, "w") as f:
            f.write("[tags]\nsorting = %s\n" % value)

    def qmlint(self, *args, **kw):
        p = run(self.c, "--config", self.conf, *args, **kw)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout[-800:])
        return p.stdout

    def writes(self):
        return [c for c in self.c.calls() if c["method"] == "set" and "tags" in c["params"]]

    def tags(self, vmid):
        return re.search(r"^tags: (.*)$", self.c.conf(vmid).split("\n[")[0], re.M).group(1)

    def retag(self, vmid, kind, tags):
        path = os.path.join(self.c.pve, "nodes", "pve1", kind, "%d.conf" % vmid)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(re.sub(r"^tags: .*$", "tags: " + tags, text, count=1, flags=re.M))


class TestSortAuto(SortCase):
    def test_sorts_without_asking_or_changing_tags(self):
        out = self.qmlint()                                   # no terminal, no --fix
        self.assertIn("✓ Tag order synchronized (", out)
        self.assertEqual(self.tags(103), "debian11;web")     # order only: not debian12
        for call in self.writes():
            self.assertEqual(list(call["params"]), ["tags"])
        self.assertIn("(sort)", run(self.c, "log").stdout)
        n = len(self.writes())
        self.assertNotIn("synchronized", self.qmlint())        # second run: nothing to do
        self.assertEqual(len(self.writes()), n)

    def test_only_full_runs_and_only_auto(self):
        self.qmlint("web01")
        self.qmlint("--vm")
        self.qmlint("--fix", "--only", "cdrom", input="no\n")
        for mode in ("on", "prompt", "off"):
            self.mode(mode)
            self.qmlint()
        self.assertEqual(self.writes(), [])

    def test_locked_and_accepted_left_alone(self):
        self.retag(109, "qemu-server", "test;kiosk;win11")      # has a lock
        self.retag(300, "lxc", "dns;debian12")
        p = run(self.c, "accept", "dns01", "tag", "--config", self.conf, input="\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.qmlint()
        self.assertEqual(self.tags(109), "test;kiosk;win11")
        self.assertEqual(self.tags(300), "dns;debian12")

    def test_after_fix_undo_last_reverts_the_fix(self):
        out = self.qmlint("--fix", "--only", "onboot,tag", input="onboot\n")
        self.assertIn("Tag order synchronized", out)
        p = run(self.c, "undo", "last", input="yes\n")
        self.assertIn("onboot", p.stdout)
        self.assertNotIn("tags  ", p.stdout)

    def test_enables_config_ordering_first(self):
        self.c.write("datacenter.cfg", "tag-style: shape=full\n")
        self.c.write(".members", json.dumps({
            "nodename": "pve1", "cluster": {"quorate": 1, "nodes": 2},
            "nodelist": {"pve1": {"id": 1, "online": 1, "ip": "10.0.0.1"},
                         "pve2": {"id": 2, "online": 1, "ip": "10.0.0.2"}}}))
        self.c.patch_state(lambda st: st["api"].update({
            "/cluster/options": {"tag-style": {"shape": "full"}},
            "/nodes": [{"node": n, "status": "online"} for n in ("pve1", "pve2")]}))
        out = self.qmlint()
        with open(os.path.join(self.c.pve, "datacenter.cfg")) as f:
            self.assertIn("ordering=config", f.read())
        self.assertIn("✓ Datacenter tag ordering set to configuration", out)
        self.assertEqual(self.tags(103), "debian11;web")
        with open(self.conf) as f:
            self.assertEqual(f.read(), "[tags]\nsorting = auto\n")

    def test_prompt_a_saves_auto_and_sorts(self):
        self.mode("prompt")
        self.c.write(".members", json.dumps({
            "nodename": "pve1", "cluster": {"quorate": 1, "nodes": 2},
            "nodelist": {"pve1": {"online": 1}, "pve2": {"online": 1}}}))
        self.c.write("datacenter.cfg", "tag-style: shape=full\n")
        self.c.patch_state(lambda st: st["api"].update({
            "/cluster/options": {"tag-style": {"shape": "full"}},
            "/nodes": [{"node": n, "status": "online"} for n in ("pve1", "pve2")]}))
        text = run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never",
                        "--config", self.conf], self.c.env(),
                       [("Enable sorting?", "a"), ("Apply tag style?", "n")], timeout=20)
        self.assertIn("Tag order synchronized", text)
        self.assertEqual(self.tags(103), "debian11;web")
        with open(self.conf) as f:
            self.assertIn("sorting = auto", f.read())

    def test_edit_in_between_is_not_overwritten(self):
        g = Q.VM({"vmid": 1, "node": "pve1"})
        g.cur, g.nxt = {"tags": "web;prod"}, {"tags": "web;prod"}
        later = Q.VM({"vmid": 1, "node": "pve1"})
        later.cur, later.nxt = {"tags": "web;prod;new"}, {"tags": "web;prod;new"}
        with patch.object(Q._Guests, "get", side_effect=[g, later]), \
                patch.object(Q, "pvesh") as api, patch.object(Q, "ChangeLog"), \
                redirect_stdout(io.StringIO()) as out:
            Q.apply_tag_order([g])
        api.assert_not_called()
        self.assertIn("changed meanwhile", out.getvalue())

    def test_failed_write_reported(self):
        self.c.patch_state(lambda st: st.__setitem__("fail_tags", 103))
        out = self.qmlint()
        self.assertIn("tags not sorted", out)
        self.assertEqual(self.tags(103), "web;debian11")


if __name__ == "__main__":
    unittest.main()
