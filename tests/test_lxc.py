"""Containers: collection (local /proc, ZFS subvol, SSH), checks, table, show, filters."""

import json
import os
import re
import unittest

from fixture import Cluster
from helpers import details, load_qmlint, row, run

Q = load_qmlint()


class TestCtReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()
        p = run(cls.c, "-v", "--wide")
        cls.rc, cls.out, cls.err = p.returncode, p.stdout, p.stderr

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_table_and_counts(self):
        self.assertEqual(self.rc, 0, self.err)
        self.assertIn("── Containers (11)", self.out)
        self.assertIn("11 CTs:", self.out)
        self.assertIsNone(row(self.out, 399))                       # template
        for h in ("Priv", "Features", "Runtime", "Mounts", "Raw"):
            self.assertIn(h, self.out)

    def test_compliant(self):
        self.assertIn("✓ OK", row(self.out, 300))
        self.assertIn("Debian 12", row(self.out, 300))
        self.assertIn("✓ OK", row(self.out, 309))                   # Alpine: no nesting needed
        self.assertIn("Alpine 3.25", row(self.out, 309))

    def test_os_via_symlinks(self):
        self.assertIn("Debian 12", row(self.out, 300))               # relative symlink
        self.assertIn("Ubuntu 24.04", row(self.out, 301))            # absolute symlink

    def test_docker_and_mount_backup(self):
        d = details(self.out, 301)
        self.assertIn("Docker found, but keyctl=1 missing -> features: nesting=1,keyctl=1", d)
        self.assertIn("mp0 (local-zfs:subvol-301-disk-1 -> /var/lib/docker) not in backup", d)
        self.assertIn("mp0✗", row(self.out, 301))

    def test_privileged_docker(self):
        d = details(self.out, 307)
        self.assertIn("privileged container -> unprivileged", d)
        self.assertIn("Docker in a privileged CT -> make it unprivileged, then features: "
                      "nesting=1,keyctl=1", d)

    def test_remote_ct_via_ssh(self):
        d = details(self.out, 302)
        self.assertIn("data via SSH", d)
        self.assertIn("Debian 12", row(self.out, 302))
        self.assertIn("bind mount /mnt/media -> /media without shared=1", d)
        self.assertIn("· raw lxc.cgroup2.devices.allow: c 226:* rwm -> PVE 8+: dev0: "
                      "/dev/dri/renderD128", d)
        self.assertIn("custom UID mapping", d)
        self.assertIn("dev map", row(self.out, 302))

    def test_privileged_nesting_eol_raw_security(self):
        d = details(self.out, 303)
        for s in ("Debian 11 is end of life", "privileged container",
                  "nesting=1 on a privileged CT", "AppArmor off", "keeps all capabilities",
                  "dev0: /dev/net/tun"):
            self.assertIn(s, d)
        self.assertIn("aa~ cap~ dev", row(self.out, 303))

    def test_stopped_on_zfs_reads_subvol(self):
        d = details(self.out, 304)
        self.assertIn("OS read from the ZFS subvol", d)
        self.assertIn("(shared=1, storage 'nas' is shared)", d)
        self.assertIn("Debian 12", row(self.out, 304))
        self.assertIn("bind~", row(self.out, 304))

    def test_stopped_not_readable_uses_tag(self):
        r = row(self.out, 305)
        self.assertIn("? stopped", r)
        d = details(self.out, 305)
        self.assertIn("OS unknown (stopped) - the OS tag says centos 7, end of life", d)
        self.assertIn("not included in any enabled backup job", d)

    def test_unmanaged(self):
        r = row(self.out, 306)
        self.assertIn("unmanaged", r)
        self.assertIn("✓ OK", r)

    def test_lock_and_ha_local_rootfs(self):
        r = row(self.out, 310)
        self.assertIn("▶L", r)
        d = details(self.out, 310)
        self.assertIn("locked 'backup' - left over from an aborted job? -> pct unlock 310", d)
        self.assertIn("HA-managed, but volumes on local storage (local-zfs)", d)
        self.assertIn("S: L = locked", self.out)

    def test_ostype_unused_pending(self):
        d = details(self.out, 311)
        self.assertIn("OSType 'ubuntu' does not match Debian 12 -> 'debian'", d)
        self.assertIn("unused0: local-zfs:subvol-311-disk-1", d)
        self.assertIn("⟳ pending: memory", d)
        self.assertIn("+1u", row(self.out, 311))


