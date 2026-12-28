"""qmlint config / config migrate, and the offer after an update."""

import os
import re
import stat
import sys
import unittest
from unittest.mock import patch

from helpers import LAUNCH, QMLINT, load_qmlint, run, run_pty, screen
from fixture import Cluster
from test_update import UpdateCase as _UpdateCase

Q = load_qmlint()

# As written by 1.17: no vnet options, 'sorting' explained without 'auto'
OLD = """\
# my cluster
[update]
#enabled = yes
proxy = http://proxy:3128  # ask Bob

[collect]
ssh = no

[storage]
# the big one
san01 = ssd
my san = hdd

[tags]
# Independent guest tag sorting: prompt (default), on, or off.
sorting = auto
#vlan = yes
sortin = off

[tag_colors]
vlan* = 111111:FFFFFF
special = 222222:FFFFFF

[node:pve01]
local-zfs = ssd
update.proxy = http://other:3128
update.prox = x
"""


def settings(text):
    cp = Q._cfgparser()
    cp.read_string(text)
    return dict((s, dict(cp[s])) for s in cp.sections() if cp[s])


class TestRebuild(unittest.TestCase):
    def test_settings_stay_everything_else_is_the_template(self):
        new = Q.rebuild_config(OLD, Q.CONFIG_TEMPLATE)
        self.assertEqual(settings(new), settings(OLD))
        self.assertNotIn("prompt (default), on, or off.", new)
        self.assertNotIn("Bob", new)
        lines = new.splitlines()
        # a setting replaces its template line, right below its explanation
        at = lines.index("sorting = auto")
        self.assertIn("order only: tags are never added", lines[at - 1])
        self.assertNotIn("#sorting = prompt", lines)
        self.assertEqual(lines[lines.index("ssh = no") + 1][:20], "# How to find Docker")
        # own keys: after the examples of their section; [node:...] after the example at the end
        at = lines.index("#nas-backup = hdd")
        self.assertEqual(lines[at - 1:at + 2], ["san01 = ssd", "#nas-backup = hdd", "my san = hdd"])
        self.assertGreater(lines.index("[node:pve01]"), lines.index("#[node:pve01]"))
        for line in Q.CONFIG_TEMPLATE.splitlines():
            if line.startswith("# ") or line.startswith("["):
                self.assertIn(line, lines)

    def test_stable_and_complete(self):
        new = Q.rebuild_config(OLD, Q.CONFIG_TEMPLATE)
        self.assertEqual(Q.rebuild_config(new, Q.CONFIG_TEMPLATE), new)
        st = Q.config_status(new, Q.CONFIG_TEMPLATE)
        self.assertEqual((st["new"], st["changed"], st["colors"]), ([], [], 0))

    def test_every_option_active(self):
        old = re.sub(r"(?m)^#([^#;\s\[][^=\n]*?)\s*=", r"\1 =", Q.CONFIG_TEMPLATE)
        old = old.replace("#[node:pve01]", "[node:pve01]")
        self.assertEqual(settings(Q.rebuild_config(old, Q.CONFIG_TEMPLATE)), settings(old))

    def test_multi_line_value(self):
        old = "[tags]\nprod = live,\n   prod,\n   prd\n"
        self.assertEqual(settings(Q.rebuild_config(old, Q.CONFIG_TEMPLATE)), settings(old))

    def test_refused(self):
        for bad in ("[DEFAULT]\nx = 1\n[tags]\n", "[tags]\nprod = a\nprod = b\n", "nonsense"):
            with self.assertRaises(Q.CONFIG_ERRORS):
                Q.rebuild_config(bad, Q.CONFIG_TEMPLATE)

    def test_status(self):
        st = Q.config_status(OLD, Q.CONFIG_TEMPLATE)
        new = [(s, k) for s, k, _, _ in st["new"]]
        self.assertIn(("tags", "vnet"), new)
        self.assertIn(("checks", "vnet_hint"), new)
        self.assertNotIn(("tags", "sorting"), new)
        self.assertFalse([x for x in new if x[0] == "storage"])         # only examples there
        self.assertIn("[tags] sorting", st["changed"])
        text = dict(((s, k), t) for s, k, t, _ in st["new"])
        self.assertIn("# Network tags.", text["tags", "vnet"][0])     # explained with 'vlan'
        self.assertEqual(text["snapshots", "max_days"], [])           # just above: warn_days
        self.assertEqual(st["unknown"], [("tags", "sortin", "sorting"),
                                         ("node:pve01", "update.prox", "proxy")])


