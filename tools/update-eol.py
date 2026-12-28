#!/usr/bin/env python3
"""Refresh the end-of-life dates built into qmlint from endoflife.date (MIT licence).

  python3 tools/update-eol.py            show what changed, write it into qmlint
  python3 tools/update-eol.py --check    only show; exit 1 if something changed, 2 if offline

The data is part of the signed qmlint file: hosts need no internet access for it. release.sh
runs --check before every release.
"""

import datetime
import os
import re
import sys
import urllib.request

QMLINT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "qmlint")
SOURCE = os.environ.get("QMLINT_EOL_SOURCE", "https://raw.githubusercontent.com/endoflife-date/"
                                             "endoflife.date/master/products/")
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
# Names in qmlint. Windows 11 is left out: its dates depend on version and edition.
WINDOWS = {
    "7-sp1": "Windows 7", "8.1": "Windows 8.1", "10-22h2": "Windows 10",
    "2008-sp2": "Server 2008", "2008-r2-sp1": "Server 2008 R2", "2012": "Server 2012",
    "2012-r2": "Server 2012 R2", "2016": "Server 2016", "2019": "Server 2019",
    "2022": "Server 2022", "2025": "Server 2025",
}


def releases(text):
    """{release: end date} of a product page. Releases without a date are left out."""
    out, name = {}, None
    for line in text.split("\n---", 1)[0].splitlines():
        m = re.match(r"\s*-\s+releaseCycle:\s*[\"']?([^\"'#]+?)[\"']?\s*(?:#.*)?$", line)
        if m:
            name = m.group(1)
        m = re.match(r"\s+eol:\s*(\d{4}-\d\d-\d\d)\b", line)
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


def fetch():
    data = {}
    for oid, pages in PRODUCTS.items():
        dates = {}
        for page in pages:
            with urllib.request.urlopen(SOURCE + page + ".md", timeout=20) as r:
                found = releases(r.read().decode("utf-8"))
            if not found:
                raise ValueError("no dates in %s - has the format changed?" % page)
            for name, date in found.items():
                if wanted(oid, name) and date >= OLDEST:
                    dates.setdefault(wanted(oid, name), date)
        data[oid] = dates
    if len(data["windows"]) != len(WINDOWS):
        raise ValueError("Windows versions missing: %s"
                         % sorted(set(WINDOWS.values()) - set(data["windows"])))
    return data


def parse(block):
    """The data in a generated block, like qmlint reads it."""
    out = {}
    for line in re.search(r'"""\\\n(.*?)"""', block, re.S).group(1).splitlines():
        if line[:1] != " ":
            oid, _, line = line.partition(":")
            out[oid] = {}
        for item in filter(None, (x.strip() for x in line.split(","))):
            name, _, date = item.partition("=")
            out[oid][name] = date
    return out


def render(data):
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
    return ('%s: written by tools/update-eol.py, do not edit ---\n'
            '# Source: endoflife.date (MIT licence, github.com/endoflife-date/endoflife.date)\n'
            'EOL_DATA_DATE = "%s"\nEOL_DATA = """\\\n%s\n"""\n'
            % (BEGIN, datetime.date.today(), "\n".join(lines)))


def main():
    check = sys.argv[1:] == ["--check"]
    if sys.argv[1:] and not check:
        sys.exit(__doc__)
    with open(QMLINT, encoding="utf-8") as f:
        source = f.read()
    start, end = source.index(BEGIN), source.index(END)
    old = parse(source[start:end])
    try:
        new = fetch()
    except (OSError, ValueError) as e:
        print("End-of-life data not checked: %s" % e, file=sys.stderr)
        return 2
    changes = []
    for oid in sorted(set(old) | set(new)):
        a, b = old.get(oid, {}), new.get(oid, {})
        for name in sorted(set(a) | set(b)):
            if a.get(name) != b.get(name):
                changes.append("  %s %s: %s -> %s" % (oid, name, a.get(name, "-"),
                                                      b.get(name, "removed")))
    if not changes:
        print("End-of-life data is up to date.")
    else:
        print("End-of-life data changed:\n" + "\n".join(changes))
    if check:
        return 1 if changes else 0
    with open(QMLINT, "w", encoding="utf-8") as f:       # also renews the date of the data
        f.write(source[:start] + render(new) + source[end:])
    print("Written to qmlint - run the tests and commit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
