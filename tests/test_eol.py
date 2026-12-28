"""End-of-life dates: lookup, overrides, and the script that renews them."""

import datetime
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fixture import Cluster
from helpers import ROOT, details, http_server, load_qmlint, run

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


class SupportCase(unittest.TestCase):
    def setUp(self):
        for table in (Q.SUPPORT, Q.EOL_DATES):
            p = patch.dict(table)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(Q.EOL_OWN.clear)

    def config(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".conf") as f, \
                patch("sys.stderr", new=io.StringIO()) as err:
            f.write("[eol]\n" + text)
            f.flush()
            Q.load_config(f.name)
        return err.getvalue()

    def check(self, version, day, oid="rhel", name="Red Hat Enterprise Linux"):
        """[(check, symbol, text)] on a day"""
        det = Q.detect_os({"id": oid, "name": name, "version-id": version})
        cell, found = Q.os_support(det, datetime.date.fromisoformat(day))
        return [(k, {Q.BAD: "x", Q.OPT: "~"}[s], t) for k, s, t in found]


class TestMinor(SupportCase):
    def test_current_and_last_minor_are_fine(self):
        for version in ("9.9", "8.10", "10.3", "9.10", "9"):
            self.assertEqual(self.check(version, "2026-12-28"), [], version)

    def test_grace_period_then_bad(self):
        self.assertEqual(self.check("9.8", "2026-11-09"), [])            # 9.9 not out yet
        self.assertEqual(self.check("9.8", "2026-12-28"), [
            ("minor", "~", "RHEL 9.8 gets no more updates, 9.9 is out since 2026-11-10 - update "
             "to it")])
        self.assertEqual(self.check("9.8", "2027-01-09")[0][:2], ("minor", "x"))

    def test_old_minor(self):
        self.assertEqual(self.check("9.4", "2026-12-28"), [
            ("minor", "x", "RHEL 9.4 gets no updates since 2024-11-12 (current: 9.9) - update to "
             "it, or with a contract: [eol] rhel = enhanced-eus")])     # EUS is over for 9.4
        self.assertIn("[eol] rhel = eus", self.check("9.6", "2026-12-28")[0][2])
        self.assertNotIn("contract", self.check("9.5", "2026-12-28")[0][2])      # never had one

    def test_clones(self):
        for oid, name in (("rocky", "Rocky Linux"), ("almalinux", "AlmaLinux"),
                          ("ol", "Oracle Linux")):
            found = self.check("8.6", "2026-12-28", oid, name)
            self.assertEqual([x[:2] for x in found], [("minor", "x")], oid)
            self.assertNotIn("contract", found[0][2])
            self.assertEqual(self.check("8.10", "2026-12-28", oid, name), [])

    def test_whole_version_over_says_only_that(self):
        found = self.check("8.6", "2030-01-01")
        self.assertEqual([x[:2] for x in found], [("eol", "x")])

    def test_contract(self):
        self.assertEqual(self.config("rhel = eus\n"), "")
        self.assertEqual(self.check("9.6", "2026-11-01"), [])
        self.assertEqual(self.check("9.6", "2026-12-28"), [
            ("minor", "~", "RHEL 9.6: EUS ends on 2027-05-31 (current: 9.9)")])
        self.assertEqual(self.check("9.4", "2026-12-28"), [
            ("minor", "x", "RHEL 9.4 gets no updates since 2026-04-30, the end of EUS (current: 9.9) "
             "- update to it, or with a contract: [eol] rhel = enhanced-eus")])
        self.assertEqual(self.check("9.5", "2026-12-28")[0][:2], ("minor", "x"))

    def test_several_contracts_the_longest_counts(self):
        self.config("rhel = eus, Enhanced-EUS, els\n")
        self.assertEqual(self.check("9.4", "2026-12-28"), [])
        self.assertEqual(self.check("7.9", "2026-12-28"), [])
        self.assertIn("(end of ELS)", self.check("7.9", "2030-01-01")[0][2])

    def test_own_date_for_a_minor_release(self):
        self.config("rhel:9.4 = 2028-01-01\n")
        self.assertEqual(self.check("9.4", "2026-12-28"), [])
        self.assertEqual(self.check("9.4", "2028-01-02")[0][:2], ("eol", "x"))


