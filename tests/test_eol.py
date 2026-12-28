"""End-of-life dates: lookup, overrides, and the script that renews them."""

import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from fixture import Cluster
from helpers import ROOT, http_server, load_qmlint, run

Q = load_qmlint()


def eol(oid, version, **info):
    return str((Q.detect_os(dict({"id": oid, "name": oid, "version-id": version}, **info))
                or {}).get("eol"))


def windows(build, name):
    return Q.detect_os({"id": "mswindows", "name": "Microsoft Windows", "pretty-name": name,
                        "kernel-release": str(build),
                        "variant-id": "server" if "Server" in name else "client"})


class TestLookup(unittest.TestCase):
    def test_versions(self):
        for oid, version, want in (
                ("debian", "11", "2026-08-31"), ("debian", "12.5", "2028-06-30"),
                ("ubuntu", "20.04", "2025-05-31"), ("ubuntu", "24.04", "2029-05-31"),
                ("rhel", "9.4", "2032-05-31"), ("rhel", "7.9", "2024-06-30"),
                ("rocky", "8.10", "2029-05-31"), ("almalinux", "10.1", "2035-05-31"),
                ("ol", "8.10", "2029-07-31"), ("centos", "9", "2027-05-31"),
                ("sles", "15.7", "2031-07-31"), ("sles", "15", "2019-12-31"),
                ("alpine", "3.10.2", "2021-05-01"), ("amzn", "2", "2026-06-30"),
                ("freebsd", "14.1", "2028-11-30"),          # OPNsense: only the major version
                # not known: newer than the data, or not in it
                ("sles", "15.9", "None"), ("ubuntu", "99.04", "None"), ("arch", "", "None")):
            self.assertEqual(eol(oid, version), want, (oid, version))

    def test_windows(self):
        for build, name, label, want in (
                (26100, "Windows Server 2025 Standard", "Server 2025", "2034-11-14"),
                (14393, "Windows Server 2016 Standard", "Server 2016", "2027-01-12"),
                (7601, "Windows Server 2008 R2 Standard", "Server 2008 R2", "2020-01-14"),
                (7601, "Windows 7 Professional", "Windows 7", "2020-01-14"),
                (19045, "Windows 10 Pro", "Windows 10", "2025-10-14"),
                (19044, "Windows 10 Enterprise LTSC 2021", "Windows 10", "None"),
                (26100, "Windows 11 Pro", "Windows 11", "None")):
            det = windows(build, name)
            self.assertEqual((det["label"], str(det["eol"])), (label, want))

    def test_only_a_major_version_from_the_tag(self):
        for tag, want in (("ubuntu20", "2025-05-31"), ("ubuntu20.10", "2021-07-22"),
                          ("sles15", "2031-07-31"), ("sles15.4", "2023-12-31"),
                          ("rocky9.4", "2032-05-31"), ("debian", "None")):
            oid, version = Q.tag_os([tag])
            nums = (re.findall(r"\d+", version or "") + ["", ""])[:2]
            self.assertEqual(str(Q.eol_date(oid, *nums)), want, tag)

    def test_other_checks_get_the_major_version(self):
        ct = Q.CT({"vmid": 1, "node": "n"})
        ct.detected, ct.cur, ct.nxt = None, {"tags": "rocky9.4"}, {"tags": "rocky9.4"}
        self.assertEqual(ct.os_id_major(), ("rocky", "9"))      # nesting is decided by it

    def test_data_is_complete(self):
        for (oid, version), date in Q.EOL_DATES.items():
            datetime.date.fromisoformat(date)
            self.assertTrue(oid and version, (oid, version))
        datetime.date.fromisoformat(Q.EOL_DATA_DATE)
        self.assertGreater(len(Q.EOL_DATES), 150)
        for label in Q.WIN_TAGS:
            if label != "Windows 11":
                self.assertIn(("windows", label), Q.EOL_DATES)


