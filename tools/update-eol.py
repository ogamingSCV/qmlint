#!/usr/bin/env python3
"""Refresh the end-of-life dates built into qmlint from endoflife.date (MIT licence).
Dates of RHEL minor releases come from Red Hat and are kept by hand below.

  python3 tools/update-eol.py            show what changed, write it into qmlint
  python3 tools/update-eol.py --check    only show; exit 1 if something changed, 2 if offline

The data is part of the signed qmlint file: hosts need no internet access for it. release.sh
runs --check before every release.
"""

import datetime
import json
import os
import re
import sys
import urllib.request

QMLINT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "qmlint")
SOURCE = os.environ.get("QMLINT_EOL_SOURCE", "https://raw.githubusercontent.com/endoflife-date/")
PAGES, VERSIONS = SOURCE + "endoflife.date/master/products/", SOURCE + "release-data/main/releases/"
OLDEST = "2014-01-01"                # nobody runs what ended before that
BEGIN, END = "# --- end-of-life data", "# --- end of generated data"
# os-release / guest agent ID -> pages of endoflife.date (the first page wins)
PRODUCTS = {
    "almalinux": ["almalinux"], "alpine": ["alpine-linux"], "amzn": ["amazon-linux"],
    "centos": ["centos", "centos-stream"], "debian": ["debian"], "devuan": ["devuan"],
    "fedora": ["fedora"], "freebsd": ["freebsd"], "linuxmint": ["linuxmint"],
    "netbsd": ["netbsd"], "nixos": ["nixos"], "ol": ["oracle-linux"], "openbsd": ["openbsd"],
    "opensuse-leap": ["opensuse"], "rhel": ["rhel"], "rocky": ["rocky-linux"], "sles": ["sles"],
    "ubuntu": ["ubuntu"], "windows": ["windows", "windows-server"],
}
# Systems whose minor release ends when the next one comes out
MINORS = {"rocky": "rocky-linux", "almalinux": "almalinux", "ol": "oracle-linux", "rhel": "rhel"}
# https://access.redhat.com/articles/3078 (a new one is added from endoflife.date by itself)
RHEL_MINORS = {
    "8.0": "2019-05-07", "8.1": "2019-11-05", "8.2": "2020-04-28", "8.3": "2020-11-03",
    "8.4": "2021-05-18", "8.5": "2021-11-09", "8.6": "2022-05-10", "8.7": "2022-11-09",
    "8.8": "2023-05-16", "8.9": "2023-11-14", "8.10": "2024-05-22",
    "9.0": "2022-05-17", "9.1": "2022-11-15", "9.2": "2023-05-10", "9.3": "2023-11-07",
    "9.4": "2024-04-30", "9.5": "2024-11-12", "9.6": "2025-05-20", "9.7": "2025-11-11",
    "9.8": "2026-05-19", "9.9": "2026-11-10",
    "10.0": "2025-05-20", "10.1": "2025-11-11", "10.2": "2026-05-19", "10.3": "2026-11-10",
}
# https://access.redhat.com/support/policy/updates/errata_legacy
RHEL_CONTRACTS = {
    "rhel eus": {"8.8": "2025-05-31", "9.2": "2025-05-31", "9.4": "2026-04-30",
                 "9.6": "2027-05-31", "9.8": "2028-05-31"},
    "rhel enhanced-eus": {"9.0": "2026-05-31", "9.2": "2027-05-31", "9.4": "2028-04-30",
                          "9.6": "2029-05-31", "9.8": "2030-05-31", "10.0": "2029-05-31",
                          "10.2": "2030-05-31"},
    "rhel e4s": {"8.6": "2026-05-31", "8.8": "2027-05-31", "9.0": "2026-05-31",
                 "9.2": "2027-05-31", "9.4": "2028-04-30", "9.6": "2029-05-31",
                 "9.8": "2030-05-31", "10.0": "2029-05-31", "10.2": "2030-05-31"},
}
# Paid support of whole versions: the column "eoes" of endoflife.date
CONTRACTS = {"debian": "elts", "ol": "extended", "rhel": "els", "sles": "ltss", "ubuntu": "pro",
             "windows": "esu"}
# Names in qmlint. Windows 11 is left out: its dates depend on version and edition.
WINDOWS = {
    "7-sp1": "Windows 7", "8.1": "Windows 8.1", "10-22h2": "Windows 10",
    "2008-sp2": "Server 2008", "2008-r2-sp1": "Server 2008 R2", "2012": "Server 2012",
    "2012-r2": "Server 2012 R2", "2016": "Server 2016", "2019": "Server 2019",
    "2022": "Server 2022", "2025": "Server 2025",
}


def releases(text, field="eol"):
    """{release: date} of a product page. Releases without a date are left out."""
    out, name = {}, None
    for line in text.split("\n---", 1)[0].splitlines():
        m = re.match(r"\s*-\s+releaseCycle:\s*[\"']?([^\"'#]+?)[\"']?\s*(?:#.*)?$", line)
        if m:
            name = m.group(1)
        m = re.match(r"\s+%s:\s*[\"']?([\d.-]+)[\"']?\s*(?:#.*)?$" % field, line)
        if m and name:
            out[name] = m.group(1)
    return out


