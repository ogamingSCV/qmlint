"""Conversion backups: decision after the conversion, scheduled deletion (qmlint housekeeping,
timer), the checks before every deletion, several nodes, --only convbackup."""

import json
import os
import sys
import time
import unittest

from fixture import Cluster
from helpers import LAUNCH, QMLINT, details, run, run_pty


class HkCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()
        self.conf = os.path.join(self.c.pve, "qmlint", "qmlint.conf")
        os.makedirs(os.path.dirname(self.conf), exist_ok=True)
        with open(self.conf, "w") as f:
            f.write("[unpriv]\nstorage = nas\n")
        self.cleanup = os.path.join(self.c.pve, "qmlint", "cleanup")

    def tearDown(self):
        self.c.close()

    def pty(self, args, answers):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never"] + args,
                       self.c.env(), answers, timeout=90)

    def convert(self, decision):
        return self.pty(["--fix", "cirunner", "--only", "unpriv"],
                        [("Select?", "y"), ("action(s): ", "yes\n"), ("[d] delete now", decision)])

    def entries(self):
        with open(self.cleanup) as f:
            return json.load(f)["entries"]

    def patch(self, **kw):
        es = self.entries()
        es[0].update(kw)
        with open(self.cleanup, "w") as f:
            json.dump({"version": 1, "entries": es}, f)

    def backups(self):
        with open(self.c.state) as f:
            return json.load(f).get("backups", [])

    def journal(self):
        path = os.path.join(self.c.dir, "journal.log")
        return open(path).read() if os.path.exists(path) else ""

    def timer(self):
        return os.path.join(self.c.dir, "systemd", "qmlint-housekeeping.timer")

    def systemctl(self):
        path = os.path.join(self.c.dir, "systemctl.log")
        return open(path).read().splitlines() if os.path.exists(path) else []

    def housekeeping(self):
        return run(self.c, "housekeeping")         # no terminal: like the timer


class TestDecision(HkCase):
    def test_enter_schedules(self):
        out = self.convert("\r")
        self.assertIn("Check the CT(s) now", out)
        e = self.entries()[0]
        self.assertEqual((e["state"], e["node"], e["vmid"], e["storage"]), ("scheduled", "pve2",
                                                                          307, "nas"))
        self.assertAlmostEqual(e["due"] - e["decided"], 14 * 86400, delta=5)
        self.assertTrue(e["protected"] and e["expect_unpriv"] and e["ctime"] and e["size"])
        self.assertEqual(e["target"]["export"], "/export/vms")
        self.assertIn("Scheduled for", out)
        self.assertEqual(e["runner"], "pve1")                # has the timer, not the CT's node
        self.assertIn("delete on", self.journal())
        d = details(run(self.c, "cirunner", "-v").stdout, 307)
        self.assertIn("(scheduled)", d)
        self.assertEqual(len(self.backups()), 1)

    def test_delete_now(self):
        out = self.convert("d")
        self.assertIn("deleted", out)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.entries()[0]["state"], "done")
        self.assertIn("(backup deleted)", run(self.c, "log").stdout)
        self.assertIn("deleted (now, right after the conversion)", self.journal())

    def test_keep_flagged_later(self):
        self.convert("k")
        self.assertEqual(self.entries()[0]["state"], "keep")
        d = details(run(self.c, "cirunner", "-v").stdout, 307)
        self.assertIn("kept (protected)", d)
        self.assertNotIn("~ conversion backup", d)
        self.patch(created=int(time.time()) - 20 * 86400)
        d = details(run(self.c, "cirunner", "-v").stdout, 307)
        self.assertIn("~ conversion backup nas:backup/vzdump-lxc-307-", d)


