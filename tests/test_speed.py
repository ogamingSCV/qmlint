"""Fewer pvesh calls (reading /etc/pve), storage media cache, agent timeout."""

import os
import tempfile
import unittest

import fakes
from fixture import Cluster
from helpers import details, load_qmlint, row, run

LINUX = os.path.isdir("/proc/self")        # not on macOS


def api_reads(cluster):
    return [c for c in cluster.api_calls() if c.startswith("get ")]


class TestPveFiles(unittest.TestCase):
    def setUp(self):
        self.q = load_qmlint()
        self.tmp = tempfile.mkdtemp()
        self.q.PVE_DIR = self.tmp

    def write(self, name, text):
        with open(os.path.join(self.tmp, name), "w") as f:
            f.write(text)

    def test_section_config_flags_and_values(self):
        secs = self.q.parse_section_config("zfspool: local-zfs\n\tpool rpool/data\n\tsparse\n"
                                           "\tcontent images,rootdir\n\n# comment\ndir: x\n")
        self.assertEqual(secs[0], {"_type": "zfspool", "_id": "local-zfs", "pool": "rpool/data",
                                   "sparse": "1", "content": "images,rootdir"})
        self.assertEqual(secs[1]["_id"], "x")
        with self.assertRaises(ValueError):
            self.q.parse_section_config("garbage line\n")

    def test_backup_jobs_from_jobs_cfg_and_cron(self):
        self.write("jobs.cfg", "vzdump: a\n\tall 1\n\texclude 108\n\nrealm-sync: s\n"
                               "\tschedule daily\n\nvzdump: b\n\tpool infra\n\tenabled 0\n")
        self.write("vzdump.cron", "PATH=/usr/bin\n0 1 * * 6 root vzdump 100 101 --mode snapshot "
                                  "--quiet --storage nas\n")
        jobs = self.q.read_backup_jobs()
        self.assertEqual([j["id"] for j in jobs], ["a", "b", "cron-1"])
        self.assertEqual(jobs[0]["exclude"], "108")
        self.assertEqual(jobs[2]["vmid"], "100,101")
        self.assertEqual(jobs[2]["quiet"], "1")
        self.assertEqual(jobs[2]["storage"], "nas")

    def test_no_job_files_means_no_jobs(self):
        self.assertEqual(self.q.read_backup_jobs(), [])

    def test_pools(self):
        self.write("user.cfg", "user:root@pam:1:0::::::\npool:infra:Infra:101,102::\n"
                               "pool:empty::::\n")
        self.assertEqual(self.q.read_pools(), {101: "infra", 102: "infra"})

    def test_agent_timeout_short(self):
        import inspect
        self.assertLessEqual(inspect.signature(self.q.qga_call).parameters["timeout"].default, 0.8)