class TestCtModes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_filters(self):
        out = run(self.c, "--ct").stdout
        self.assertIn("Containers (11)", out)
        self.assertNotIn("── Windows", out)
        out = run(self.c, "--vm").stdout
        self.assertNotIn("Containers", out)
        self.assertIn("── Windows", out)

    def test_target_by_name(self):
        out = run(self.c, "jellyfin", "dc1").stdout
        self.assertIsNotNone(row(out, 302))
        self.assertIsNotNone(row(out, 101))
        self.assertIsNone(row(out, 300))

    def test_show_ct(self):
        out = run(self.c, "show", "vpn").stdout
        for s in ("vpn  (CT 303 · pve2 · running · privileged)", "Raw config",
                  "lxc.apparmor.profile: unconfined", "✗ Unprivileged CT", "~ Raw LXC config",
                  "→ manual, see: qmlint explain priv"):
            self.assertIn(s, out)
        for k in Q.CT_CHECK_KEYS:
            self.assertIn(Q.CHECK_INFO[k][0], out, k)

    def test_fix_hints_in_show(self):
        out = run(self.c, "show", "docker1").stdout
        self.assertIn("→ qmlint --fix docker1 --only mpbackup", out)
        self.assertIn("→ qmlint --fix docker1 --only keyctl", out)
        self.assertIn("qmlint --fix --only mpbackup", run(self.c, "explain", "mpbackup").stdout)

    def test_ignore_check(self):
        conf = os.path.join(self.c.dir, "q.conf")
        with open(conf, "w") as f:
            f.write("[checks]\nignore = priv, raw\n")
        d = details(run(self.c, "-v", "--config", conf).stdout, 303)
        self.assertNotIn("privileged container", d)
        self.assertNotIn("AppArmor off", d)

    def test_explain_ct_checks(self):
        out = run(self.c, "explain").stdout
        self.assertIn("Containers", out)
        self.assertIn("mpbackup", out)
        self.assertIn("backup=1", run(self.c, "explain", "mpbackup").stdout)