class TestOverride(unittest.TestCase):
    def test_config(self):
        with Cluster(single=True) as c:
            conf = os.path.join(c.dir, "eol.conf")
            for key, want in (("debian:12", "2001-01-01"), ("debian:11", None)):
                with open(conf, "w") as f:
                    f.write("[eol]\n%s = 2001-01-01\n" % key)
                out = run(c, "-v", "--config", conf).stdout
                self.assertEqual("Debian 12 is end of life since 2001-01-01" in out,
                                 want is not None, key)

    def test_major_replaces_its_minor_releases(self):
        q = load_qmlint()
        with tempfile.NamedTemporaryFile("w", suffix=".conf") as f:
            f.write("[eol]\nubuntu:20 = 2030-04-23\nubuntu:22.04 = 2032-04-21\n")
            f.flush()
            q.load_config(f.name)
        self.assertEqual(str(q.eol_date("ubuntu", "20", "04")), "2030-04-23")
        self.assertEqual(str(q.eol_date("ubuntu", "22", "04")), "2032-04-21")
        self.assertEqual(str(q.eol_date("ubuntu", "18", "04")), "2023-05-31")


class TestUpdateScript(unittest.TestCase):
    """tools/update-eol.py against a copy of its source."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for name in ("qmlint", "tools/update-eol.py"):
            path = os.path.join(self.tmp, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            shutil.copy(os.path.join(ROOT, name), path)
        self.pages = os.path.join(self.tmp, "pages")
        os.makedirs(self.pages)
        spec = {"__name__": "tool", "__file__": os.path.join(self.tmp, "tools", "update-eol.py")}
        with open(spec["__file__"]) as f:
            exec(compile(f.read(), spec["__file__"], "exec"), spec)
        for oid, pages in spec["PRODUCTS"].items():          # the current data as their pages
            for i, page in enumerate(pages):
                names = dict((v, k) for k, v in spec["WINDOWS"].items())
                self.page(page, [(names.get(v, v), d) for (o, v), d in Q.EOL_DATES.items()
                                 if o == oid and (i == 0 or oid in ("centos", "windows"))])
        srv, self.url = http_server(self.pages)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

    def page(self, name, dates):
        with open(os.path.join(self.pages, name + ".md"), "w") as f:
            f.write("---\ntitle: x\nreleases:\n" + "".join(
                '  - releaseCycle: "%s"\n    releaseDate: 2001-01-01\n    eoas: 2002-01-01\n'
                "    eol: %s # note\n" % x for x in dates) + "---\n\neol: 1999-01-01\n")

    def tool(self, *args, url=None):
        env = dict((k, v) for k, v in os.environ.items() if not k.lower().endswith("_proxy"))
        env["QMLINT_EOL_SOURCE"] = url or self.url
        return subprocess.run([sys.executable, os.path.join(self.tmp, "tools", "update-eol.py")]
                              + list(args), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    def data(self):
        with open(os.path.join(self.tmp, "qmlint"), encoding="utf-8") as f:
            text = f.read()
        return Q._eol_dates(re.search(r'EOL_DATA = """\\\n(.*?)"""', text, re.S).group(1)), text

    def test_up_to_date(self):
        p = self.tool("--check")
        self.assertEqual((p.returncode, p.stdout), (0, "End-of-life data is up to date.\n"),
                         p.stderr)

    def test_change(self):
        self.page("debian", [("13", "2031-01-01"), ("12", "2028-06-30"), ("14", "false")])
        before = self.data()[1]
        p = self.tool("--check")
        self.assertEqual(p.returncode, 1)
        self.assertIn("debian 13: 2030-06-30 -> 2031-01-01", p.stdout)
        self.assertIn("debian 11: 2026-08-31 -> removed", p.stdout)
        self.assertEqual(self.data()[1], before)                      # --check changes nothing
        self.assertEqual(self.tool().returncode, 0)
        dates, text = self.data()
        self.assertEqual(dates[("debian", "13")], "2031-01-01")
        self.assertNotIn(("debian", "14"), dates)
        self.assertEqual(dates[("windows", "Server 2012 R2")], "2023-10-10")
        compile(text, "qmlint", "exec")
        self.assertEqual(self.tool("--check").returncode, 0)

    def test_offline_or_unknown_format_changes_nothing(self):
        before = self.data()[1]
        os.unlink(os.path.join(self.pages, "rhel.md"))
        self.assertEqual(self.tool().returncode, 2)
        self.page("rhel", [])
        p = self.tool()
        self.assertEqual(p.returncode, 2)
        self.assertIn("format changed", p.stderr)
        self.assertEqual(self.data()[1], before)


if __name__ == "__main__":
    unittest.main()
