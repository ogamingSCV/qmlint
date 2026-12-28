"""Cluster-wide config: qmlint --init for all nodes, [node:<name>] sections, moving a local
/etc/qmlint.conf into /etc/pve/qmlint/qmlint.conf."""

import configparser
import os
import tempfile
import unittest

from fixture import Cluster
from helpers import details, row, run, run_pty

# order of the --init questions in the test cluster ('local' holds no images)
ROWS = ["ceph", "hddpool@pve1", "hddpool@pve2", "local-lvm@pve1", "local-lvm@pve2",
        "local-zfs@pve1", "local-zfs@pve2", "nas", "san01"]


def answers(**kw):
    """One line per row: Enter unless given, e.g. answers(nas="s")."""
    return "".join(kw.get(r.replace("@", "_").replace("-", "_"), "") + "\n" for r in ROWS)


def parse(path):
    cp = configparser.ConfigParser(interpolation=None, delimiters=("=",),
                                   inline_comment_prefixes=("#",))
    cp.optionxform = str
    cp.read(path)
    return cp


class InitCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.cluster_conf = os.path.join(self.c.pve, "qmlint", "qmlint.conf")
        self.local_conf = os.path.join(self.c.dir, "etc-qmlint.conf")
        self.env = {"QMLINT_LOCAL_CONF": self.local_conf}

    def tearDown(self):
        self.c.close()

    def init(self, text, *args):
        return run(self.c, "--init", *args, input=text, env=self.env)


class TestInit(InitCase):
    def test_lists_all_nodes_shared_once(self):
        p = self.init(answers())
        self.assertEqual(p.returncode, 0, p.stderr)
        for r in ROWS:
            self.assertRegex(p.stdout, r"\n  %s\s" % r)
        self.assertRegex(p.stdout, r"ceph\s+rbd\s+shared\s+detected: ssd \(Ceph OSD classes\)")
        self.assertRegex(p.stdout, r"local-zfs@pve2\s+zfspool\s+detected: ssd \(zpool rpool\)")
        self.assertEqual(p.stdout.count("unknown"), 2)                  # nas, san01
        self.assertIn("Created %s - no storage settings needed" % self.cluster_conf, p.stdout)
        self.assertTrue(os.path.exists(self.cluster_conf))              # default: /etc/pve

    def test_shared_to_storage_local_to_node_sections(self):
        self.init(answers(local_zfs_pve2="h", nas="s", san01="h"))
        cp = parse(self.cluster_conf)
        self.assertEqual(dict(cp["storage"]), {"nas": "ssd", "san01": "hdd"})
        self.assertEqual(dict(cp["node:pve2"]), {"local-zfs": "hdd"})
        self.assertFalse(cp.has_section("node:pve1"))                   # nothing differs
        with open(self.cluster_conf) as f:
            text = f.read()
        self.assertIn("# Storage media for shared storages", text)    # comments kept
        self.assertIn("[checks]", text)

    def test_rerun_keeps_resets_and_keeps_node_settings(self):
        self.init(answers(local_zfs_pve2="h", nas="s", san01="h"))
        with open(self.cluster_conf, "a") as f:
            f.write("update.proxy = http://p2:3128\n")                  # into [node:pve2]
        p = self.init(answers(nas="a"))
        self.assertIn("Updated", p.stdout)
        cp = parse(self.cluster_conf)
        self.assertEqual(dict(cp["storage"]), {"san01": "hdd"})
        self.assertEqual(dict(cp["node:pve2"]), {"local-zfs": "hdd",
                                                 "update.proxy": "http://p2:3128"})

    def test_missing_only_asks_unknown(self):
        p = self.init("s\nh\n", "--missing")
        self.assertEqual(p.stdout.count("Enter=skip"), 2)
        self.assertNotIn("detected:", p.stdout)
        self.assertEqual(dict(parse(self.cluster_conf)["storage"]), {"nas": "ssd", "san01": "hdd"})
        p = self.init("", "--missing")
        self.assertIn("Nothing to configure", p.stdout)
        self.assertNotIn("Updated", p.stdout)

    def test_explicit_config_file(self):
        conf = os.path.join(tempfile.mkdtemp(), "q.conf")
        self.init(answers(nas="s"), "--config", conf)
        self.assertEqual(dict(parse(conf)["storage"]), {"nas": "ssd"})
        self.assertFalse(os.path.exists(self.cluster_conf))


