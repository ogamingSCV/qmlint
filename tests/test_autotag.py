"""qmlint autotag: guest tags and tag colors in the background."""

import json
import os
import re
import sys
import time
import types
import unittest
from unittest.mock import patch

from fixture import Cluster
from helpers import LAUNCH, QMLINT, load_qmlint, run, run_pty

Q = load_qmlint()
NO_LIMIT = "autotag_max_guests = 0\nautotag_max_percent = 0\n"
NEVER = "autotag_max_guests = 1\nautotag_max_percent = 1\n"


class TestLimit(unittest.TestCase):
    def blocked(self, count, total, guests=10, percent=25):
        with patch.dict(Q.AUTOTAG_CFG, max_guests=guests, max_percent=percent):
            return Q.autotag_blocked(count, total)

    def test_both_values_must_be_exceeded(self):
        self.assertTrue(self.blocked(12, 41))
        self.assertFalse(self.blocked(10, 20))               # 50 %, but only 10 guests
        self.assertFalse(self.blocked(25, 100))              # exactly 25 %
        self.assertTrue(self.blocked(26, 100))
        self.assertFalse(self.blocked(0, 0))

    def test_zero_ignores_a_value(self):
        self.assertTrue(self.blocked(3, 4, guests=0))
        self.assertTrue(self.blocked(11, 1000, percent=0))
        self.assertFalse(self.blocked(10, 10, percent=0))
        self.assertFalse(self.blocked(500, 500, guests=0, percent=0))

    def test_diff(self):
        self.assertEqual(Q._tag_diff("rhel9.9;web", "rhel9.10;web"), "rhel9.9 → rhel9.10")
        self.assertEqual(Q._tag_diff(None, "vlan20"), "+ vlan20")
        self.assertEqual(Q._tag_diff("a;vlan20", "a"), "- vlan20")
        self.assertEqual(Q._tag_diff("a;b", "b;a"), "order only")

    def test_block_text(self):
        t = time.mktime((2026, 12, 29, 13, 30, 0, 0, 0, -1))
        st = {"last": t + 5400, "blocked": {"since": t, "count": 12, "total": 41, "common_count": 9,
                                            "common": "rhel9.9 → rhel9.10"}}
        self.assertEqual("\n".join(Q.autotag_block_text(st)), """\
! Auto-tagging is blocked since 2026-12-29 13:30 (last try: 15:00)
  It would change the tags of 12 of 41 guests (29 %), allowed are 10 guests or 25 %.
  Nothing was changed. Most common: rhel9.9 → rhel9.10 (9 guests)
  Check and apply:  qmlint --fix --only tag
  Auto-tagging then continues by itself.""")
        self.assertEqual(Q.autotag_block_text(st, short=True), [
            "! Auto-tagging is blocked since 2026-12-29 13:30 (12 of 41 guests) - see "
            "'qmlint autotag status'"])


class TestTurn(unittest.TestCase):
    """The timer runs on every node, one of them works."""

    def turn(self, me, last, online, nodes=("pve1", "pve2"), enabled=True):
        st = {"enabled": enabled, "nodes": list(nodes), "last": last, "since": 0}
        with patch.object(Q, "local_node", lambda: me), \
                patch.object(Q, "online_nodes", lambda: online):
            return Q._autotag_turn(st, 100000)

    def test_turn(self):
        up, half = {"pve1": True, "pve2": True}, {"pve1": False, "pve2": True}
        due = 100000 - 1800
        self.assertTrue(self.turn("pve1", due, up))
        self.assertFalse(self.turn("pve2", due, up))
        self.assertTrue(self.turn("pve2", due, half))        # first online node
        self.assertFalse(self.turn("pve1", 100000 - 60, up))  # just done
        self.assertTrue(self.turn("pve2", 100000 - 4000, up))  # pve1 is up but does not run it
        self.assertFalse(self.turn("pve1", due, up, enabled=False))


class AutotagCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.addCleanup(self.c.close)
        self.c.write(".members", json.dumps({
            "nodename": "pve1", "version": 1, "cluster": {"nodes": 2, "quorate": 1},
            "nodelist": dict((n, {"id": i, "online": 1, "ip": "10.0.0.%d" % i})
                             for i, n in ((1, "pve1"), (2, "pve2")))}))
        self.conf = os.path.join(self.c.dir, "autotag.conf")
        self.config(NO_LIMIT)
        self.state_file = os.path.join(self.c.pve, "qmlint", "autotag")

    def config(self, text, more="[tag_colors]\nmode = off\n"):
        with open(self.conf, "w") as f:
            f.write("[tags]\nsorting = off\n" + text + more)

    def qmlint(self, *args, **kw):
        p = run(self.c, *(args + ("--config", self.conf)), **kw)
        self.assertEqual(p.returncode, kw.get("code", 0), p.stderr + p.stdout[-1500:])
        return p.stdout

    def state(self, **change):
        try:
            with open(self.state_file) as f:
                st = json.load(f)
        except OSError:
            st = {}
        if change:
            st.update(change)
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            with open(self.state_file, "w") as f:
                json.dump(st, f)
        return st

    def on(self, **change):
        now = int(time.time())
        self.state(**dict({"enabled": True, "nodes": ["pve1", "pve2"], "since": now - 7200,
                           "last": now - 1800}, **change))

    def writes(self):
        return [c for c in self.c.calls() if c["method"] in ("set", "create")]

    def units(self, node="pve1"):
        d = os.path.join(self.c.dir, "systemd" if node == "pve1" else "systemd-" + node)
        return sorted(n for n in os.listdir(d) if "autotag" in n)


class TestRun(AutotagCase):
    def test_only_tags_are_written_and_logged(self):
        before = self.c.conf(103)
        out = self.qmlint("autotag", "run")
        self.assertRegex(out, r"103 \S+: tags: ")
        self.assertTrue(self.writes())
        for call in self.writes():
            self.assertEqual(list(call["params"]), ["tags"], call)
        strip = lambda t: re.sub(r"(?m)^tags: .*\n", "", t.split("\n[")[0])
        self.assertEqual(strip(before), strip(self.c.conf(103)))
        self.assertIn("(autotag)", self.qmlint("log"))
        count = len(self.writes())
        self.assertIn("All tags are correct", self.qmlint("autotag", "run"))
        self.assertEqual(len(self.writes()), count)

    def test_environment_and_own_tags_stay(self):
        old = {}
        for vmid in (101, 102, 103):
            m = re.search(r"(?m)^tags: (.*)$", self.c.conf(vmid).split("\n[")[0])
            old[vmid] = Q.parse_tags(m.group(1)) if m else []
        self.qmlint("autotag", "run")
        for vmid, tags in old.items():
            m = re.search(r"(?m)^tags: (.*)$", self.c.conf(vmid).split("\n[")[0])
            new = Q.parse_tags(m.group(1)) if m else []
            for t in tags:
                if t.lower() in Q.PROD_TAGS | Q.NONPROD_TAGS or t == "web":
                    self.assertIn(t, new)
            self.assertEqual([t for t in new if t.lower() in Q.PROD_TAGS | Q.NONPROD_TAGS],
                             [t for t in tags if t.lower() in Q.PROD_TAGS | Q.NONPROD_TAGS])

    def test_accepted_and_locked_are_left_alone(self):
        self.qmlint("accept", "103", "tag", "--reason", "mine")
        self.qmlint("autotag", "run")
        self.assertFalse([c for c in self.writes() if "/103/" in c["path"]])
        for call in self.writes():
            vmid = int(call["path"].split("/")[-2])
            self.assertNotRegex(self.c.conf(vmid).split("\n[")[0], r"(?m)^lock:")

    def test_undo_by_run_but_not_by_last(self):
        before = self.c.conf(103)
        self.qmlint("autotag", "run")
        self.assertNotEqual(self.c.conf(103), before)
        p = run(self.c, "undo", "last", "--config", self.conf, input="yes\n")
        self.assertIn("Nothing to undo", p.stdout + p.stderr)
        run_id = re.search(r"(?m)^\s+(\S+)\s.* autotag ", self.qmlint("undo")).group(1)
        self.on()
        out = self.qmlint("undo", run_id, input="yes\n")
        self.assertIn("Auto-tagging would set these tags again", out)
        tags = lambda t: re.search(r"(?m)^tags: .*$", t).group(0)
        self.assertEqual(tags(self.c.conf(103)), tags(before))

    def test_ignored_check(self):
        self.config(NO_LIMIT, "[checks]\nignore = tag\n")
        self.assertIn("is ignored in the config", self.qmlint("autotag", "run", code=1))
        self.assertEqual(self.writes(), [])

    def test_colors_follow_without_asking(self):
        self.config(NO_LIMIT, "")
        self.c.write("datacenter.cfg", "tag-style: shape=full\n")
        self.c.patch_state(lambda st: st["api"].update({
            "/cluster/options": {"tag-style": {"shape": "full"}},
            "/nodes": [{"node": n, "status": "online"} for n in ("pve1", "pve2")]}))
        self.on()
        self.assertIn("Tag colors synchronized", self.qmlint("autotag", "run", "--_timer"))
        self.assertTrue([c for c in self.writes() if c["path"] == "/cluster/options"])
        with open(os.path.join(self.c.pve, "datacenter.cfg")) as f:
            colors = f.read()
        self.assertIn("win2k19:", colors)                    # just set in this run
        self.assertNotIn("win2k22:", colors)                 # no longer used by any guest
        self.on()
        self.assertEqual(self.qmlint("autotag", "run", "--_timer"), "")

    def test_timer_run(self):
        self.assertEqual(self.qmlint("autotag", "run", "--_timer"), "")      # not enabled
        self.assertEqual(self.writes(), [])
        self.on(last=int(time.time()) - 60)
        self.assertEqual(self.qmlint("autotag", "run", "--_timer"), "")      # just done
        self.assertEqual(self.writes(), [])
        self.on()
        self.assertIn("103 ", self.qmlint("autotag", "run", "--_timer"))
        self.assertEqual(self.state()["changed"], len(self.writes()))
        self.on()
        self.assertEqual(self.qmlint("autotag", "run", "--_timer"), "")      # nothing to do

    def test_write_error_is_kept(self):
        g = types.SimpleNamespace(vmid=1, name="a", short="a", exempt=False)
        saved = []
        with patch.object(Q, "read_autotag", lambda: {"enabled": True}), \
                patch.object(Q, "write_autotag", saved.append), \
                patch.object(Q, "ClusterLock"), patch.object(Q, "TAG_COLOR_MODE", "off"), \
                patch.object(Q, "autotag_work", lambda x: [(g, "a", "b")]), \
                patch.object(Q, "write_tags", lambda *a: ([], [(g, "no quorum")])), \
                patch("sys.stdout"):
            args = types.SimpleNamespace(_timer=False, config=None)
            self.assertEqual(Q.run_autotag([g], None, args), 1)
        self.assertEqual(saved[0]["error"], "1 guest not changed: no quorum")


