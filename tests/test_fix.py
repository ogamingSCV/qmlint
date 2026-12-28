"""--fix tests. Every test gets a fresh cluster because fixes change the VM configs."""

import re
import unittest

from fixture import Cluster
from helpers import run


def sets(cluster):
    """{vmid: params} of all config writes."""
    out = {}
    for c in cluster.calls():
        if c["method"] == "set" and c["path"].endswith("/config"):
            vmid = int(c["path"].split("/")[4])
            out.setdefault(vmid, {}).update(c["params"])
    return out


def actions(cluster):
    return [c["path"].rsplit("/", 1)[-1] for c in cluster.calls()
            if c["method"] == "create" and "/status/" in c["path"]]


class FixCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster()

    def tearDown(self):
        self.c.close()


class TestFixPlan(FixCase):
    def test_abort_changes_nothing(self):
        p = run(self.c, "--fix", input="\n")
        self.assertIn("Fix plan", p.stdout)
        self.assertIn("Aborted, nothing changed.", p.stdout)
        self.assertEqual(sets(self.c), {})

    def test_only_exact_yes_applies(self):
        for answer in ("y\n", "YES\n", "ja\n"):
            run(self.c, "--fix", input=answer)
        self.assertEqual(sets(self.c), {})

    def test_apply_all(self):
        p = run(self.c, "--fix", input="yes\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r"Summary: \d+ VM\(s\), \d+ CT\(s\) with \d+ change\(s\)")
        s = sets(self.c)
        dc1 = s[101]
        self.assertEqual(dc1["scsihw"], "virtio-scsi-single")      # no SCSI disks: safe
        self.assertEqual(dc1["sata0"], "local-zfs:vm-101-disk-0,size=60G,discard=on,ssd=1")
        self.assertEqual(dc1["boot"], "order=sata0")
        self.assertEqual(dc1["agent"], "1")
        self.assertEqual(dc1["onboot"], "1")                       # prod tag
        self.assertEqual(dc1["machine"], "pc-i440fx-9.2+pve1")      # pinned to running version
        self.assertEqual(dc1["ide2"], "none,media=cdrom")
        self.assertEqual(s[102]["tags"], "prod;win2k19;dc")         # other tags kept, in order
        self.assertEqual(s[103]["tags"], "debian12;web")
        self.assertNotIn("ssd=1", s[103]["scsi1"])                 # HDD storage
        self.assertEqual(s[108]["onboot"], "0")                    # test tag
        self.assertNotIn(107, s)                                   # compliant VM untouched
        self.assertNotIn("agent", s.get(104, {}))                  # appliance agent already on
        self.assertEqual(actions(self.c), [])                     # no restarts without --now

    def test_running_vm_changes_are_pending_hotplug_immediate(self):
        run(self.c, "--fix", "web01", input="yes\n")
        conf = self.c.conf(103)
        main, pending = conf.split("[PENDING]")
        self.assertIn("tags: debian12;web", main)                  # tags apply immediately
        self.assertIn("scsi1:", pending)                          # disk options pending

    def test_state_after_changes_is_shown(self):
        p = run(self.c, "--fix", "testbox", input="yes\n")
        self.assertIn("State after changes", p.stdout)
        self.assertIn("108 ", p.stdout.split("State after changes")[1])

    def test_scsihw_not_changed_on_windows_scsi_boot(self):
        # turn dc10 into lsi + scsi boot disk: driver risk -> warning, no change
        path = self.c.pve + "/nodes/pve1/qemu-server/102.conf"
        with open(path) as f:
            text = f.read().replace("scsihw: virtio-scsi-pci", "scsihw: lsi")
        with open(path, "w") as f:
            f.write(text)
        p = run(self.c, "--fix", "dc10", input="yes\n")
        self.assertIn("install the vioscsi driver first", p.stdout)
        self.assertNotIn("scsihw", sets(self.c).get(102, {}))


class TestFixSelection(FixCase):
    def test_only_categories(self):
        run(self.c, "--fix", "--only", "discard", input="yes\n")
        s = sets(self.c)
        self.assertEqual(sorted(s), [101, 102, 201])
        for params in s.values():
            self.assertTrue(all("discard=on" in v for v in params.values()), params)

    def test_only_menu(self):
        p = run(self.c, "--fix", "--only", input="tag\n\n")
        self.assertIn("Fix categories", p.stdout)
        self.assertRegex(p.stdout, r"tag\s+OS/runtime/VLAN tags and canonical order\s+2 guest\(s\)")
        self.assertIn("Only: tag", p.stdout)
        self.assertEqual(sets(self.c), {})                          # aborted at 'yes'

    def test_skip(self):
        run(self.c, "--fix", "--skip", "tag,onboot", input="yes\n")
        for params in sets(self.c).values():
            self.assertNotIn("tags", params)
            self.assertNotIn("onboot", params)

    def test_unknown_category(self):
        p = run(self.c, "--fix", "--only", "nonsense")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Unknown --only", p.stderr)

    def test_interactive_accept_some(self):
        # dc10 -i --only discard,tag: needed changes are discard, tag -> accept discard only
        p = run(self.c, "--fix", "dc10", "-i", "--only", "discard,tag", input="y\nn\nyes\n")
        self.assertIn("NEEDED", p.stdout)
        self.assertEqual(sets(self.c), {102: {"scsi0": "local-zfs:vm-102-disk-0,size=80G,discard=on"}})

    def test_interactive_dependency(self):
        # declining the controller switch skips the dependent iothread change
        p = run(self.c, "--fix", "dc10", "-i", "--only", "scsihw,iothread", input="n\n")
        self.assertIn("skipped: needs 'scsihw: virtio-scsi-pci → virtio-scsi-single'", p.stdout)

    def test_interactive_quit(self):
        p = run(self.c, "--fix", "-i", input="q\n")
        self.assertIn("Stopped asking", p.stdout)
        self.assertEqual(sets(self.c), {})


class TestFixPromptCategories(FixCase):
    def test_every_change_shows_the_old_and_the_new_value(self):
        with Cluster() as c:
            plan = run(c, "--fix", input="no\n").stdout.split("Fix plan")[1]
        changes = re.findall(r"(?m)^ +\S \[(\w+)\] +(.*)$", plan)
        self.assertGreater(len(set(k for k, _ in changes)), 15)
        for category, text in changes:
            self.assertRegex(text, r"\S: \S.* → \S", category)
        self.assertIn(("discard", "sata0: discard off (default) → on"), changes)

    def test_plan_shows_categories(self):
        p = run(self.c, "--fix", "dc1", input="\n")
        self.assertRegex(p.stdout, r"\+ \[onboot\]\s+onboot: no → yes")
        self.assertRegex(p.stdout, r"\+ \[cdrom\]\s+ide2: \S+ → empty")
        self.assertIn("category names (e.g. ", p.stdout)

    def test_only_typed_categories_applied(self):
        p = run(self.c, "--fix", "dc1", input="onboot, cdrom\n")
        self.assertIn("Applying only onboot, cdrom: 1 VM(s) with 2 change(s)", p.stdout)
        self.assertEqual(sets(self.c), {101: {"onboot": "1", "ide2": "none,media=cdrom"}})

    def test_category_not_in_plan_aborts(self):
        p = run(self.c, "--fix", "dc1", input="onboot,keyctl\n")
        self.assertIn("Not in this plan: keyctl", p.stdout)
        self.assertEqual(sets(self.c), {})

    def test_now_skips_restart_for_immediate_selection(self):
        p = run(self.c, "--fix", "dc10", "--now", input="tag\nyes\n")
        self.assertIn("--now: no restart needed for this selection.", p.stdout)
        self.assertEqual(sets(self.c), {102: {"tags": "prod;win2k19;dc"}})
        self.assertEqual(actions(self.c), [])


class TestFixNow(FixCase):
    def test_now_restarts_running_vm(self):
        p = run(self.c, "--fix", "dc10", "--only", "discard", "--now", input="yes\nyes\n")
        self.assertIn("WARNING: --now will SHUT DOWN", p.stdout)
        self.assertEqual(actions(self.c), ["shutdown", "start"])
        self.assertIn("discard=on", self.c.conf(102).split("[PENDING]")[0])

    def test_now_second_confirmation_required(self):
        run(self.c, "--fix", "dc10", "--only", "discard", "--now", input="yes\nno\n")
        self.assertEqual(actions(self.c), [])
        self.assertIn("[PENDING]", self.c.conf(102))

    def test_now_requires_fix(self):
        p = run(self.c, "--now")
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