class TestMinorInARun(unittest.TestCase):
    """RHEL 9.4 in a container. Its support is over on every day the test can run."""
    def setUp(self):
        self.c = Cluster()
        self.addCleanup(self.c.close)
        self.conf = os.path.join(self.c.dir, "minor.conf")
        root = os.path.join(self.c.dir, "proc-pve1", "40300", "root")
        for name in ("etc/os-release", "usr/lib/os-release"):
            path = os.path.join(root, name)
            if os.path.lexists(path):
                with open(path, "w") as f:
                    f.write('ID="rhel"\nNAME="Red Hat Enterprise Linux"\nVERSION_ID="9.4"\n')

    def q(self, config, *args, **kw):
        with open(self.conf, "w") as f:
            f.write(config)
        p = run(self.c, *args, "--config", self.conf, **kw)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_report_ignore_accept_contract(self):
        text = "RHEL 9.4 gets no updates since 2024-11-12"
        self.assertIn("✗ " + text, details(self.q("", "dns01", "-v"), 300))
        self.assertIn(text, self.q("", "show", "dns01"))
        self.assertNotIn(text, self.q("[checks]\nignore = minor\n", "dns01", "-v"))
        self.assertNotIn(text, self.q("[eol]\nrhel:9.4 = 2999-01-01\n", "dns01", "-v"))
        self.assertIn("since 2026-04-30, the end of EUS",
                      self.q("[eol]\nrhel = eus\n", "dns01", "-v"))
        self.q("", "accept", "dns01", "minor", "--reason", "SAP")
        self.assertNotIn("✗ " + text, details(self.q("", "dns01", "-v"), 300))


class TestContracts(SupportCase):
    def test_whole_versions(self):
        self.config("ubuntu = pro\nsles = ltss\nwindows = esu\ndebian = none\n")
        self.assertEqual(eol("ubuntu", "20.04"), "2030-04-23")
        self.assertEqual(eol("ubuntu", "24.10"), "2025-07-10")            # no Pro for these
        self.assertEqual(eol("sles", "15.6"), "2028-12-31")
        self.assertEqual(eol("debian", "11"), "2026-08-31")
        det = windows(14393, "Windows Server 2016 Standard")
        self.assertEqual((str(det["eol"]), det["eol_by"]), ("2030-01-08", "ESU"))
        self.assertEqual(Q.support_text("eol", det),
                         "Server 2016, supported until 2030-01-08 (ESU)")

    def test_own_date_beats_the_contract(self):
        self.config("ubuntu = pro\nubuntu:20.04 = 2026-01-01\n")
        self.assertEqual(eol("ubuntu", "20.04"), "2026-01-01")

    def test_wrong_names(self):
        err = self.config("rhel = gold\nfoo = eus\nubuntu:20.04 = soon\n")
        self.assertIn("[eol] rhel = gold: rhel = none | eus | enhanced-eus | e4s | els", err)
        self.assertIn("[eol] foo = eus: use <os>:<version> = YYYY-MM-DD, or a contract for", err)
        self.assertIn("[eol] ubuntu:20.04 = soon", err)
        self.assertEqual(Q.SUPPORT, {})