class TestApiCalls(unittest.TestCase):
    def test_multi_node_over_ssh(self):
        """Other nodes over SSH: no API call at all."""
        with Cluster() as c:
            p = run(c)
            self.assertEqual(p.returncode, 0, p.stderr)
            reads = api_reads(c)
            self.assertEqual(reads, [])
            self.assertEqual(len(c.ssh_calls()), 1)                         # one per node
            self.assertRegex(p.stderr, r"pve2 [\d.]+s ssh, no API call")

    def test_multi_node_api_fallback(self):
        with Cluster() as c:
            for env in ({"QMLINT_TEST_SSH_FAIL": "pve2"}, None):
                p = run(c, "--no-ssh") if env is None else run(c, env=env)
                self.assertEqual(p.returncode, 0, p.stderr)
            reads = api_reads(c)
            self.assertEqual(reads.count("get /cluster/resources"), 2)
            self.assertIn("get /nodes/pve2/qemu/201/agent/get-osinfo", reads)
            self.assertFalse([r for r in reads if "/nodes/pve1/" in r], reads)   # local: no API
            self.assertNotIn("get /storage", reads)
            self.assertNotIn("get /cluster/backup", reads)
            self.assertFalse([r for r in reads if "/nodes/pve1/" in r], reads)   # local: no API

    @unittest.skipUnless(LINUX, "needs the real /proc")
    def test_real_process_with_deleted_binary(self):
        q, tmp = load_qmlint(), tempfile.mkdtemp()
        q.RUN_DIR = tmp
        p = fakes.spawn_deleted_binary(tmp, 77)
        try:
            with open(os.path.join(tmp, "77.pid"), "w") as f:
                f.write(str(p.pid))
            self.assertEqual(q.local_vm_status(77), "running")
            self.assertTrue(q.local_qemu_outdated(77))
        finally:
            p.kill()
            p.wait()
        self.assertEqual(q.local_vm_status(77), "stopped")

    def test_without_proc_the_api_is_asked(self):
        with Cluster() as c:
            p = run(c, env={"QMLINT_PROC_DIR": os.path.join(c.dir, "none")})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(api_reads(c)[0], "get /cluster/resources")

    def test_single_node_without_any_api_call(self):
        with Cluster(single=True) as c:
            p = run(c, "-v")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(api_reads(c), [])
            self.assertIn("no API call", p.stderr)
            self.assertIn("Collected 8 VMs, 8 CTs on 1 node in", p.stderr)
            self.assertIn("stopped", row(p.stdout, 108))           # stale pid file
            self.assertIn("Server 2019", row(p.stdout, 102))       # running, agent asked
            self.assertIsNone(row(p.stdout, 900))                  # template from config
            self.assertIn("not included in any enabled backup job", details(p.stdout, 108))

    def test_falls_back_to_api_without_files(self):
        with Cluster(files=False) as c:
            p = run(c, "-v")
            self.assertEqual(p.returncode, 0, p.stderr)
            reads = api_reads(c)
            self.assertIn("get /storage", reads)
            self.assertIn("get /cluster/backup", reads)
            self.assertIn("not included in any enabled backup job", details(p.stdout, 108))


class TestSelectionLimitsCollection(unittest.TestCase):
    """--vm / --ct / targets are applied before the slow part of the collection."""

    def test_targets_on_one_node(self):
        with Cluster() as c:
            run(c)                                              # fills the CPU flag cache
            n = len(c.ssh_calls())
            p = run(c, "dc1", "smtp")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("Collected 1 VM, 1 CT (of 21 guests) on 1 node", p.stderr)
            self.assertEqual(c.ssh_calls()[n:], [])              # pve2 not contacted
            self.assertIn("dc1 -> 101 dc1.example.com", p.stderr)

    def test_ct_only_skips_vm_work(self):
        with Cluster() as c:
            p = run(c, "--ct", "-v")
            self.assertIn("Collected 11 CTs (of 21 guests) on 2 nodes", p.stderr)
            self.assertNotIn("Storage media:", p.stdout)        # no VM disks to probe
            self.assertNotIn("Node CPUs", p.stdout)
            self.assertEqual(api_reads(c), [])

    def test_cpu_flags_still_complete_for_vm_selection(self):
        with Cluster() as c:
            p = run(c, "testbox", "-v")                         # VM on pve1 only, no cache
            self.assertEqual(len(c.ssh_calls()), 1)             # pve2: CPU flags only
            self.assertIn("node CPUs differ (pve1 v4 · pve2 v3)", details(p.stdout, 108))


class TestMediaCache(unittest.TestCase):
    def test_cache_reused_refreshed_and_invalidated(self):
        with Cluster() as c:
            p = run(c, "-v")
            self.assertIn("local-zfs@pve1       ssd    zpool rpool\n", p.stdout)
            self.assertTrue(os.path.exists(os.path.join(c.cache, "media.json")))
            p = run(c, "-v")
            self.assertIn("zpool rpool (cached)", p.stdout)
            self.assertIn("Ceph OSD classes (cached)", p.stdout)
            p = run(c, "-v", "--refresh")
            self.assertNotIn("(cached)", p.stdout)
            # changing a storage definition invalidates only that entry
            with open(os.path.join(c.pve, "storage.cfg")) as f:
                text = f.read().replace("\tpool tank\n", "\tpool tank\n\tblocksize 16k\n")
            with open(os.path.join(c.pve, "storage.cfg"), "w") as f:
                f.write(text)
            p = run(c, "-v")
            self.assertIn("hddpool@pve1         hdd    zpool tank\n", p.stdout)
            self.assertIn("zpool rpool (cached)", p.stdout)

    def test_unwritable_cache_does_not_fail(self):
        with Cluster() as c:
            p = run(c, env={"QMLINT_CACHE_DIR": "/proc/qmlint-no-such-dir"})
            self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main()
