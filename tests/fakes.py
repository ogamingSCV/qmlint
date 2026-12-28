"""Fake QEMU guest agent / QMP sockets and an 'outdated QEMU' process for the tests."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading


class _Server(object):
    def __init__(self, path, handler):
        if os.path.exists(path):
            os.unlink(path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(16)
        self.handler = handler
        self.closed = False
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self):
        while not self.closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            self.handler(conn, conn.makefile("rb"))
        except (OSError, ValueError):
            pass
        finally:
            conn.close()

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


def _send(conn, obj):
    conn.sendall((json.dumps(obj) + "\n").encode())


def serve_qga(path, mode):
    """mode: osinfo dict | 'nobsd' (agent without osinfo) | 'dead' (never answers)."""
    def handler(conn, f):
        for line in f:
            if mode == "dead":
                continue
            req = json.loads(line.decode().strip().lstrip("\xff"))
            cmd = req.get("execute")
            if cmd == "guest-sync":
                _send(conn, {"return": req["arguments"]["id"]})
            elif cmd == "guest-info":
                _send(conn, {"return": {"version": "9.2.0"}})
            elif cmd == "guest-get-osinfo" and isinstance(mode, dict):
                _send(conn, {"return": mode})
            elif cmd == "guest-exec" and isinstance(mode, dict) and mode.get("exec_blocked"):
                _send(conn, {"error": {"class": "CommandNotFound", "desc":
                             "Command guest-exec has been disabled: the command is not allowed"}})
            elif cmd == "guest-exec" and isinstance(mode, dict):
                _send(conn, {"return": {"pid": 42}})
            elif cmd == "guest-exec-status" and isinstance(mode, dict):
                _send(conn, {"return": {"exited": True, "exitcode": mode.get("runtime_bits", 0)}})
            elif cmd == "guest-network-get-interfaces" and isinstance(mode, dict):
                _send(conn, {"return": [{"name": n} for n in ["lo", "ens18"] +
                                        mode.get("interfaces", [])]})
            else:
                _send(conn, {"error": {"class": "CommandNotFound", "desc": "not supported"}})
    return _Server(path, handler)


def serve_qmp(path, balloon_active):
    def handler(conn, f):
        _send(conn, {"QMP": {"version": {"qemu": {"major": 11}}, "capabilities": []}})
        for line in f:
            req = json.loads(line.decode())
            if req.get("execute") == "qmp_capabilities":
                _send(conn, {"return": {}})
            elif req.get("execute") == "qom-get":
                _send(conn, {"event": "BALLOON_CHANGE", "data": {}})   # events must be skipped
                _send(conn, {"return": {"last-update": 1700000000 if balloon_active else 0,
                                        "stats": {}}})
            else:
                _send(conn, {"error": {"desc": "unknown"}})
    return _Server(path, handler)


def spawn_qemu_like(vmid):
    """A sleeping process whose command line contains '-id <vmid>' like a QEMU process."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)",
                          "kvm", "-id", str(vmid)])
    return p.pid


def spawn_deleted_binary(tmpdir, vmid):
    """A QEMU-like process whose executable was deleted afterwards (= QEMU after an update).

    Uses a copy of the Python interpreter (coreutils like 'sleep' may refuse to run under
    another name). Returns the pid, or None if such a process cannot be started here.
    """
    import sysconfig
    import time
    d = os.path.join(tmpdir, "qemu-bin")
    os.makedirs(d, exist_ok=True)
    exe = os.path.join(d, "qemu-system-x86_64")
    shutil.copy2(os.path.realpath(sys.executable), exe)
    env = dict(os.environ, PYTHONHOME=sys.base_prefix)
    libdir = sysconfig.get_config_var("LIBDIR")
    if libdir:
        env["LD_LIBRARY_PATH"] = libdir + (":" + env["LD_LIBRARY_PATH"]
                                           if env.get("LD_LIBRARY_PATH") else "")
    p = subprocess.Popen([exe, "-c", "import time; time.sleep(3600)", "kvm", "-id", str(vmid)],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.5)          # let it start before the binary disappears
    os.unlink(exe)
    if p.poll() is not None:
        return None
    return p.pid
