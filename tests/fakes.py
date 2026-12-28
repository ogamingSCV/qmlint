"""Fake QEMU guest agent / QMP sockets and an 'outdated QEMU' process for the tests."""

import json
import os
import shutil
import socket
import subprocess
import threading
import time


class _Server(object):
    def __init__(self, path, handler):
        if os.path.exists(path):
            os.unlink(path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(16)
        self.path, self.handler = path, handler
        self.closed = False
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if self.closed:
                conn.close()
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
        """End the thread before closing the socket: a thread still in accept() would go on
        with the file number and take connections away from whatever gets that number next."""
        self.closed = True
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(self.path)                    # wakes accept()
            self.thread.join(5)
        except OSError:
            pass
        self.sock.close()


def _send(conn, obj):
    conn.sendall((json.dumps(obj) + "\n").encode())


def serve_qga(path, mode):
    """mode: osinfo dict | 'nobsd' (agent without osinfo) | 'dead' (no answer; hangs up after
    a moment so that not every test waits for the real timeout, which has its own test)."""
    def handler(conn, f):
        for line in f:
            if mode == "dead":
                time.sleep(0.05)
                return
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


# Like QEMU for qmlint: a process with '-id <vmid>' in its command line. A shell that stops
# itself starts instantly and needs no CPU; SIGKILL ends it like any other process.
SLEEPER = ["-c", "kill -STOP $$", "kvm", "-id"]


def spawn_qemu_like(vmid):
    """A sleeping process whose command line contains '-id <vmid>' like a QEMU process."""
    return _spawn(["/bin/sh"] + SLEEPER + [str(vmid)])


def spawn_deleted_binary(tmpdir, vmid):
    """The same, but the executable was deleted afterwards (= QEMU after an update).
    Returns the pid, or None if such a process cannot be started here."""
    d = os.path.join(tmpdir, "qemu-bin")
    os.makedirs(d, exist_ok=True)
    exe = os.path.join(d, "qemu-system-x86_64")
    shutil.copy2(os.path.realpath("/bin/sh"), exe)
    try:
        return _spawn([exe] + SLEEPER + [str(vmid)])     # returns once the binary is running
    except OSError:
        return None
    finally:
        os.unlink(exe)


def _spawn(cmd):
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    p.returncode = 0             # the fixture kills and reaps it: no ResourceWarning
    return p.pid
