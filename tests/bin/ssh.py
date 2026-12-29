"""Fake ssh for the qmlint tests: runs the remote command locally, with the environment of
the target node from $QMLINT_TEST_SSH (its run dir, cgroups, CPU flags ...).
QMLINT_TEST_SSH_FAIL=all|node,... simulates a failing connection."""
import json
import os
import shlex
import subprocess
import sys

args = sys.argv[1:]
node, i = None, 0
while i < len(args):
    if args[i] == "-o" and args[i + 1].startswith("HostKeyAlias="):
        node = args[i + 1].split("=", 1)[1]
    if args[i].startswith("root@"):
        break
    i += 2 if args[i] in ("-o", "-e") else 1
remote = shlex.split(" ".join(args[i + 1:]))
if os.environ.get("QMLINT_TEST_SSH_LOG"):
    with open(os.environ["QMLINT_TEST_SSH_LOG"], "a") as f:
        f.write("%s %s\n" % (node, " ".join(remote[:3])))
fail = os.environ.get("QMLINT_TEST_SSH_FAIL", "")
if fail == "all" or node in fail.split(","):
    sys.stderr.write("Host key verification failed.\n")
    sys.exit(255)
if os.environ.get("QMLINT_TEST_SSH_DELAY"):              # slow node / network
    import time
    time.sleep(float(os.environ["QMLINT_TEST_SSH_DELAY"]))
env = dict(os.environ)
env.update(json.load(open(os.environ["QMLINT_TEST_SSH"])).get(node, {}))
if env.get("QMLINT_TEST_EXE"):               # this node has its own (or no) qmlint
    remote = [r.replace(*env["QMLINT_TEST_EXE"].split("=")) for r in remote]
if remote and remote[0] == "python3":
    launch = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "launch.py")
    remote[0:1] = [sys.executable, "-S", "-E"] + ([launch] if remote[1:2] == ["-"] else [])
sys.exit(subprocess.run(remote, env=env).returncode)
