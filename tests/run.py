#!/usr/bin/env python3
"""Run the qmlint test suite:  python3 tests/run.py [-v] [-j N] [pattern]

The tests run in parallel, one worker process per CPU core (-j 1: one after another).
No dependencies besides Python 3.9+ (and ssh-keygen, git, bash, curl for the
update/setup/release tests, which are skipped when missing).
"""
import argparse
import multiprocessing
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
TIMEOUT = 180                # seconds without any finished test: something hangs


def flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from flatten(t)
        else:
            yield t


def jobs(suite):
    """Names that can run on their own: single tests, whole classes if they share a setup."""
    names, shared = [], {}
    for t in flatten(suite):
        cls = type(t)
        if cls.setUpClass.__func__ is unittest.TestCase.setUpClass.__func__:
            names.append((t.id(), 1))
        else:
            name = "%s.%s" % (cls.__module__, cls.__qualname__)
            shared[name] = shared.get(name, 0) + 1
    return sorted(shared.items(), key=lambda x: -x[1]) + names       # the long ones first


class Result(unittest.TestResult):
    """Remembers every outcome as text, so that a worker can send it back."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.done = []

    def stopTest(self, test):
        self.done.append(test.id())
        super().stopTest(test)


def work(name):
    start = time.time()
    try:
        suite = unittest.defaultTestLoader.loadTestsFromName(name)
        res = Result()
        res.buffer = True                      # output only for failed tests
        suite.run(res)
        bad = [("FAIL", t.id(), text) for t, text in res.failures]
        bad += [("ERROR", t.id(), text) for t, text in res.errors]
        bad += [("UNEXPECTED SUCCESS", t.id(), "") for t in res.unexpectedSuccesses]
        return name, res.done, bad, [(t.id(), why) for t, why in res.skipped], \
            time.time() - start
    except BaseException as e:                 # never lose a test silently
        return name, [], [("ERROR", name, repr(e))], [], time.time() - start


def main():
    ap = argparse.ArgumentParser(description="Run the qmlint test suite.")
    ap.add_argument("-v", "--verbose", action="store_true", help="every test, slowest at the end")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, metavar="N",
                    help="worker processes (default: %(default)s, the CPU cores)")
    ap.add_argument("pattern", nargs="?", default="", help="only tests/test_<pattern>*.py")
    args = ap.parse_args()
    start = time.time()
    suite = unittest.defaultTestLoader.discover(
        HERE, pattern="test_%s*.py" % args.pattern, top_level_dir=HERE)
    todo = jobs(suite)
    expected = sum(n for _, n in todo)
    ran, bad, skipped, times = 0, [], [], []
    with multiprocessing.get_context("spawn").Pool(max(1, args.jobs)) as pool:
        results, waiting = pool.imap_unordered(work, [n for n, _ in todo]), dict(todo)
        while waiting:
            try:
                name, done, failed, skips, secs = results.next(timeout=TIMEOUT)
            except multiprocessing.TimeoutError:
                bad.append(("ERROR", "no result for %d s" % TIMEOUT,
                            "Not finished:\n  " + "\n  ".join(list(waiting)[:20])))
                break
            del waiting[name]
            ran += len(done)
            bad += failed
            skipped += skips
            times.append((secs, name))
            if args.verbose:
                print("%-5s %5.1fs  %s" % ("FAIL" if failed else "ok", secs, name))
            elif sys.stdout.isatty():
                print("\r%d/%d tests%s " % (ran, expected, ", %d failed" % len(bad) if bad else ""),
                      end="", flush=True)
    print()
    for kind, name, text in bad:
        print("=" * 70 + "\n%s: %s\n" % (kind, name) + "-" * 70 + "\n" + text)
    if args.verbose:
        for name, why in skipped:
            print("skipped %s: %s" % (name, why))
        print("Slowest: " + ", ".join("%s %.1fs" % (n, s) for s, n in sorted(times)[-5:][::-1]))
    if ran != expected and not bad:
        bad.append(("ERROR", "", ""))
        print("Only %d of %d tests ran." % (ran, expected))
    print("Ran %d tests in %.1fs with %d worker(s): %s%s" % (
        ran, time.time() - start, max(1, args.jobs), "FAILED (%d)" % len(bad) if bad else "OK",
        ", %d skipped" % len(skipped) if skipped else ""))
    return 1 if bad or not ran else 0


if __name__ == "__main__":
    sys.exit(main())
