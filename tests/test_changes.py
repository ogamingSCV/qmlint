"""Change log, config backups, qmlint log, qmlint undo / redo."""

import json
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

    def revert(self, *args, answer="yes"):
        p = run(self.c, *args, input=answer + "\n")
        return p

    def sets(self):
        return [c for c in self.c.calls() if c["method"] == "set"]

    def edit_conf(self, vmid, old, new):
        path = os.path.join(self.c.pve, "nodes", "pve1", "qemu-server", "%d.conf" % vmid)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace(old, new))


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
        self.assertEqual(lines[0].split("\t")[1:], [
            "run=" + run_id, "fix", "pve1", "alice", "101", "dc1.example.com", "qemu",
            "machine", "(unset)", "pc-i440fx-9.2+pve1", ""])
        self.assertEqual(lines[1].split("\t")[8:11], ["onboot", "0", "1"])

    def test_log_command(self):
        self.fix("dc1", "--only", "onboot")
        self.fix("docker1", "--only", "mpbackup")
        out = run(self.c, "log").stdout
        self.assertRegex(out, r"Run \S+  \d{4}-\d\d-\d\d \d\d:\d\d:\d\d  alice on pve1  \(fix\)")
        self.assertIn("101   dc1              onboot     0 → 1", out)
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
        self.assertEqual(len(self.log_lines()), 2)


class TestUndoRedo(ChangeCase):
    def test_undo_run_sets_and_deletes(self):
        run_id = self.fix("dc1", "--only", "onboot,machinepin")
        n = len(self.sets())
        p = self.revert("undo", run_id)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("═══ Undo plan: run %s ═══" % run_id, p.stdout)
        self.assertIn("- onboot     1 → 0", p.stdout)
        self.assertIn("- machine    pc-i440fx-9.2+pve1 → (unset)", p.stdout)
        self.assertEqual(self.sets()[n:][0]["params"], {"onboot": "0", "delete": "machine"})
        last = self.log_lines()[-1].split("\t")
        self.assertEqual((last[2], last[11]), ("undo", run_id))      # ref to the fix run

    def test_undo_tags_resorted_by_pve(self):
        """PVE may store the tags in another order; that is not a change by someone else."""
        run(self.c, "--fix", "web01", "--only", "tag", input="yes\n")
        path = os.path.join(self.c.pve, "nodes", "pve1", "qemu-server", "103.conf")
        with open(path) as f:
            text = f.read()
        self.assertIn("tags: debian12;web\n", text)
        with open(path, "w") as f:
            f.write(text.replace("tags: debian12;web\n", "tags: web;debian12\n"))
        p = run(self.c, "undo", "last", input="yes\n")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("tags: web;debian11\n", self.c.conf(103))

    def test_undo_last_steps_back_and_redo_steps_forward(self):
        a = self.fix("dc1", "--only", "onboot")
        b = self.fix("dc10", "--only", "tag")
        p = self.revert("undo", "last")
        self.assertIn("Undo plan: run %s" % b, p.stdout)
        p = self.revert("undo", "last")
        self.assertIn("Undo plan: run %s" % a, p.stdout)
        p = self.revert("undo", "last")
        self.assertIn("Nothing to undo.", p.stderr)
        self.assertIn("onboot: 0", self.c.conf(101))
        p = self.revert("redo", "last")                                 # newest undo first
        self.assertIn("- onboot     0 → 1", p.stdout)
        p = self.revert("redo", "last")
        self.assertIn("prod;win2k22;dc → prod;win2k19;dc", p.stdout)
        self.assertIn("Nothing to redo.", self.revert("redo", "last").stderr)
        out = run(self.c, "undo").stdout                                # list with states
        self.assertRegex(out, r"%s .* fix\s+1 guest\(s\),\s+1 change\(s\)\s+active" % a)
        self.assertRegex(out, r"redo\s+1 guest\(s\),\s+1 change\(s\)\s+redo of %s" % a)

    def test_partial_undo_then_rest_of_the_run(self):
        run_id = self.fix("dc1", "--only", "onboot,cdrom")
        p = self.revert("undo", "dc1", "onboot")
        self.assertIn("last change of onboot on dc1.example.com", p.stdout)
        self.assertNotIn("ide2", p.stdout.split("Summary")[0])
        self.assertIn("qmlint redo last re-applies it", p.stdout)
        self.assertIn("1 undone, 1 active", run(self.c, "undo").stdout)
        self.assertIn("[undone]", run(self.c, "log").stdout)
        p = self.revert("undo", "dc1")                                   # rest of the run only
        self.assertIn("Undo plan: run %s for dc1.example.com" % run_id, p.stdout)
        self.assertIn("- ide2", p.stdout)
        self.assertNotIn("- onboot", p.stdout.split("Summary")[0])
        self.assertIn("all undone", run(self.c, "undo").stdout)
        p = self.revert("redo", "last")                                  # newest undo: ide2
        self.assertIn("- ide2", p.stdout)
        self.assertNotIn("onboot", p.stdout.split("Redo plan")[1])
        p = self.revert("redo", "dc1", "onboot")
        self.assertIn("- onboot     0 → 1", p.stdout)

    def test_changed_since_is_skipped_and_last_moves_on(self):
        a = self.fix("dc1", "--only", "onboot")
        b = self.fix("dc1", "--only", "cdrom")
        self.edit_conf(101, "ide2: none,media=cdrom", "ide2: local:iso/other.iso,media=cdrom")
        p = self.revert("undo", "last")
        self.assertIn("run %s: nothing can be reverted (changed since" % b, p.stdout)
        self.assertIn("Undo plan: run %s" % a, p.stdout)
        p = self.revert("undo", b, answer="no")
        self.assertIn("! ide2       changed since (now local:iso/other.iso,media=cdrom, "
                      "expected none,media=cdrom) - skipped", p.stdout)
        self.assertIn("Nothing to undo.", p.stdout)

    def test_deleted_iso_cannot_be_restored(self):
        run_id = self.fix("dc1", "--only", "onboot,cdrom")
        with open(self.c.state) as f:
            st = json.load(f)
        del st["api"]["/nodes/pve1/storage/local/content/local:iso/virtio-win-0.1.266.iso"]
        with open(self.c.state, "w") as f:
            json.dump(st, f)
        p = self.revert("undo", run_id)
        self.assertIn("✗ ide2       local:iso/virtio-win-0.1.266.iso no longer exists - "
                      "cannot be restored", p.stdout)
        self.assertIn("Summary: 1 change(s) to revert · 1 cannot be restored", p.stdout)
        self.assertIn("(manual recovery)", p.stdout)
        self.assertIn("ide2: none,media=cdrom", self.c.conf(101))         # untouched

    def test_renamed_or_replaced_guest(self):
        run_id = self.fix("dc1", "--only", "onboot")
        self.edit_conf(101, "name: dc1.example.com", "name: other.example.com")
        p = self.revert("undo", run_id)
        self.assertIn("VMID 101 is now qemu other.example.com - renamed or replaced", p.stdout)
        self.assertIn("Nothing to undo.", p.stdout)

    def test_unknown_run_and_guest(self):
        self.assertIn("Run 20200101-000000 not found", run(self.c, "undo", "20200101-000000").stderr)
        self.assertIn("Nothing to undo for dc1.", run(self.c, "undo", "dc1").stderr)

    def test_abort_changes_nothing(self):
        run_id = self.fix("dc1", "--only", "onboot")
        n = len(self.sets())
        p = self.revert("undo", run_id, answer="no")
        self.assertIn("Aborted, nothing changed.", p.stdout)
        self.assertEqual(len(self.sets()), n)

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
