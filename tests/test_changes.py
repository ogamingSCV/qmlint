"""Change log, config backups, qmlint log, qmlint undo."""

import os
import re
import tempfile
import unittest

from fixture import Cluster
from helpers import load_qmlint, run


class ChangeCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.dir = os.path.join(self.c.pve, "qmlint")

    def tearDown(self):
        self.c.close()

    def log_lines(self):
        with open(os.path.join(self.dir, "changes.log")) as f:
            return f.read().splitlines()

    def fix(self, *args):
        p = run(self.c, "--fix", *args, input="yes\n", env={"SUDO_USER": "alice"})
        self.assertEqual(p.returncode, 0, p.stderr)
        return re.search(r"Logged as run (\S+)", p.stdout).group(1)

    def sets(self):
        return [c for c in self.c.calls() if c["method"] == "set"]


class TestChangeLog(ChangeCase):
    def test_fix_writes_backup_and_log(self):
        conf_before = self.c.conf(101)
        run_id = self.fix("dc1", "--only", "onboot,machinepin")
        with open(os.path.join(self.dir, "backup", run_id, "101.conf")) as f:
            backup = f.read()
        self.assertTrue(backup.startswith("# qmlint backup before fix run %s: qemu 101 "
                                          "dc1.example.com on pve1\n" % run_id))
        self.assertTrue(backup.endswith(conf_before))
        lines = self.log_lines()
        self.assertEqual(len(lines), 2)
        f = lines[0].split("\t")
        self.assertEqual(f[1:], ["run=" + run_id, "fix", "pve1", "alice", "101",
                                 "dc1.example.com", "qemu", "machine", "(unset)",
                                 "pc-i440fx-9.2+pve1", ""])
        self.assertEqual(lines[1].split("\t")[8:11], ["onboot", "0", "1"])

    def test_log_command(self):
        self.fix("dc1", "--only", "onboot")
        self.fix("docker1", "--only", "mpbackup")
        out = run(self.c, "log").stdout
        self.assertRegex(out, r"Run \S+  \d{4}-\d\d-\d\d \d\d:\d\d:\d\d  alice on pve1  \(fix\)")
        self.assertIn("101   dc1              onboot     0 → 1", out)
        self.assertIn("301   docker1", out)
        out = run(self.c, "log", "docker1").stdout
        self.assertNotIn("dc1", out)
        self.assertIn("mp0", out)

    def test_no_log_yet(self):
        self.assertIn("No changes logged", run(self.c, "log").stdout)
        self.assertIn("No changes logged yet", run(self.c, "undo").stdout)

    def test_run_ids_unique_within_a_second(self):
        a = self.fix("dc1", "--only", "onboot")
        b = self.fix("dc1", "--only", "cdrom")
        self.assertNotEqual(a, b)
        self.assertEqual(len(set(l.split("\t")[1] for l in self.log_lines())), 2)

    def test_retention(self):
        old = os.path.join(self.dir, "backup", "20200101-000000")
        os.makedirs(old)
        conf = os.path.join(self.c.dir, "q.conf")
        with open(conf, "w") as f:
            f.write("[fix]\nbackup_days = 30\nlog_lines = 2\n")
        p = run(self.c, "--fix", "dc1", "--only", "onboot,machinepin,cdrom", "--config", conf,
                input="yes\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(len(self.log_lines()), 2)                   # newest 2 of 3 kept


class TestUndo(ChangeCase):
    def test_list_runs(self):
        run_id = self.fix("dc1", "--only", "onboot,cdrom")
        out = run(self.c, "undo").stdout
        self.assertRegex(out, r"%s  \S+ \S+  alice\s+fix\s+1 guest\(s\),\s+2 change\(s\)" % run_id)

    def test_undo_run_sets_and_deletes(self):
        run_id = self.fix("dc1", "--only", "onboot,machinepin")
        n = len(self.sets())
        p = run(self.c, "undo", run_id, input="yes\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("═══ Undo plan: run %s ═══" % run_id, p.stdout)
        self.assertIn("- onboot     1 → 0", p.stdout)
        self.assertIn("- machine    pc-i440fx-9.2+pve1 → (unset)", p.stdout)
        self.assertEqual(self.sets()[n:][0]["params"], {"onboot": "0", "delete": "machine"})
        last = self.log_lines()[-1].split("\t")
        self.assertEqual((last[2], last[11]), ("undo", "undo of run " + run_id))

    def test_undo_guest_and_single_key(self):
        self.fix("dc1", "--only", "onboot,cdrom")
        n = len(self.sets())
        p = run(self.c, "undo", "dc1", "onboot", input="yes\n")
        self.assertIn("last change of onboot on dc1.example.com", p.stdout)
        self.assertEqual(self.sets()[n:][0]["params"], {"onboot": "0"})
        p = run(self.c, "undo", "dc1", input="no\n")                # newest run for dc1
        self.assertIn("- onboot     0 → 1", p.stdout)               # = the undo run itself
        self.assertIn("Aborted, nothing changed.", p.stdout)

    def test_changed_since_is_skipped(self):
        run_id = self.fix("dc1", "--only", "onboot,cdrom")
        path = os.path.join(self.c.pve, "nodes", "pve1", "qemu-server", "101.conf")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("onboot: 1", "onboot: 0"))
        p = run(self.c, "undo", run_id, input="yes\n")
        self.assertIn("! onboot: changed since (now 0, qmlint set 1) - skipped", p.stdout)
        self.assertIn("Summary: 1 guest(s) with 1 change(s) to revert", p.stdout)

    def test_unknown_run_and_guest(self):
        p = run(self.c, "undo", "20200101-000000")
        self.assertIn("Run 20200101-000000 not found", p.stderr)
        p = run(self.c, "undo", "dc1")
        self.assertIn("No logged change for dc1.", p.stderr)

    def test_undo_now_restarts(self):
        run_id = self.fix("docker1", "--only", "keyctl")
        p = run(self.c, "undo", run_id, "--now", "--shutdown-timeout", "5",
                input="yes\nyes\n", timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("WARNING: --now will SHUT DOWN", p.stdout)
        actions = [c["path"].rsplit("/", 1)[-1] for c in self.c.calls() if c["method"] == "create"]
        self.assertEqual(actions, ["shutdown", "start"])
        self.assertIn("features: nesting=1\n", self.c.conf(301))
        self.assertIn("(restart)", run(self.c, "log").stdout)


class TestChangeUnits(unittest.TestCase):
    def test_paths_without_pve(self):
        q = load_qmlint()
        q.PVE_DIR = tempfile.mkdtemp()
        self.assertEqual(q.changes_log_path(), "/var/lib/qmlint/changes.log")
        os.makedirs(os.path.join(q.PVE_DIR, "nodes"))
        self.assertEqual(q.backup_dir(), os.path.join(q.PVE_DIR, "qmlint", "backup"))


if __name__ == "__main__":
    unittest.main()
