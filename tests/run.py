#!/usr/bin/env python3
"""Run the qmlint test suite:  python3 tests/run.py [-v] [pattern]

No dependencies besides Python 3.9+ (and ssh-keygen, git, bash, curl for the
update/setup/release tests, which are skipped when missing).
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    pattern = "test_%s*.py" % args[0] if args else "test_*.py"
    suite = unittest.defaultTestLoader.discover(HERE, pattern=pattern, top_level_dir=HERE)
    result = unittest.TextTestRunner(verbosity=2 if "-v" in sys.argv else 1).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
