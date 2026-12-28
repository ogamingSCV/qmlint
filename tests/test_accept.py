"""Exceptions: qmlint accept / unaccept / accepted, display, counting, --fix, expiry."""

import datetime
import os
import sys
import tempfile
import unittest

from fixture import Cluster
from helpers import LAUNCH, QMLINT, details, load_qmlint, row, run, run_pty

Q = load_qmlint()


class AcceptCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.path = os.path.join(self.c.pve, "qmlint", "accepted")

    def tearDown(self):
        self.c.close()

    def file(self):
        with open(self.path) as f:
            return f.read()

    def write(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(text)


class TestAcceptCommands(AcceptCase):
    def test_accept_check_writes_one_line_per_finding(self):
        p = run(self.c, "accept", "vpn", "raw", "--reason", "VPN needs tun",
                env={"SUDO_USER": "alice"})
        self.assertEqual(p.returncode, 0, p.stderr)
        text = self.file()
        self.assertIn("# qmlint exceptions", text)                       # header
        lines = [l for l in text.splitlines() if l.startswith("vpn")]
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^vpn\s+raw\s+lxc\.apparmor\.profile\s+by=alice "
                                   r"date=\d{4}-\d\d-\d\d\s+# VPN needs tun$")
        self.assertIn("lxc.cap.drop", lines[1])

    def test_accept_with_finding_and_until(self):
        run(self.c, "accept", "dc10", "discard", "scsi0", "--until", "2099-01-01")
        self.assertRegex(self.file(), r"dc10\s+discard\s+scsi0\s+until=2099-01-01")
        p = run(self.c, "accept", "dc10", "discard", "--until", "soon")
        self.assertIn("--until: YYYY-MM-DD or a period like 90d", p.stderr)

    def test_accept_interactive_pick_without_tty_needs_check(self):
        p = run(self.c, "accept", "vpn")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Name the check: qmlint accept vpn <check>", p.stderr)

    def test_accept_unknown_check_and_nothing_open(self):
        p = run(self.c, "accept", "vpn", "nosuch")
        self.assertIn("Unknown check 'nosuch'", p.stderr)
        p = run(self.c, "accept", "dns01", "priv")
        self.assertIn("No open finding of 'priv' for dns01 - nothing to accept.", p.stdout)
        self.assertFalse(os.path.exists(self.path))

    def test_unaccept(self):
        run(self.c, "accept", "vpn", "raw")
        p = run(self.c, "unaccept", "vpn", "raw", "apparmor")
        self.assertIn("removed: vpn", p.stdout)
        self.assertNotIn("lxc.apparmor.profile", self.file())
        self.assertIn("lxc.cap.drop", self.file())
        p = run(self.c, "unaccept", "vpn", "priv")
        self.assertIn("No exception for vpn / priv.", p.stdout)

    def test_unaccept_keeps_shared_lines(self):
        self.write("tag:test   onboot\n")
        p = run(self.c, "unaccept", "testbox", "onboot")
        self.assertIn("also applies, but to more guests", p.stdout)
        self.assertIn("tag:test", self.file())

    def test_accepted_list_states(self):
        self.write("# mine\nvpn raw cap.drop   # tun\n"
                   "dc10 discard scsi0 until=2020-01-01\n"
                   "dns01 priv\n"
                   "ghost cpu\n")
        out = run(self.c, "accepted").stdout
        self.assertRegex(out, r"vpn\s+raw\s+cap\.drop\s+active \(1\)\s+tun")
        self.assertIn("expired 2020-01-01", out)
        self.assertRegex(out, r"dns01\s+priv\s+\(all\)\s+no longer needed")
        self.assertIn("guest not found", out)
        self.assertIn("3 exception(s) expired or no longer needed", out)

    def test_hand_edits_are_kept(self):
        self.write("# my own comment\n*  ksm   # nobody cares\n")
        run(self.c, "accept", "vpn", "raw")
        text = self.file()
        self.assertTrue(text.startswith("# my own comment\n*  ksm   # nobody cares\n"))


class TestAcceptEffects(AcceptCase):
    def test_report_cells_counts_and_details(self):
        self.write("vpn raw   # tun\ndocker1 mpbackup mp0\ntestbox cpu\n")
        p = run(self.c, "-v")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = row(p.stdout, 303)
        self.assertIn("aa cap dev°", r)                               # neutral, marked
        self.assertIn("✗3 °2", r)
        self.assertIn("mp0°", row(p.stdout, 301))
        self.assertIn("host°", row(p.stdout, 108))
        self.assertIn("° raw lxc.apparmor.profile: unconfined", details(p.stdout, 303))
        self.assertIn("-> remove  (tun)", details(p.stdout, 303))
        self.assertIn("° 1 accepted", p.stdout)                      # VMs
        self.assertIn("° 3 accepted", p.stdout)                      # CTs
        self.assertIn("° = accepted exception, not counted", p.stdout)

    def test_fully_accepted_guest_is_ok(self):
        self.write("router raw\n")                                     # only info lines
        self.write("docker1 mpbackup\ndocker1 docker\n")
        self.assertIn("✓ OK °2", row(run(self.c).stdout, 301))

    def test_tag_and_star(self):
        self.write("tag:prod  onboot\n*  backup\n")
        out = run(self.c, "-v").stdout
        self.assertNotIn("✗ not included in any enabled backup job", details(out, 108))
        self.assertIn("° not included in any enabled backup job", details(out, 108))

    def test_expired_counts_again(self):
        self.write("docker1 mpbackup mp0 until=2020-01-01\n")
        out = run(self.c, "-v").stdout
        self.assertIn("mp0✗", row(out, 301))
        self.assertIn("[exception expired 2020-01-01]", details(out, 301))

    def test_fix_skips_accepted(self):
        self.write("docker1 mpbackup mp0\n")
        p = run(self.c, "--fix", "docker1", input="yes\n")
        self.assertNotIn("[mpbackup]", p.stdout)
        self.assertIn("[keyctl]", p.stdout)

    def test_show(self):
        self.write("vpn raw cap.drop until=2099-12-31   # tun\n")
        out = run(self.c, "show", "vpn").stdout
        self.assertRegex(out, r"° Raw LXC config\s+raw lxc\.cap\.drop")
        self.assertIn("until 2099-12-31: tun  (qmlint unaccept to undo)", out)
        self.assertRegex(out, r"~ Raw LXC config\s+raw lxc\.apparmor\.profile")  # still open

    def test_fix_interactive_accept_key(self):
        p = run(self.c, "--fix", "dc1", "-i", "--only", "discard,onboot",
                input="a\nn\nwindows trim later\n")
        self.assertIn("° accepted: dc1", p.stdout)
        self.assertRegex(self.file(), r"dc1\s+discard\s+sata0\s+by=\S+ date=\S+\s+"
                                      r"# windows trim later")