class TestTimerOnDemand(HkCase):
    """The systemd timer only appears when a deletion is scheduled."""

    def assertNoTimer(self):
        self.assertEqual(os.listdir(os.path.dirname(self.timer())), [])
        self.assertEqual(self.systemctl(), [])

    def test_never_for_normal_use(self):
        run(self.c)
        run(self.c, "--fix", input="yes\n")
        run(self.c, "undo", "last", input="yes\n")
        run(self.c, "housekeeping")
        self.assertIn("Nothing due.", self.pty(["housekeeping"], []))
        self.assertNoTimer()

    def test_not_for_delete_now(self):
        self.assertNotIn("systemd timer", self.convert("d"))
        self.assertNoTimer()

    def test_not_for_keep(self):
        self.assertNotIn("systemd timer", self.convert("k"))
        run(self.c, "housekeeping")
        self.pty(["housekeeping"], [])
        self.assertNoTimer()

    def test_first_schedule_installs_with_notice(self):
        out = self.convert("s")
        self.assertEqual(out.count("Installed systemd timer qmlint-housekeeping.timer on pve1"), 1)
        self.assertIn("Persistent=true", open(self.timer()).read())
        self.assertIn(" housekeeping --no-update-check",
                      open(self.timer().replace(".timer", ".service")).read())
        self.assertEqual(self.systemctl(), ["daemon-reload",
                                            "enable --now qmlint-housekeeping.timer"])
        self.assertIn("installed (first scheduled deletion", self.journal())
        out = self.pty(["housekeeping"], [])                 # already there: no second notice
        self.assertIn("not due yet (1)", out)
        self.assertNotIn("Installed systemd timer", out)

    def test_housekeeping_reinstalls_if_needed(self):
        self.convert("s")
        for f in os.listdir(os.path.dirname(self.timer())):
            os.unlink(os.path.join(os.path.dirname(self.timer()), f))
        run(self.c)                                          # a normal run never brings it back
        self.assertFalse(os.path.exists(self.timer()))
        self.assertIn("Installed systemd timer", self.pty(["housekeeping"], []))
        self.assertTrue(os.path.exists(self.timer()))

    def test_installed_timer_is_refreshed(self):
        self.convert("s")
        with open(self.timer(), "w") as f:
            f.write("old\n")
        run(self.c, "dc1")
        self.assertIn("Persistent=true", open(self.timer()).read())

    def test_install_failure_is_said(self):
        env = self.c.env(QMLINT_TEST_SYSTEMCTL_FAIL="1")
        out = run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never", "--fix",
                       "cirunner", "--only", "unpriv"], env,
                      [("Select?", "y"), ("action(s): ", "yes\n"), ("[d] delete now", "s")],
                      timeout=90)
        self.assertIn("could not be installed - run 'qmlint housekeeping' yourself", out)
        self.assertEqual(self.entries()[0]["state"], "scheduled")

    def test_overdue_flagged(self):
        self.convert("s")
        self.patch(due=int(time.time()) - 4 * 86400)
        d = details(run(self.c, "cirunner", "-v").stdout, 307)
        self.assertIn("deletion overdue since", d)
        self.assertIn("timer on pve1 not running?", d)

    def test_old_option_gone(self):
        self.assertEqual(run(self.c, "--housekeeping").returncode, 2)


