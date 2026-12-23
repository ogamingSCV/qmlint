"""Fixed, bounded and configurable QGA runtime detection."""
import os
import time
import json
import unittest
from unittest.mock import patch
from helpers import load_qmlint, run
from fixture import Cluster, AGENTS_LOCAL

Q = load_qmlint()


class TestVmRuntimeProbe(unittest.TestCase):
    def vm(self):
        vm = Q.VM({"vmid": 103, "node": "pve1", "status": "running"})
        vm.detected = {"family": "linux", "id": "debian", "tag": "debian13"}
        vm.agent_state = "up"
        return vm

    def test_fixed_probe_detects_both(self):
        vm = self.vm()
        with patch.object(Q.os.path, "exists", return_value=True), patch.object(
            Q, "qga_call", side_effect=[{"pid": 42}, {"exited": True, "exitcode": 3}]
        ) as qga:
            start = time.monotonic()
            Q.probe_vm_runtime(vm, {"local": "pve1", "vm_runtime": True})
            self.assertLess(time.monotonic() - start, 0.1)
            self.assertTrue(vm.docker and vm.podman)
            self.assertEqual(qga.call_count, 2)
            launch = qga.call_args_list[0]
            self.assertEqual(launch.args, (103, "guest-exec"))
            self.assertEqual(launch.kwargs["arguments"], {
                "path": "/bin/sh", "arg": ["-c", Q.VM_RUNTIME_SCRIPT], "capture-output": False})
            self.assertEqual(qga.call_args_list[1].kwargs["arguments"], {"pid": 42})

    def test_does_not_query_skipped_vms(self):
        vm = self.vm()
        with patch.object(Q.os.path, "exists", return_value=True), patch.object(Q, "qga_call") as qga:
            for ctx in ({"local": "pve1", "vm_runtime": False},
                        {"local": "pve1"},
                        {"local": "pve1", "vm_runtime": True, "no_agent": True},
                        {"local": "pve2", "vm_runtime": True}):
                Q.probe_vm_runtime(vm, ctx)
            vm.agent_state = "down"
            Q.probe_vm_runtime(vm, {"local": "pve1", "vm_runtime": True})
            vm.agent_state = "up"
            vm.status = "stopped"
            Q.probe_vm_runtime(vm, {"local": "pve1", "vm_runtime": True})
            vm.status = "running"
            vm.detected = {"family": "windows"}
            Q.probe_vm_runtime(vm, {"local": "pve1", "vm_runtime": True})
            qga.assert_not_called()
        self.assertIsNone(vm.docker)
        self.assertIsNone(vm.podman)

    def test_timeout_and_invalid_keep_unknown(self):
        for result in (Q.QgaError("unsupported"), {"exited": True, "exitcode": 127},
                       {"exited": True, "signal": 9}):
            vm = self.vm()
            with patch.object(Q.os.path, "exists", return_value=True), patch.object(
                Q, "qga_call", side_effect=[{"pid": 42}, result]
            ):
                Q.probe_vm_runtime(vm, {"local": "pve1", "vm_runtime": True})
            self.assertIsNone(vm.docker)
            self.assertIsNone(vm.podman)

    def test_poll_deadline(self):
        vm = self.vm()
        def fake(_vmid, command, **_kwargs):
            return {"pid": 42} if command == "guest-exec" else {"exited": False}
        with patch.object(Q.os.path, "exists", return_value=True), patch.object(Q, "qga_call", side_effect=fake), patch.object(Q, "VM_RUNTIME_TIMEOUT", 0.06):
            start = time.monotonic()
            Q.probe_vm_runtime(vm, {"local": "pve1", "vm_runtime": True})
            self.assertLess(time.monotonic() - start, 0.15)
        self.assertIsNone(vm.docker)

    def test_real_entrypoint_fake_qga(self):
        info = dict(AGENTS_LOCAL[103], runtime_bits=3)
        with patch.dict(AGENTS_LOCAL, {103: info}), Cluster() as c:
            conf = os.path.join(c.dir, "rt.conf")
            with open(conf, "w") as f:
                f.write("[collect]\nvm_runtime = yes\n")
            p = run(c, "--fix", "web01", "--only", "tag", "--config", conf, input="yes\n")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("tags: debian12;docker;podman;web", c.conf(103))

    def test_off_by_default(self):
        """Without vm_runtime = yes nothing is executed inside a VM."""
        info = dict(AGENTS_LOCAL[103], runtime_bits=3)
        with patch.dict(AGENTS_LOCAL, {103: info}), Cluster() as c:
            p = run(c, "--fix", "web01", "--only", "tag", input="yes\n")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("tags: debian12;web", c.conf(103))
            self.assertIn("not checkable", run(c, "show", "web01").stdout)

    def test_transport_handles_fragmented_and_stale_replies(self):
        class FakeSocket:
            def __init__(self, chunks):
                self.chunks = list(chunks)
                self.sent = []
                self.closed = False
            def connect(self, address):
                pass
            def settimeout(self, seconds):
                self.timeout = seconds
            def sendall(self, data):
                self.sent.append(json.loads(data))
            def recv(self, maximum):
                chunk = self.chunks.pop(0)
                if len(chunk) > maximum:
                    self.chunks.insert(0, chunk[maximum:])
                    return chunk[:maximum]
                return chunk
            def close(self):
                self.closed = True
        self.FakeSocket = FakeSocket
        sock = FakeSocket([b'{"return": 1}\n\xff{"ret', b'urn": 42}\n', b'{"return":{"pid":7}}\n'])
        with patch.object(Q.socket, "socket", return_value=sock), patch.object(Q.random, "randint", return_value=42):
            self.assertEqual(Q.qga_call(103, "guest-exec"), {"pid": 7})
        self.assertTrue(sock.closed)
        self.assertEqual([x["execute"] for x in sock.sent], ["guest-sync", "guest-exec"])

    def test_transport_rejects_bad_json_types_errors_and_oversize(self):
        from unittest.mock import Mock
        cases = [
            ([b"[]\n"], Q.QgaError),
            ([b'{"return":42}\n', b"not-json\n"], Q.QgaError),
            ([b'{"return":42}\n', b'{"return":[]}\n'], Q.QgaError),
            ([b'{"return":42}\n', b'{"error":[]}\n'], Q.QgaError),
            ([b'{"return":42}\n', b'{"return":{"version-id":[]}}\n'], Q.QgaError),
            ([b'{"return":42}\n', b"x"*50], Q.QgaError),
        ]
        for chunks, expected in cases:
            with self.subTest(chunks=chunks):
                sock = Mock()
                sock.recv.side_effect = chunks
                with patch.object(Q.socket, "socket", return_value=sock), patch.object(Q.random, "randint", return_value=42), patch.object(Q, "QGA_MAX_RESPONSE", 64):
                    with self.assertRaises(expected):
                        Q.qga_call(103, "guest-get-osinfo")
                sock.close.assert_called_once()

    def test_transport_absolute_deadline_slow_drip(self):
        from unittest.mock import Mock
        now = [0.0]
        sock = Mock()
        def drip(maximum):
            now[0] += 0.04
            return b"x"
        sock.recv.side_effect = drip
        with patch.object(Q.socket, "socket", return_value=sock), patch.object(Q.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaises(Q.socket.timeout):
                Q.qga_call(103, "guest-get-osinfo", timeout=0.1)
        self.assertLessEqual(sock.recv.call_count, 3)
        self.assertLessEqual(now[0], 0.12)
        sock.close.assert_called_once()
        # A caller's earlier deadline is also respected, including during sync.
        now[0] = 0
        sock.reset_mock()
        with patch.object(Q.socket, "socket", return_value=sock), patch.object(Q.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaises(Q.socket.timeout):
                Q.qga_call(103, "guest-exec", timeout=0.8, deadline=0.05)
        self.assertLessEqual(sock.recv.call_count, 2)

    def test_invalid_detected_os_and_runtime_result_fail_closed(self):
        for info in ([], {"id": []}, {"name": 123}):
            self.assertIsNone(Q.detect_os(info))
        for result in ({"pid": True}, {"pid": -1}):
            vm = self.vm()
            with patch.object(Q.os.path, "exists", return_value=True), patch.object(Q, "qga_call", return_value=result) as qga:
                Q.probe_vm_runtime(vm, {"local": "pve1", "vm_runtime": True})
                qga.assert_called_once()
            self.assertIsNone(vm.docker)
