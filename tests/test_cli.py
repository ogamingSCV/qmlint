"""Command line: per-command help, grouped options, options that do not belong."""

import subprocess
import sys
import unittest

from helpers import QMLINT


def qm(*args):
    return subprocess.run([sys.executable, QMLINT] + list(args), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True,
                          env={"COLUMNS": "100", "PATH": "/usr/bin:/bin"})


class TestHelp(unittest.TestCase):
    def test_main_help_groups_and_commands(self):
        out = qm("--help").stdout
        for s in ("usage: qmlint [guest ...] [options]", "Commands:", "  undo ", "  redo ",
                  "Selection:", "Output:", "Fixing:", "Collection:", "Setup and updates:",
                  "-i, --only, --skip and --now work together with --fix", "Examples:",
                  "Fix categories: scsihw"):
            self.assertIn(s, out)
        self.assertNotIn("--reason", out)                      # accept only

    def test_command_help_shows_only_what_fits(self):
        out = qm("undo", "--help").stdout
        self.assertIn("usage: qmlint undo [last | <run> | <guest> [<key>]]", out)
        self.assertIn("--now", out)
        self.assertNotIn("--fix", out)
        self.assertNotIn("--vm", out)
        out = qm("accept", "--help").stdout
        self.assertIn("--reason", out)
        self.assertIn("--until", out)
        self.assertNotIn("--now", out)
        out = qm("log", "--help").stdout
        self.assertNotIn("--no-agent", out)
        for c in ("show", "explain", "unaccept", "accepted", "redo"):
            p = qm(c, "--help")
            self.assertEqual(p.returncode, 0, c)
            self.assertIn("usage: qmlint " + c, p.stdout)

    def test_help_after_global_options(self):
        self.assertIn("usage: qmlint undo", qm("--color", "never", "undo", "-h").stdout)

    def test_foreign_options_rejected(self):
        p = qm("log", "--fix")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("unrecognized arguments: --fix", p.stderr)
        p = qm("undo", "--reason", "x")
        self.assertIn("unrecognized arguments", p.stderr)

    def test_version(self):
        self.assertRegex(qm("undo", "-V").stdout, r"^qmlint \d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