class TestCommand(unittest.TestCase):
    def setUp(self):
        self.c = Cluster(single=True)
        self.addCleanup(self.c.close)
        self.path = os.path.join(self.c.pve, "qmlint", "qmlint.conf")
        os.makedirs(os.path.dirname(self.path))
        self.write(OLD)

    def write(self, text):
        with open(self.path, "w") as f:
            f.write(text)

    def read(self, suffix=""):
        with open(self.path + suffix) as f:
            return f.read()

    def pty(self, *answers):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never",
                        "config", "migrate"], self.c.env(), list(answers), timeout=30)

    def test_show_changes_nothing(self):
        p = run(self.c, "config")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.read(), OLD)
        for text in ("[tags] sorting = auto", "[storage] san01 = ssd", "[tags] vnet = vlan",
                     "only VLANs set on the NIC", "Changed explanations", "[tags] sorting",
                     "[tags] sortin: qmlint does not know this option, it has no effect - did you "
                     "mean sorting?", "qmlint config migrate"):
            self.assertIn(text, p.stdout)

    def test_prompt(self):
        self.assertIn("Not changed", self.pty(("ot now:", "n")))
        self.assertEqual(self.read(), OLD)
        out = self.pty(("ot now:", "d"), ("ot now:", "y"))
        self.assertIn("+#vnet = vlan", out)
        self.assertRegex(out, r"--- now\n\+\+\+ new\n@@ [^\n]+ @@\n[^\n]")     # no blank lines
        self.assertIn("-# the big one", out)
        self.assertIn("Comments you wrote yourself may be removed", out)
        self.assertEqual(settings(self.read()), settings(OLD))
        self.assertIn("#vnet = vlan", self.read())
        self.assertEqual(self.read(".old"), OLD)
        self.assertIn("✓ The config has all options", self.pty())

    def test_without_terminal(self):
        p = run(self.c, "config", "migrate")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.read(), OLD)
        os.chmod(self.path, 0o600)
        p = run(self.c, "config", "migrate", "--yes")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(settings(self.read()), settings(OLD))
        for suffix in ("", ".old"):
            self.assertEqual(stat.S_IMODE(os.stat(self.path + suffix).st_mode), 0o600)

    def test_newer_config_is_left_alone(self):
        text = "# Explanations of qmlint 99.0.0. x\n" + OLD
        self.write(text)
        p = run(self.c, "config", "migrate", "--yes")
        self.assertEqual(p.returncode, 1)
        self.assertIn("written for qmlint 99.0.0", p.stdout)
        self.assertEqual(self.read(), text)

    def test_no_config_and_wrong_argument(self):
        os.unlink(self.path)
        self.assertIn("No config yet", run(self.c, "config").stdout)
        self.assertFalse(os.path.exists(self.path))
        self.assertIn("Created", run(self.c, "config", "migrate").stdout)
        self.assertEqual(settings(self.read()), {})
        self.assertIn("Usage: qmlint config", run(self.c, "config", "foo").stderr)

    def test_edited_meanwhile(self):
        before, content = Q.read_config_snapshot(self.path)
        self.write(OLD + "#edit\n")
        with patch("builtins.print"), self.assertRaises(ValueError):
            Q.migrate_config_texts(self.path, before, content, ask=False)
        self.assertEqual(self.read(), OLD + "#edit\n")


class TestAfterUpdate(_UpdateCase):
    def setUp(self):
        super().setUp()
        self.conf = os.path.join(self.tmp, "q.conf")
        self.old = OLD.replace("proxy = http://proxy:3128  # ask Bob", "enabled = yes  # ask Bob")
        self.assertNotIn("proxy:3128", self.old)           # the update must reach the test server
        with open(self.conf, "w") as f:
            f.write(self.old)

    def read(self):
        with open(self.conf) as f:
            return f.read()

    def update(self, args, *answers):
        return run_pty([sys.executable, self.inst, "--color", "never", "--config", self.conf]
                       + args, self.c.env(QMLINT_RELEASE_BASE=self.url), list(answers))

    def test_explicit_update_offers_the_config(self):
        self.release("9.9.0")
        out = self.update(["--update"], ("Update now?", "y"), ("ot now:", "y"))
        self.assertIn("qmlint 9.9.0 has something new for", out)
        self.assertIn("[tags] vnet = vlan", out)
        self.assertEqual(settings(self.read()), settings(self.old))
        self.assertIn("# Explanations of qmlint 9.9.0.", self.read())

    def test_restart_during_a_run_offers_the_config(self):
        self.release("9.9.0")
        out = screen(self.update(["dc1"], ("Update now (restarts", "y"), ("ot now:", "n")))
        self.assertIn("qmlint 9.9.0 has something new for", out)
        self.assertIn("101  dc1", out)
        self.assertEqual(self.read(), self.old)

    def test_without_terminal_only_comments_are_added(self):
        self.release("9.9.0")
        p = self.q("--update", "--yes", "--config", self.conf)
        self.assertEqual(self.installed(), "9.9.0", p.stdout + p.stderr)
        self.assertIn("✓ Expanded config", p.stdout)
        self.assertIn("# ask Bob", self.read())
        self.assertIn("#vnet = vlan", self.read())
        self.assertEqual(settings(self.read()), settings(self.old))

    def test_failed_signature_does_not_touch_the_config(self):
        self.release("9.9.0", tamper=True)
        self.q("--update", "--yes", "--config", self.conf)
        self.assertEqual(self.read(), self.old)


if __name__ == "__main__":
    unittest.main()
