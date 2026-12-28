"""Shared helpers for the qmlint tests."""

import functools
import http.server
import importlib.machinery
import importlib.util
import itertools
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
QMLINT = os.path.join(ROOT, "qmlint")
LAUNCH = os.path.join(HERE, "launch.py")          # starts it from cached bytecode
SETUP = os.path.join(ROOT, "setup.sh")
RELEASE = os.path.join(ROOT, "release.sh")
KEY_RE = re.compile(r"ssh-ed25519 AAAA[0-9A-Za-z+/=]+")
_counter = itertools.count()


@functools.lru_cache(maxsize=None)
def _qmlint_code():
    with open(QMLINT, encoding="utf-8") as f:
        return compile(f.read(), QMLINT, "exec")


def load_qmlint():
    """Import the qmlint script as a fresh module (globals are not shared between tests)."""
    name = "qmlint_under_test_%d" % next(_counter)
    loader = importlib.machinery.SourceFileLoader(name, QMLINT)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    exec(_qmlint_code(), mod.__dict__)         # compiled once, not once per test module
    return mod


def run(cluster, *args, **kw):
    """Run qmlint against a fixture cluster. kw: input, env, timeout, update_check, exe."""
    cmd = [sys.executable, "-S", "-E", LAUNCH, kw.get("exe", QMLINT)]
    if not kw.get("update_check"):
        cmd.append("--no-update-check")
    cmd += ["--color", "never"] + list(args)
    return subprocess.run(cmd, input=kw.get("input", ""), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True,
                          env=cluster.env(**kw.get("env", {})), timeout=kw.get("timeout", 90))


def row(output, vmid):
    """The table row of a VM (not the -v detail header, which looks similar)."""
    found = None
    for line in output.splitlines():
        if line.startswith("%d " % vmid) and not re.match(r"^\d+ \S+  \[", line):
            found = line
    return found


def details(output, vmid):
    """The -v block of one VM."""
    m = re.search(r"^%d \S+.*?(?=^\d+ \S+  \[|^\s*$|\Z)" % vmid, output, re.S | re.M)
    return m.group(0) if m else ""


def have(*tools):
    return all(shutil.which(t) for t in tools)


def keypair(directory, name="key"):
    path = os.path.join(directory, name)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", path],
                   check=True)
    with open(path + ".pub") as f:
        return path, " ".join(f.read().split()[:2])


def with_key(src, dst, pub):
    """Copy src to dst with every embedded release key replaced by pub."""
    with open(src) as f:
        text = f.read()
    with open(dst, "w") as f:
        f.write(KEY_RE.sub(pub, text))
    os.chmod(dst, 0o755)


def set_version(path, version):
    with open(path) as f:
        text = f.read()
    with open(path, "w") as f:
        f.write(re.sub(r'^__version__ = ".*"', '__version__ = "%s"' % version, text, flags=re.M))


def sign(keyfile, path, namespace="qmlint"):
    if os.path.exists(path + ".sig"):
        os.unlink(path + ".sig")
    subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", keyfile, "-n", namespace, path],
                   check=True, stderr=subprocess.DEVNULL)


class Quiet(http.server.SimpleHTTPRequestHandler):
    delay = 0.0

    def do_GET(self):
        if self.delay and self.path.endswith("VERSION"):
            time.sleep(self.delay)
        return super().do_GET()

    def log_message(self, *a):
        pass


def http_server(directory, delay=0.0):
    handler = functools.partial(type("H", (Quiet,), {"delay": delay}), directory=directory)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.handle_error = lambda *a: None         # a client that hung up is not worth a traceback
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/" % srv.server_address[1]


def wait_raw(fd, limit=0.5):
    """Until the program reads single keys. Prompts for a whole line never switch: after the
    limit the answer is sent anyway."""
    import termios
    end = time.time() + limit
    while time.time() < end:
        try:
            if not termios.tcgetattr(fd)[3] & termios.ICANON:
                return
        except termios.error:      # not readable from this side: just wait
            pass
        time.sleep(0.005)


def run_pty(cmd, env, answers, timeout=60):
    """Run cmd in a pseudo terminal; answers = [(text to wait for, keys to send), ...].
    Each text is looked for after the previous match, so repeated prompts work."""
    import pty
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(cmd[0], cmd, env)
    out, todo, end, pos = b"", list(answers), time.time() + timeout, 0
    poller = select.poll()                 # poll: no FD_SETSIZE limit like select()
    poller.register(fd, select.POLLIN)
    while time.time() < end:
        if poller.poll(200):
            try:
                data = os.read(fd, 65536)
            except OSError:
                break
            if not data:
                break
            out += data
        hit = out.find(todo[0][0].encode(), pos) if todo else -1
        if hit >= 0:               # each answer waits for its own (next) prompt
            pos = hit + len(todo[0][0].encode())
            wait_raw(fd)           # let the program switch the terminal to raw mode first
            os.write(fd, todo.pop(0)[1].encode())
        if os.waitpid(pid, os.WNOHANG)[0]:
            try:
                while True:
                    data = os.read(fd, 65536)
                    if not data:
                        break
                    out += data
            except OSError:
                pass
            break
    else:
        os.kill(pid, 9)
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass
    os.close(fd)
    return out.decode("utf-8", "replace").replace("\r", "")


def screen(raw):
    """What a terminal would show after 'raw' (handles CR, LF, cursor up, clear line)."""
    lines, row, col, i = [""], 0, 0, 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\x1b":
            m = re.match(r"\x1b\[([0-9;?]*)([A-Za-z])", raw[i:])
            if m:
                arg, cmd = m.groups()
                if cmd == "A":
                    row = max(0, row - int(arg or 1))
                elif cmd == "K":
                    lines[row] = "" if arg == "2" else lines[row][:col]
                i += len(m.group(0))
                continue
        if ch == "\r":
            col = 0
        elif ch == "\n":
            row, col = row + 1, 0
            while len(lines) <= row:
                lines.append("")
        else:
            line = lines[row].ljust(col)
            lines[row] = line[:col] + ch + line[col + 1:]
            col += 1
        i += 1
    return "\n".join(l.rstrip() for l in lines).strip("\n")
