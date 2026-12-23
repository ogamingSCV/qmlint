"""CPU type rules: x86-64 levels per node, host CPU, nested virtualisation, RHEL 10."""

import os
import unittest

from fixture import CPU_FLAGS, Cluster
from helpers import details, load_qmlint, run

Q = load_qmlint()
V4 = set(CPU_FLAGS["pve1"].split())
V3 = set(CPU_FLAGS["pve2"].split())
SINGLE = ({"n1": V4}, 1)
SAME = ({"n1": V3, "n2": V3}, 2)
DIFF = ({"n1": V4, "n2": V3}, 2)
UNKNOWN = ({"n1": V4, "n2": None}, 2)


def verdict(cpu, nodes=SINGLE, nested=False, win=False, rhel10=False, movable=True,
            node="n1", models=None):
    txt, out, info = Q.cpu_verdict(cpu, nested, win, rhel10, movable, node, nodes[0],
                                   nodes[1], models)
    sev = Q.BAD if any(s == Q.BAD for s, _ in out) else Q.OPT if out else Q.OK
    return sev, txt, " | ".join(m for _, m in out)


class TestLevels(unittest.TestCase):
    def test_flag_levels(self):
        self.assertEqual(Q.cpu_level(V4), 3)
        self.assertEqual(Q.cpu_level(V3), 2)
        self.assertEqual(Q.cpu_level(V3 - {"avx2"}), 1)
        self.assertEqual(Q.cpu_level(V3 - {"avx2", "aes"}), 0)
        self.assertEqual(Q.cpu_level({"sse2"}), -1)

    def test_same_cpu(self):
        self.assertTrue(Q.nodes_same_cpu(SAME[0]))
        self.assertFalse(Q.nodes_same_cpu(DIFF[0]))
        self.assertIsNone(Q.nodes_same_cpu(UNKNOWN[0]))

    def test_rhel10_detection(self):
        self.assertTrue(Q.is_rhel10({"id": "rhel", "major": "10"}, []))
        self.assertTrue(Q.is_rhel10({"id": "almalinux", "major": "10"}, []))
        self.assertFalse(Q.is_rhel10({"id": "rocky", "major": "9"}, []))
        self.assertFalse(Q.is_rhel10({"id": "debian", "major": "13"}, []))
        self.assertTrue(Q.is_rhel10(None, ["prod", "rocky10"]))
        self.assertTrue(Q.is_rhel10(None, ["rhel10.1"]))
        self.assertFalse(Q.is_rhel10(None, ["rhel9"]))
        self.assertFalse(Q.is_rhel10(None, ["rhel9.10"]))


class TestRulesWithoutNested(unittest.TestCase):
    def test_legacy_is_bad_everywhere(self):
        for nodes in (SINGLE, SAME, DIFF):
            sev, txt, msg = verdict(None, nodes)
            self.assertEqual(sev, Q.BAD)
            self.assertEqual(txt, "kvm64*")
            self.assertIn("default, not set", msg)

    def test_v2_optional(self):
        sev, _, msg = verdict("x86-64-v2")
        self.assertEqual(sev, Q.OPT)
        self.assertIn("-> x86-64-v4", msg)          # highest level the node supports
        self.assertEqual(verdict("x86-64-v2,flags=+aes")[0], Q.OK)

    def test_levels_ok(self):
        for ct in ("x86-64-v2-AES", "x86-64-v3", "x86-64-v4"):
            self.assertEqual(verdict(ct)[0], Q.OK, ct)
            if ct != "x86-64-v4":                    # SAME nodes only reach v3
                self.assertEqual(verdict(ct, SAME)[0], Q.OK, ct)

    def test_named_ok(self):
        for nodes in (SINGLE, SAME, DIFF):
            self.assertEqual(verdict("Skylake-Server", nodes)[0], Q.OK)

    def test_host_single_node(self):
        self.assertEqual(verdict("host")[0], Q.OK)
        sev, _, msg = verdict("host", win=True)
        self.assertEqual(sev, Q.OPT)
        self.assertIn("VBS", msg)

    def test_host_same_cpus(self):
        self.assertEqual(verdict("host", SAME)[0], Q.OK)
        self.assertEqual(verdict("host", SAME, win=True)[0], Q.OPT)

    def test_host_different_cpus(self):
        sev, _, msg = verdict("host", DIFF, movable=True)
        self.assertEqual(sev, Q.BAD)
        self.assertIn("node CPUs differ (n1 v4 · n2 v3)", msg)
        self.assertIn("use x86-64-v3", msg)
        sev, _, msg = verdict("host", DIFF, movable=False)
        self.assertEqual(sev, Q.OPT)
        self.assertIn("would fail if the disks ever move", msg)

    def test_host_unknown_node(self):
        sev, _, msg = verdict("host", UNKNOWN)
        self.assertEqual(sev, Q.OPT)
        self.assertIn("could not compare", msg)

    def test_level_not_supported_on_every_node(self):
        sev, _, msg = verdict("x86-64-v4", DIFF, movable=True)
        self.assertEqual(sev, Q.BAD)
        self.assertIn("not supported on node n2 -> x86-64-v3", msg)
        sev, _, msg = verdict("x86-64-v4", DIFF, movable=False)
        self.assertEqual(sev, Q.OPT)
        sev, _, msg = verdict("x86-64-v4", DIFF, movable=False, node="n2")
        self.assertEqual(sev, Q.BAD)
        self.assertIn("cannot start there", msg)
        self.assertEqual(verdict("x86-64-v3", DIFF)[0], Q.OK)