class TestCtFix(unittest.TestCase):
    def test_plan_and_apply(self):
        with Cluster() as c:
            p = run(c, "--ct", "--fix", input="yes\n")
            self.assertEqual(p.returncode, 0, p.stderr)
            plan = p.stdout[p.stdout.index("═══ Fix plan"):]
            for cat, s in (("mpbackup", "mp0: backup off (default) → on (local-zfs:"
                                        "subvol-301-disk-1, /var/lib/docker)"),
                           ("keyctl", "features: nesting=1 → nesting=1,keyctl=1 (Docker)"),
                           ("ostype", "ostype: ubuntu → debian (Debian 12)"),
                           ("onboot", "onboot: no → yes")):
                self.assertRegex(plan, r"\+ \[%s\]\s+%s" % (cat, re.escape(s)))
            for s in ("! privileged CT - convert with --only unpriv",
                      "CT is running: most changes become pending until a restart",
                      "Summary: 3 CT(s) with 4 change(s)"):
                self.assertIn(s, plan)
            sets = dict((x["path"], x["params"]) for x in c.calls() if x["method"] == "set")
            self.assertEqual(sets["/nodes/pve1/lxc/301/config"], {
                "features": "nesting=1,keyctl=1",
                "mp0": "local-zfs:subvol-301-disk-1,mp=/var/lib/docker,size=50G,backup=1"})
            self.assertEqual(sets["/nodes/pve1/lxc/311/config"], {"ostype": "debian"})
            self.assertEqual(sets["/nodes/pve1/lxc/305/config"], {"onboot": "1"})
            self.assertNotIn("/nodes/pve2/lxc/303/config", sets)          # privileged: manual
            self.assertIn("[pve:pending]", c.conf(301))                     # running: pending
            self.assertIn("ubuntu→debian", p.stdout)                       # state after: pending

    def test_nesting_fix_and_abort(self):
        with Cluster() as c:
            path = os.path.join(c.pve, "nodes", "pve1", "lxc", "300.conf")
            with open(path) as f:
                conf = f.read()
            with open(path, "w") as f:
                f.write(conf.replace("features: nesting=1\n", ""))
            p = run(c, "--fix", "dns01", "--only", "nesting", input="no\n")
            self.assertRegex(p.stdout, r"\+ \[nesting\]\s+features: \(none\) → nesting=1 \(Debian 12\)")
            self.assertIn("Aborted, nothing changed.", p.stdout)
            self.assertEqual([x for x in c.calls() if x["method"] == "set"], [])

    def test_now_restarts_ct(self):
        with Cluster() as c:
            p = run(c, "--fix", "docker1", "--now", "--shutdown-timeout", "5",
                    input="yes\nyes\n", timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("--now: CT will be SHUT DOWN and STARTED", p.stdout)
            paths = [x["path"] for x in c.calls()]
            self.assertEqual(paths, ["/nodes/pve1/lxc/301/config",
                                     "/nodes/pve1/lxc/301/status/shutdown",
                                     "/nodes/pve1/lxc/301/status/start"])
            self.assertNotIn("[pve:pending]", c.conf(301))                # applied on start
            self.assertIn("backup=1", c.conf(301))


class TestCtNodes(unittest.TestCase):
    def test_ssh_failure_falls_back(self):
        with Cluster() as c:
            p = run(c, "-v", env={"QMLINT_TEST_SSH_FAIL": "pve2"})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("pve2: SSH failed (Host key verification failed.) - used the API",
                          p.stderr)
            self.assertIn("? no SSH", row(p.stdout, 302))
            self.assertIn("Windows 11", row(p.stdout, 107))            # VM agent via API

    def test_offline_node(self):
        with Cluster() as c:
            with open(os.path.join(c.pve, ".members"), "w") as f:
                json.dump({"nodelist": {"pve1": {"online": 1, "ip": "10.0.0.1"},
                                        "pve2": {"online": 0, "ip": "10.0.0.2"}}}, f)
            p = run(c)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("pve2 offline", p.stderr)
            self.assertEqual(c.ssh_calls(), [])
            self.assertIn("? node offline", row(p.stdout, 302))
            self.assertIn("node offline", row(p.stdout, 107))

    def test_single_node(self):
        with Cluster(single=True) as c:
            p = run(c, "-v")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("Containers (8)", p.stdout)
            self.assertEqual(c.ssh_calls(), [])


class TestCtUnits(unittest.TestCase):
    def test_os_release(self):
        info = Q.parse_os_release('NAME="Rocky Linux"\nID="rocky"\nVERSION_ID="9.4"\n'
                                  'PRETTY_NAME="Rocky Linux 9.4 (Blue Onyx)"\n# x\n')
        det = Q.detect_os(info)
        self.assertEqual((det["label"], det["tag"], det["id"], det["major"]),
                         ("Rocky 9.4", "rocky9.4", "rocky", "9"))

    def test_in_root_keeps_absolute_links_inside(self):
        import tempfile
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "etc"))
        os.makedirs(os.path.join(root, "usr", "lib"))
        os.symlink("/usr/lib/os-release", os.path.join(root, "etc", "os-release"))
        self.assertEqual(Q.in_root(root, "etc/os-release"),
                         os.path.join(root, "usr", "lib", "os-release"))

    def test_mounts(self):
        m = Q.ct_mounts({"mp1": "/mnt/x,mp=/x,shared=1", "mp0": "local:vol,mp=/a,backup=1",
                         "mp2": "/dev/sdb,mp=/b", "rootfs": "local:root"})
        self.assertEqual([(k, kind) for k, _, _, kind in m],
                         [("mp0", "volume"), ("mp1", "bind"), ("mp2", "device")])

    def test_raw_hints(self):
        self.assertEqual(Q.raw_hint("lxc.apparmor.profile", "unconfined")[:2], (Q.OPT, "aa"))
        self.assertEqual(Q.raw_hint("lxc.cap.drop", "")[:2], (Q.OPT, "cap"))
        self.assertEqual(Q.raw_hint("lxc.idmap", "u 0 100000 1000")[:2], (None, "map"))
        self.assertIn("/dev/net/tun", Q.raw_hint("lxc.cgroup2.devices.allow", "c 10:200 rwm")[2])
        self.assertEqual(Q.raw_hint("lxc.environment", "X=1")[:2], (None, "raw"))
        # Docker workaround: hides AppArmor - not a device
        h = Q.raw_hint("lxc.mount.entry",
                       "/dev/null sys/module/apparmor/parameters/enabled none bind 0 0")
        self.assertEqual(h[:2], (Q.OPT, "aa"))
        self.assertNotIn("devN", h[2])
        self.assertEqual(Q.raw_hint("lxc.mount.entry", "/dev/null proc/x none bind")[:2],
                         (None, "mask"))
        self.assertEqual(Q.raw_hint("lxc.mount.entry", "/srv/data srv/data none bind")[:2],
                         (Q.OPT, "mnt"))
        self.assertIn("renderD128", Q.raw_hint("lxc.mount.entry",
                                               "/dev/dri dev/dri none bind,optional")[2])

    def test_tag_os(self):
        self.assertEqual(Q.tag_os(["prod", "centos7"]), ("centos", "7"))
        self.assertEqual(Q.tag_os(["alma9"]), ("almalinux", "9"))
        self.assertEqual(Q.tag_os(["web"]), (None, None))


if __name__ == "__main__":
    unittest.main()