def wanted(oid, name):
    """Name of a release in qmlint, None to leave it out."""
    if oid == "windows":
        return WINDOWS.get(name)
    if oid == "freebsd" and "." in name:
        return None      # OPNsense and pfSense report the FreeBSD they build on
    return name if re.match(r"^\d+(\.\d+)?$", name) else None


def get(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.read().decode("utf-8")


def fetch():
    """{"EOL_DATA": {os: {version: date}}, "EOL_MINORS": ..., "EOL_CONTRACTS": ...}"""
    data, minors, contracts = {}, {}, dict((k, dict(v)) for k, v in RHEL_CONTRACTS.items())
    for oid, pages in PRODUCTS.items():
        dates = {}
        for page in pages:
            text = get(PAGES + page + ".md")
            found = releases(text)
            if not found:
                raise ValueError("no dates in %s - has the format changed?" % page)
            for name, date in found.items():
                if wanted(oid, name) and date >= OLDEST:
                    dates.setdefault(wanted(oid, name), date)
            for name, date in releases(text, "eoes").items():
                if oid in CONTRACTS and wanted(oid, name) in dates and date > found[name]:
                    contracts.setdefault("%s %s" % (oid, CONTRACTS[oid]), {})[
                        wanted(oid, name)] = date
            if oid in MINORS:
                known = (dict(RHEL_MINORS) if oid == "rhel" else dict(
                    (v, x["date"]) for v, x in
                    json.loads(get(VERSIONS + MINORS[oid] + ".json"))["versions"].items()))
                since = releases(text, "latestReleaseDate")
                for major, latest in releases(text, "latest").items():
                    if major in since:
                        known.setdefault(latest, since[major])
                minors[oid] = dict((v, d) for v, d in known.items()
                                   if re.match(r"^\d+\.\d+$", v) and int(v.split(".")[0]) >= 8)
        data[oid] = dates
    if len(data["windows"]) != len(WINDOWS):
        raise ValueError("Windows versions missing: %s"
                         % sorted(set(WINDOWS.values()) - set(data["windows"])))
    return {"EOL_DATA": data, "EOL_MINORS": minors, "EOL_CONTRACTS": contracts}


def parse(block, name):
    """One table of the generated block, like qmlint reads it."""
    out = {}
    table = re.search(r'%s = """\\\n(.*?)"""' % name, block, re.S)
    for line in table.group(1).splitlines() if table else []:
        if line[:1] != " ":
            oid, _, line = line.partition(":")
            out[oid] = {}
        for item in filter(None, (x.strip() for x in line.split(","))):
            name, _, date = item.partition("=")
            out[oid][name] = date
    return out


def render_table(data):
    key = lambda name: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", name)]
    lines = []
    for oid in sorted(data):
        line = oid + ":"
        for name in sorted(data[oid], key=key):
            item = " %s=%s," % (name, data[oid][name])
            if len(line + item) > 98:
                lines.append(line)
                line = "   "
            line += item
        lines.append(line.rstrip(","))
    return "\n".join(lines)


def render(tables):
    return ('%s: written by tools/update-eol.py, do not edit ---\n'
            '# Source: endoflife.date (MIT licence, github.com/endoflife-date/endoflife.date)\n'
            '# RHEL minor releases: access.redhat.com\n'
            'EOL_DATA_DATE = "%s"\n%s' % (BEGIN, datetime.date.today(), "".join(
                '%s = """\\\n%s\n"""\n' % (name, render_table(tables[name])) for name in tables)))


def main():
    check = sys.argv[1:] == ["--check"]
    if sys.argv[1:] and not check:
        sys.exit(__doc__)
    with open(QMLINT, encoding="utf-8") as f:
        source = f.read()
    start, end = source.index(BEGIN), source.index(END)
    try:
        new = fetch()
    except (OSError, ValueError) as e:
        print("End-of-life data not checked: %s" % e, file=sys.stderr)
        return 2
    changes = []
    for table, what in (("EOL_DATA", ""), ("EOL_MINORS", " released"), ("EOL_CONTRACTS", "")):
        old = parse(source[start:end], table)
        for oid in sorted(set(old) | set(new[table])):
            a, b = old.get(oid, {}), new[table].get(oid, {})
            for name in sorted(set(a) | set(b)):
                if a.get(name) != b.get(name):
                    changes.append("  %s %s%s: %s -> %s" % (oid, name, what, a.get(name, "-"),
                                                            b.get(name, "removed")))
    if not changes:
        print("End-of-life data is up to date.")
    else:
        print("End-of-life data changed:\n" + "\n".join(changes))
    for name in sorted(set(new["EOL_MINORS"]["rhel"]) - set(RHEL_MINORS)):
        print("Note: RHEL %s is new - look up its EUS dates at Red Hat and add them to "
              "RHEL_MINORS and RHEL_CONTRACTS in tools/update-eol.py." % name)
    if check:
        return 1 if changes else 0
    with open(QMLINT, "w", encoding="utf-8") as f:       # also renews the date of the data
        f.write(re.sub(r"(?m)^(# Last updated: )\d{4}-\d\d-\d\d$",
                       lambda m: m.group(1) + str(datetime.date.today()),
                       source[:start] + render(new) + source[end:]))
    print("Written to qmlint - run the tests and commit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