class TestRulesNested(unittest.TestCase):
    def test_levels_need_nested_flag(self):
        for ct in ("x86-64-v2", "x86-64-v2-AES", "x86-64-v3"):
            sev, _, msg = verdict(ct, nested=True)
            self.assertEqual(sev, Q.BAD, ct)
            self.assertIn("does not pass on the virtualisation extensions", msg)
        sev, txt, _ = verdict("x86-64-v3,flags=+nested-virt", nested=True)
        self.assertEqual(sev, Q.OK)
        self.assertEqual(txt, "v3+n")

    def test_hint_keeps_level(self):
        _, _, msg = verdict("x86-64-v2-AES", nested=True)
        self.assertIn("-> x86-64-v2-AES,flags=+nested-virt", msg)
        _, _, msg = verdict("x86-64-v2", nested=True)
        self.assertIn("-> x86-64-v4,flags=+nested-virt", msg)

    def test_named_needs_flag(self):
        self.assertEqual(verdict("EPYC-Rome", nested=True)[0], Q.BAD)
        self.assertEqual(verdict("EPYC-Rome,flags=+nested-virt", nested=True)[0], Q.OK)

    def test_host_nested(self):
        self.assertEqual(verdict("host", nested=True)[0], Q.OK)
        self.assertEqual(verdict("host", nested=True, win=True)[0], Q.OK)    # VBS wanted
        self.assertEqual(verdict("host", SAME, nested=True, win=True)[0], Q.OK)
        sev, _, msg = verdict("host", DIFF, nested=True, movable=True)
        self.assertEqual(sev, Q.BAD)
        self.assertIn("use x86-64-v3,flags=+nested-virt", msg)
        self.assertEqual(verdict("host", DIFF, nested=True, movable=False)[0], Q.OPT)

    def test_custom_model(self):
        models = {"nest3": {"flags": "+vmx;+aes", "reported-model": "x86-64-v3"},
                  "plain": {"reported-model": "kvm64"}}
        sev, txt, _ = verdict("custom-nest3", nested=True, models=models)
        self.assertEqual(sev, Q.OK)
        self.assertEqual(txt, "c:nest3+n")
        self.assertEqual(verdict("custom-plain", models=models)[0], Q.BAD)
        self.assertEqual(verdict("custom-nest3", DIFF, models=models)[0], Q.OK)


class TestRhel10(unittest.TestCase):
    def test_needs_v3(self):
        for ct in ("x86-64-v2", "x86-64-v2-AES"):
            sev, _, msg = verdict(ct, rhel10=True)
            self.assertEqual(sev, Q.BAD, ct)
            self.assertIn("RHEL 10 family needs x86-64-v3", msg)
        for ct in ("x86-64-v3", "x86-64-v4", "host", "Skylake-Server"):
            self.assertEqual(verdict(ct, rhel10=True)[0], Q.OK, ct)

    def test_old_nodes_suggest_host(self):
        old = ({"n1": V3 - {"avx2"}}, 1)
        _, _, msg = verdict("x86-64-v2-AES", old, rhel10=True)
        self.assertIn("-> host", msg)


class TestReportCpu(unittest.TestCase):
    def test_node_cpus_and_cache(self):
        with Cluster() as c:
            r = run(c, "-v")
            self.assertIn("Node CPUs: pve1 v4 · pve2 v3  (differ · highest common level v3)",
                          r.stdout)
            self.assertNotIn("get /nodes/pve2/status", c.api_calls())      # flags via SSH
            os.remove(os.path.join(c.cache, "cpu.json"))
            run(c, "--no-ssh")
            self.assertIn("get /nodes/pve2/status", c.api_calls())
            calls = len(c.api_calls())
            run(c, "--no-ssh")
            self.assertNotIn("get /nodes/pve2/status", c.api_calls()[calls:])   # cached
            calls = len(c.api_calls())
            run(c, "--no-ssh", "--refresh")
            self.assertIn("get /nodes/pve2/status", c.api_calls()[calls:])

    def test_single_node_no_api_call(self):
        with Cluster(single=True) as c:
            r = run(c)
            self.assertNotIn("Node CPUs", r.stdout)
            # no CPU query (on macOS the VM list still needs /cluster/resources: no /proc)
            self.assertFalse([x for x in c.api_calls() if x.endswith("/status")])

    def test_nested_tag(self):
        with Cluster() as c:
            p = os.path.join(c.pve, "nodes", "pve1", "qemu-server", "105.conf")
            with open(p) as f:
                conf = f.read()
            with open(p, "w") as f:
                f.write(conf.replace("tags: freebsd14", "tags: freebsd14;nested"))
            d = details(run(c, "-v").stdout, 105)
            self.assertIn("tagged 'nested', but CPU type x86-64-v2-AES", d)
            self.assertIn("-> x86-64-v2-AES,flags=+nested-virt", d)
            with open(p, "w") as f:
                f.write(conf.replace("tags: freebsd14", "tags: freebsd14;nested").replace(
                    "cpu: x86-64-v2-AES", "cpu: x86-64-v2-AES,flags=+nested-virt"))
            out = run(c, "-v").stdout
            self.assertNotIn("tagged 'nested'", details(out, 105))
            self.assertIn("v2-AES+n", out)


if __name__ == "__main__":
    unittest.main()