class TestNoteInConfig(unittest.TestCase):
    def test_template_names_source_date_and_ways_out(self):
        text = Q.CONFIG_TEMPLATE.split("[eol]")[1].split("[display]")[0]
        self.assertIn("\n# Last updated: %s\n" % Q.EOL_DATA_DATE, text)
        for part in ("in the qmlint script itself", "endoflife.date", "Red Hat", "overwrites",
                     "qmlint accept <guest> minor"):
            self.assertIn(part, text)

    def test_date_is_renewed_without_a_prompt(self):
        old = Q.CONFIG_TEMPLATE.replace("Last updated: " + Q.EOL_DATA_DATE,
                                        "Last updated: 2020-01-01") + "# mine\n"
        st = Q.config_status(old, Q.CONFIG_TEMPLATE)
        self.assertEqual((st["new"], st["changed"]), ([], []))
        with tempfile.TemporaryDirectory() as d, patch("builtins.print") as out:
            path = os.path.join(d, "qmlint.conf")
            for text, want in ((old, Q.EOL_DATA_DATE), (old.replace("2020-01", "2999-01"),
                                                        "2999-01-01")):       # newer node
                with open(path, "w") as f:
                    f.write(text)
                Q.config_after_update(path, interactive=True)
                with open(path) as f:
                    new = f.read()
                self.assertIn("# Last updated: %s\n" % want, new)
                self.assertIn("# mine", new)
            out.assert_not_called()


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
        os.makedirs(os.path.join(self.pages, "endoflife.date/master/products"))
        os.makedirs(os.path.join(self.pages, "release-data/main/releases"))
        spec = {"__name__": "tool", "__file__": os.path.join(self.tmp, "tools", "update-eol.py")}
        with open(spec["__file__"]) as f:
            exec(compile(f.read(), spec["__file__"], "exec"), spec)
        for oid, pages in spec["PRODUCTS"].items():          # the current data as their pages
            for i, page in enumerate(pages):
                names = dict((v, k) for k, v in spec["WINDOWS"].items())
                paid = "%s %s" % (oid, spec["CONTRACTS"].get(oid))
                self.page(page, [(names.get(v, v), d, Q.EOL_CONTRACT_DATES.get((paid, v), ""))
                                 for (o, v), d in Q.EOL_DATES.items()
                                 if o == oid and (i == 0 or oid in ("centos", "windows"))])
        for oid, page in spec["MINORS"].items():
            with open(os.path.join(self.pages, "release-data/main/releases", page + ".json"),
                      "w") as f:
                json.dump({"versions": dict((v, {"name": v, "date": d}) for (o, v), d
                                            in Q.EOL_MINOR_DATES.items() if o == oid)}, f)
        srv, self.url = http_server(self.pages)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

    def page(self, name, dates, extra=""):
        with open(os.path.join(self.pages, "endoflife.date/master/products", name + ".md"), "w") as f:
            f.write("---\ntitle: x\nreleases:\n" + "".join(
                '  - releaseCycle: "%s"\n    releaseDate: 2001-01-01\n    eoas: 2002-01-01\n'
                "    eol: %s # note\n    eoes: %s\n" % (tuple(x) + ("",))[:3] for x in dates)
                + extra + "---\n\neol: 1999-01-01\n")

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

    def test_new_rhel_minor_release(self):
        self.page("rhel", [(v, d, Q.EOL_CONTRACT_DATES.get(("rhel els", v), ""))
                           for (o, v), d in Q.EOL_DATES.items() if o == "rhel"],
                  extra='    latest: "99.1"\n    latestReleaseDate: 2030-01-02\n')
        p = self.tool("--check")
        self.assertEqual(p.returncode, 1)
        self.assertIn("rhel 99.1 released: - -> 2030-01-02", p.stdout)
        self.assertIn("Note: RHEL 99.1 is new - look up its EUS dates", p.stdout)
        self.assertEqual(self.tool().returncode, 0)
        self.assertIn("99.1=2030-01-02", self.data()[1])

    def test_date_in_the_config_template(self):
        path = os.path.join(self.tmp, "qmlint")
        text = self.data()[1].replace("Last updated: " + Q.EOL_DATA_DATE, "Last updated: 2020-01-01")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        self.tool()
        self.assertIn("\n# Last updated: %s\n" % datetime.date.today(), self.data()[1])

    def test_offline_or_unknown_format_changes_nothing(self):
        before = self.data()[1]
        os.unlink(os.path.join(self.pages, "endoflife.date/master/products", "rhel.md"))
        self.assertEqual(self.tool().returncode, 2)
        self.page("rhel", [])
        p = self.tool()
        self.assertEqual(p.returncode, 2)
        self.assertIn("format changed", p.stderr)
        self.assertEqual(self.data()[1], before)


if __name__ == "__main__":
    unittest.main()