class TestBlocked(AutotagCase):
    def test_blocked_until_fixed_by_hand(self):
        self.config(NEVER)
        self.on()
        out = self.qmlint("autotag", "run", "--_timer")
        self.assertIn("! Auto-tagging is blocked since ", out)
        self.assertEqual(self.writes(), [])
        since = self.state()["blocked"]["since"]
        self.on(blocked=dict(self.state()["blocked"], since=since - 3600))
        self.qmlint("autotag", "run", "--_timer")
        self.assertEqual(self.state()["blocked"]["since"], since - 3600)     # stays the first time

        full = self.qmlint()
        self.assertRegex(full, r"It would change the tags of \d+ of \d+ guests \(\d+ %\), allowed "
                               r"are 1 guest or 1 %\.")
        self.assertIn("Check and apply:  qmlint --fix --only tag", full)
        one = self.qmlint("103")
        self.assertRegex(one, r"! Auto-tagging is blocked since .* \(\d+ of \d+ guests\) - see")
        self.assertNotIn("Check and apply", one)
        self.assertIn("blocked", self.qmlint("autotag", "status"))

        self.qmlint("--fix", "--only", "tag", input="yes\n")
        self.assertIn("✓ Auto-tagging was blocked and continues", self.qmlint())
        self.on()
        self.qmlint("autotag", "run", "--_timer")
        self.assertIsNone(self.state()["blocked"])
        self.assertNotIn("Auto-tagging", self.qmlint())

    def test_not_running(self):
        self.on(last=int(time.time()) - 86400, since=0)
        self.assertRegex(self.qmlint("103"), r"! Auto-tagging has not run since \S+ \S+ \(every 30 "
                                             r"min expected\) - see 'qmlint autotag status'")

    def test_error_is_shown(self):
        self.on(error="1 guest not changed: no quorum")
        self.assertRegex(self.qmlint("103"), r"! Auto-tagging failed at .*: 1 guest not changed")

    def test_silent_when_off_or_fine(self):
        self.assertNotIn("Auto-tagging", self.qmlint("103"))
        self.on()
        self.assertNotIn("Auto-tagging", self.qmlint("103"))