class TestHousekeeping(HkCase):
    def setUp(self):
        HkCase.setUp(self)
        self.convert("\r")

    def test_not_due(self):
        self.housekeeping()
        self.assertEqual(len(self.backups()), 1)

    def test_other_node_waits_then_takes_over(self):
        self.patch(due=int(time.time()) - 3600, runner="pve2")   # scheduled on pve2
        self.housekeeping()
        self.assertEqual(len(self.backups()), 1)             # pve1 did not schedule it
        self.patch(due=int(time.time()) - 3 * 86400)         # overdue: pve1 takes over
        self.housekeeping()
        self.assertEqual(self.backups(), [])
        self.assertIn("taking over", self.journal())
        self.assertEqual(self.entries()[0]["state"], "done")

    def test_own_node_runs(self):
        self.patch(due=int(time.time()) - 60)                # CT on pve2, scheduled on pve1
        self.housekeeping()
        self.assertEqual(self.backups(), [])

    def test_manual_run_asks(self):
        self.patch(due=int(time.time()) - 60)
        out = self.pty(["housekeeping"], [("delete these backups: ", "no\n")])
        self.assertIn("Scheduled deletions due (1)", out)
        self.assertEqual(len(self.backups()), 1)
        self.pty(["housekeeping"], [("delete these backups: ", "yes\n")])
        self.assertEqual(self.backups(), [])

    def _expect_skip(self, reason):
        self.patch(due=int(time.time()) - 60)
        self.housekeeping()
        self.assertEqual(len(self.backups()), 1)
        e = self.entries()[0]
        self.assertEqual(e["state"], "skipped")
        self.assertIn(reason, e["reason"])
        self.assertIn("NOT deleted - " + reason, self.journal())
        self.assertIn("not deleted: " + reason,
                      details(run(self.c, "cirunner", "-v").stdout, 307))

    def test_note_changed(self):
        self.c.patch_state(lambda st: st["backups"][0].__setitem__("notes", "mine now"))
        self._expect_skip("note changed")

    def test_other_backup_same_ctime_size(self):
        self.c.patch_state(lambda st: st["backups"][0].__setitem__("size", 1))
        self._expect_skip("size differs")

    def test_protection_removed(self):
        self.c.patch_state(lambda st: st["backups"][0].__setitem__("protected", 0))
        self._expect_skip("protection removed by hand")

    def test_storage_points_elsewhere(self):
        path = os.path.join(self.c.pve, "storage.cfg")
        text = open(path).read()
        with open(path, "w") as f:
            f.write(text.replace("export /export/vms", "export /export/dev"))
        self._expect_skip("storage nas points somewhere else now")

    def test_ct_reverted(self):
        p = run(self.c, "undo", "last", input="yes\n")
        self.assertIn("no scheduled deletion any more", p.stdout)
        self.assertEqual(self.entries()[0]["state"], "cancelled")
        self.patch(due=int(time.time()) - 60, state="scheduled")
        self.housekeeping()
        self.assertEqual(self.entries()[0]["state"], "skipped")
        self.assertIn("not in the state the conversion left it", self.entries()[0]["reason"])

    def test_claimed_by_other_node(self):
        self.patch(due=int(time.time()) - 60, state="claimed",
                   claimed_by="pve2", claimed_at=int(time.time()), prev_state="scheduled")
        run(self.c, "--fix", "cirunner", "--only", "convbackup")   # no tty: nothing
        self.assertEqual(len(self.backups()), 1)

    def test_delete_fails_reprotected(self):
        self.c.patch_state(lambda st: st.__setitem__("delete_fail", "permission denied"))
        self.patch(due=int(time.time()) - 60)
        self.housekeeping()
        self.assertEqual(self.backups()[0]["protected"], 1)
        e = self.entries()[0]
        self.assertEqual(e["state"], "failed")
        self.assertIn("permission denied", e["reason"])

    def test_stale_lock_removed(self):
        lock = os.path.join(self.c.pve, "priv", "lock", "qmlint-cleanup")
        os.makedirs(lock)
        old = time.time() - 600
        os.utime(lock, (old, old))
        self.patch(due=int(time.time()) - 60)
        self.housekeeping()
        self.assertEqual(self.backups(), [])
        self.assertFalse(os.path.exists(lock))


class TestConvbackupCategory(HkCase):
    def setUp(self):
        HkCase.setUp(self)
        self.convert("\r")

    def test_keep(self):
        out = self.pty(["--fix", "cirunner", "--only", "convbackup"], [("Select?", "a")])
        self.assertIn("a = keep it", out)
        self.assertEqual(self.entries()[0]["state"], "keep")

    def test_delete(self):
        out = self.pty(["--fix", "cirunner", "--only", "convbackup"],
                       [("Select?", "y"), ("action(s): ", "yes\n")])
        self.assertIn("scheduled for", out)
        self.assertEqual(self.backups(), [])
        self.assertIn("deleted (now, --only convbackup)", self.journal())


if __name__ == "__main__":
    unittest.main()