class TestNodeSections(InitCase):
    def write(self, text):
        os.makedirs(os.path.dirname(self.cluster_conf), exist_ok=True)
        with open(self.cluster_conf, "w") as f:
            f.write(text)

    def test_node_media_beats_storage(self):
        self.write("[storage]\nhddpool = hdd\n\n[node:pve1]\nhddpool = ssd\n")
        out = run(self.c, "-v", "web01").stdout
        self.assertNotIn("should be removed", out)                      # scsi1 on hddpool
        self.assertIn("hddpool@pve1         ssd    config", out)

    def test_node_setting_only_on_that_node(self):
        self.write("[node:pve1]\nchecks.ignore = ksm\n\n[node:pve2]\nchecks.ignore = backup\n")
        d = details(run(self.c, "-v").stdout, 108)
        self.assertNotIn("KSM disabled", d)                             # pve1 = this node
        self.assertIn("not included in any enabled backup job", d)      # pve2 not applied

    def test_bad_node_lines_warned(self):
        self.write("[node:pve1]\nlocal-zfs = fast\nstorage.x = ssd\n")
        err = run(self.c).stderr
        self.assertIn("[node:pve1] local-zfs: use ssd or hdd", err)
        self.assertIn("[node:pve1] storage.x: not a node setting", err)


class TestMigration(InitCase):
    LOCAL = ("[update]\nproxy = http://local:3128\n\n[storage]\nsan01 = ssd\nlocal-zfs = hdd\n"
             "\n[display]\nname_width = 30\n")

    def setUp(self):
        InitCase.setUp(self)
        with open(self.local_conf, "w") as f:
            f.write(self.LOCAL)

    def test_init_moves_local_config(self):
        os.makedirs(os.path.dirname(self.cluster_conf))
        with open(self.cluster_conf, "w") as f:
            f.write("[update]\nproxy = http://cluster:3128\n\n[storage]\nsan01 = hdd\n")
        p = self.init("\n" + "\n", "--missing")                          # Y, then nas: skip
        self.assertIn("Settings are cluster-wide now", p.stdout)
        self.assertRegex(p.stdout, r"\[node:pve1\]\s+local-zfs = hdd\s+\(local storage of pve1\)")
        self.assertRegex(p.stdout, r"\[node:pve1\]\s+update\.proxy = http://local:3128\s+"
                                   r"\(differs from the cluster value")
        self.assertRegex(p.stdout, r"\[storage\] san01\s+local 'ssd', cluster 'hdd' - "
                                   r"cluster value kept")
        cp = parse(self.cluster_conf)
        self.assertEqual(cp["update"]["proxy"], "http://cluster:3128")
        self.assertEqual(dict(cp["node:pve1"]), {"local-zfs": "hdd",
                                                 "update.proxy": "http://local:3128"})
        self.assertEqual(cp["display"]["name_width"], "30")
        self.assertEqual(cp["storage"]["san01"], "hdd")
        self.assertFalse(os.path.exists(self.local_conf))
        self.assertTrue(os.path.exists(self.local_conf + ".migrated"))

    def test_decline_keeps_local(self):
        p = self.init("n\n\n\n", "--missing")
        self.assertIn("Not moved - asked again next time.", p.stdout)
        self.assertTrue(os.path.exists(self.local_conf))

    def test_non_interactive_never_writes(self):
        p = run(self.c, "web01", env=self.env)
        self.assertIn("run qmlint once interactively to move", p.stderr)
        self.assertTrue(os.path.exists(self.local_conf))
        self.assertFalse(os.path.exists(self.cluster_conf))
        self.assertRegex(row(p.stdout, 103), r"web01")                  # local file used
        p = run(self.c, "-v", "web01", env=self.env)
        self.assertIn("local-zfs@pve1       hdd    config", p.stdout)

    def test_interactive_run_prompts(self):
        import sys
        from helpers import LAUNCH, QMLINT
        out = run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never",
                       "web01"], self.c.env(**self.env), [("[Y/n]", "y")])
        self.assertIn("Move it now? [Y/n]", out)
        self.assertIn("Moved to %s (4 setting(s))" % self.cluster_conf, out)
        self.assertIn("103  web01", out)


if __name__ == "__main__":
    unittest.main()