class TestEnable(AutotagCase):
    def setUp(self):
        super().setUp()
        os.mkdir(os.path.join(self.c.dir, "systemd-pve2"))
        self.completion = os.path.join(self.c.dir, "completion")
        with open(self.c.sshcfg) as f:
            cfg = json.load(f)
        cfg.setdefault("pve2", {})["QMLINT_SYSTEMD_DIR"] = os.path.join(self.c.dir, "systemd-pve2")
        with open(self.c.sshcfg, "w") as f:
            json.dump(cfg, f)

    def other_qmlint(self, version=None):
        """pve2 has its own qmlint file: this version, or none."""
        d = os.path.join(self.c.dir, "sbin-pve2")
        os.mkdir(d)
        exe = os.path.join(d, "qmlint")
        with open(self.c.sshcfg) as f:
            cfg = json.load(f)
        cfg["pve2"]["QMLINT_TEST_EXE"] = "%s=%s" % (os.path.realpath(QMLINT), exe)
        with open(self.c.sshcfg, "w") as f:
            json.dump(cfg, f)
        if version:
            with open(QMLINT) as f:
                text = re.sub(r'(?m)^__version__ = ".*"', '__version__ = "%s"' % version, f.read())
            with open(exe, "w") as f:
                f.write(text)
            os.chmod(exe, 0o755)
        return exe

    def test_offers_to_copy_qmlint(self):
        exe = self.other_qmlint()
        out = self.pty(("Enable auto-tagging? [y/N]", "y"), ("to pve2? [y/N]", "y"))
        self.assertIn("Other nodes: pve2 has no qmlint", out)
        self.assertIn("✓ pve2: qmlint %s installed" % Q.__version__, out)
        self.assertIn("✓ pve2: timer installed", out)
        with open(exe, "rb") as f, open(QMLINT, "rb") as g:
            self.assertEqual(f.read(), g.read())
        self.assertEqual(os.stat(exe).st_mode & 0o777, 0o755)
        self.assertEqual(os.listdir(os.path.dirname(exe)), ["qmlint"])       # no temporary file
        with open(self.completion) as f:
            self.assertEqual(f.read().strip(), Q.COMPLETION_SCRIPT.strip())
        with open(os.path.join(self.c.dir, "systemd-pve2", "qmlint-autotag.service")) as f:
            self.assertIn("ExecStart=%s autotag run" % os.path.realpath(exe), f.read())
        self.assertEqual(self.state()["nodes"], ["pve1", "pve2"])

    def test_a_broken_copy_replaces_nothing(self):
        exe = self.other_qmlint("1.20.0")
        with open(exe) as f:
            old = f.read()
        env = self.c.env(QMLINT_COMPLETION=self.completion)
        real, seen = Q._ssh_node, []

        def cut(node, command, data=b"", out=None):          # the connection breaks halfway
            seen.append(node)
            return real(node, command, data[:1000], out)
        with patch.dict(os.environ, env), patch.object(Q, "_ssh_node", cut), \
                patch.object(Q, "PVE_DIR", self.c.pve), \
                patch.object(Q, "self_path", lambda: os.path.realpath(QMLINT)), \
                patch.object(Q, "COMPLETION_PATH", self.completion):
            self.assertEqual(Q._copy_qmlint("pve2"), "incomplete copy")
        self.assertEqual(seen, ["pve2"])
        with open(exe) as f:
            self.assertEqual(f.read(), old)
        self.assertEqual(os.listdir(os.path.dirname(exe)), ["qmlint"])

    def test_works_without_the_copy(self):
        exe = self.other_qmlint()
        out = self.pty(("Enable auto-tagging? [y/N]", "y"), ("to pve2? [y/N]", "n"))
        self.assertIn("- pve2: no timer (qmlint not installed)", out)
        self.assertIn("✓ Auto-tagging is on", out)
        self.assertFalse(os.path.exists(exe))
        self.assertEqual(self.state()["nodes"], ["pve1"])
        out = self.qmlint("autotag", "disable")
        self.assertNotIn("! pve2", out)                      # nothing to remove there

    def test_yes_does_not_install_anything(self):
        exe = self.other_qmlint()
        self.assertIn("offers to copy it there", self.qmlint("autotag", "enable", "--yes"))
        self.assertFalse(os.path.exists(exe))

    def test_older_and_newer_versions(self):
        exe = self.other_qmlint("1.26.0")
        out = self.pty(("Enable auto-tagging? [y/N]", "y"), ("to pve2? [y/N]", "n"))
        self.assertIn("pve2 has qmlint 1.26.0", out)
        self.assertIn("✓ pve2: timer installed", out)        # knows autotag already
        with open(exe) as f:
            text = f.read()
        with open(exe, "w") as f:
            f.write(text.replace('"1.26.0"', '"99.0.0"', 1))
        self.assertNotIn("Other nodes", self.qmlint("autotag", "enable", "--yes"))

    def pty(self, *answers):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never",
                        "autotag", "enable", "--config", self.conf],
                       self.c.env(QMLINT_COMPLETION=self.completion), list(answers),
                       timeout=60)

    def test_never_installed_by_itself(self):
        self.qmlint("autotag", "run")
        self.qmlint("autotag")
        self.qmlint()
        self.assertEqual(self.units(), [])

    def test_enable_and_disable_on_all_nodes(self):
        self.assertIn("off", self.qmlint("autotag"))
        out = self.pty(("[y/N]", "y"))
        self.assertIn("Right now ", out)
        self.assertIn("✓ Auto-tagging is on", out)
        for node in ("pve1", "pve2"):
            self.assertEqual(self.units(node), ["qmlint-autotag.service", "qmlint-autotag.timer"])
        self.assertEqual(self.state()["nodes"], ["pve1", "pve2"])
        self.assertEqual(self.writes(), [])                  # enable itself changes no tags
        d = os.path.join(self.c.dir, "systemd")
        with open(os.path.join(d, "qmlint-autotag.timer")) as f:
            self.assertIn("OnUnitActiveSec=30min", f.read())
        with open(os.path.join(d, "qmlint-autotag.service")) as f:
            unit = f.read()
        self.assertIn(" autotag run --_timer", unit)
        self.assertIn("ProtectSystem=full\nReadWritePaths=/etc/pve\n", unit)

        self.config("autotag_interval = 60\n")               # the next run updates the unit
        self.qmlint("103")
        with open(os.path.join(d, "qmlint-autotag.timer")) as f:
            self.assertIn("OnUnitActiveSec=60min", f.read())

        self.qmlint("autotag", "disable")
        self.assertEqual((self.units("pve1"), self.units("pve2")), ([], []))
        self.assertFalse(self.state()["enabled"])

    def test_no_is_the_default(self):
        self.assertIn("Not enabled", self.pty(("[y/N]", "\n")))
        self.assertEqual(self.units(), [])

    def test_needs_a_yes(self):
        p = run(self.c, "autotag", "enable", "--config", self.conf)
        self.assertIn("--yes", p.stderr)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.units(), [])

    def test_over_the_limit(self):
        self.config(NEVER)
        out = self.pty(("Enable anyway? [y/N]", "n"))
        self.assertRegex(out, r"\d+ of \d+ guests need new tags\. That is over the limit, so "
                              r"auto-tagging would block at once\.")
        self.assertIn("Apply them now first:  qmlint --fix --only tag", out)

    def test_unreachable_node(self):
        out = self.qmlint("autotag", "enable", "--yes", env={"QMLINT_TEST_SSH_FAIL": "pve2"})
        self.assertIn("pve2: not reachable via SSH - run 'qmlint autotag enable' there", out)
        self.assertEqual(self.state()["nodes"], ["pve1"])
        self.assertIn("No timer on  pve2", self.qmlint("autotag"))

    def test_enabled_by_hand_on_each_node(self):
        """No SSH between the nodes: every node stays in the list, disable takes one out."""
        no_ssh = {"QMLINT_TEST_SSH_FAIL": "all"}
        self.state(enabled=True, nodes=["pve2", "gone"])     # pve2 was first
        self.qmlint("autotag", "enable", "--yes", env=no_ssh)
        self.assertEqual(self.state()["nodes"], ["pve1", "pve2"])
        self.assertNotIn("No timer on", self.qmlint("autotag"))
        self.qmlint("autotag", "disable", env=no_ssh)
        self.assertEqual(self.state()["nodes"], ["pve2"])


class TestStatus(AutotagCase):
    def test_after_a_run(self):
        self.on()
        self.qmlint("autotag", "run", "--_timer")
        out = self.qmlint("autotag", "status")
        self.assertIn("Auto-tagging: on, every 30 min", out)
        self.assertRegex(out, r"  Last run     \S+ \S+ on pve1, \d+ guests changed\n"
                              r"  Next run     \S+ \S+\n")
        self.assertRegex(out, r"  Last changes \d+ \S+   tags: \S+ → \S+")
        self.assertIn("  No environment tag yet: ", out)

    def test_config_values(self):
        self.config("autotag_interval = 1\nautotag_max_percent = 250\n")
        p = run(self.c, "autotag", "--config", self.conf)
        self.assertIn("autotag_interval must be a number from 5 to 1440", p.stderr + p.stdout)
        self.assertIn("autotag_max_percent must be", p.stderr + p.stdout)

    def test_unknown_word(self):
        p = run(self.c, "autotag", "on", "--config", self.conf)
        self.assertIn("Usage: qmlint autotag", p.stderr)


if __name__ == "__main__":
    unittest.main()