class TestEndDate(AcceptCase):
    def test_formats(self):
        day = datetime.date(2027, 1, 31)
        for text, want in (("", None), ("2027-06-30", "2027-06-30"), (" 30.6.2027 ", "2027-06-30"),
                           ("90d", "2027-05-01"), ("2W", "2027-02-14"), ("1m", "2027-02-28"),
                           ("13m", "2028-02-29"), ("1y", "2028-01-31"), ("11 m", "2027-12-31")):
            self.assertEqual(Q.parse_until(text, day), want, text)
        for text in ("2027-01-31", "2020-01-01", "0d", "2027-02-30", "31.02.2027", "soon", "90",
                     "9999y"):
            with self.assertRaises((ValueError, OverflowError), msg=text):
                Q.parse_until(text, day)

    def test_option_takes_a_period(self):
        run(self.c, "accept", "dc10", "discard", "--until", "90d", "--reason", "x")
        until = datetime.date.today() + datetime.timedelta(days=90)
        self.assertIn("until=%s" % until, self.file())

    def pty(self, *answers):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never",
                        "accept", "dc10", "discard"], self.c.env(), list(answers), timeout=30)

    def test_prompt_explains_and_asks_again(self):
        out = self.pty(("Reason for", "vendor\n"), ("Enter = no end", "soon\n"),
                       ("Enter = no end", "2020-01-01\n"), ("Enter = no end", "1y\n"))
        self.assertIn("Valid until: YYYY-MM-DD or a period like 90d, 6m, 1y (Enter = no end)", out)
        self.assertIn("'soon' is not a date", out)
        self.assertIn("'2020-01-01' is not in the future", out)
        self.assertRegex(self.file(), r"until=\d{4}-\d\d-\d\d .*# vendor")

    def test_enter_means_no_end(self):
        self.pty(("Reason for", "\n"), ("Enter = no end", "\n"))
        self.assertIn("discard", self.file())
        entries = [l for l in self.file().splitlines() if l and not l.startswith("#")]
        self.assertTrue(entries)
        self.assertNotIn("until=", "".join(entries))


class TestAcceptUnits(unittest.TestCase):
    def test_parse(self):
        e = Q.parse_exceptions("# c\n\nweb01  raw  sys/module/apparmor  until=2027-01-01 by=a "
                               "date=2026-01-01   # docker\nbad\n")
        self.assertEqual(len(e), 1)
        e = e[0]
        self.assertEqual((e.guest, e.check, e.finding, e.reason, e.line),
                         ("web01", "raw", "sys/module/apparmor", "docker", 3))
        self.assertEqual(e.attrs, {"until": "2027-01-01", "by": "a", "date": "2026-01-01"})
        self.assertEqual(Q.parse_exceptions(e.render())[0].finding, "sys/module/apparmor")

    def test_finding_keys(self):
        k = Q.finding_key
        self.assertEqual(k("raw", "raw lxc.apparmor.profile: unconfined - AppArmor off"),
                         "lxc.apparmor.profile")
        self.assertEqual(k("raw", "raw lxc.mount.entry: /dev/null sys/module/apparmor/"
                                  "parameters/enabled none bind 0 0 - hides AppArmor"),
                         "sys/module/apparmor/parameters/enabled")
        self.assertEqual(k("discard", "discard not enabled: scsi0, scsi1"), "scsi0 scsi1")
        self.assertEqual(k("cpu", "CPU type host, but ..."), "")

    def test_word_matching(self):
        class G(object):
            vmid, name, short, tags = 5, "web.example.com", "web", ["prod"]
        e = Q.Accepted("web", "discard", "scsi0 scsi1")
        self.assertTrue(e.matches(G, "discard", "discard not enabled: scsi0, scsi1"))
        self.assertFalse(e.matches(G, "discard", "discard not enabled: scsi0"))
        self.assertTrue(Q.Accepted("tag:prod", "ha").matches(G, "ha", "x"))
        self.assertTrue(Q.Accepted("5", "ha").matches(G, "ha", "x"))
        self.assertFalse(Q.Accepted("web", "ha").matches(G, "cpu", "x"))

    def test_path_without_pve(self):
        q = load_qmlint()
        q.PVE_DIR = tempfile.mkdtemp()
        self.assertEqual(q.accept_path(), "/etc/qmlint.accepted")
        os.makedirs(os.path.join(q.PVE_DIR, "nodes"))
        self.assertEqual(q.accept_path(), os.path.join(q.PVE_DIR, "qmlint", "accepted"))


if __name__ == "__main__":
    unittest.main()
