"""Fixed, bounded and configurable QGA runtime detection."""
import time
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
                        {"local": "pve1", "no_agent": True}, {"local": "pve2"}):
                Q.probe_vm_runtime(vm, ctx)
            vm.agent_state = "down"
            Q.probe_vm_runtime(vm, {"local": "pve1"})
            vm.agent_state = "up"
            vm.status = "stopped"
            Q.probe_vm_runtime(vm, {"local": "pve1"})
            vm.status = "running"
            vm.detected = {"family": "windows"}
            Q.probe_vm_runtime(vm, {"local": "pve1"})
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
                Q.probe_vm_runtime(vm, {"local": "pve1"})
            self.assertIsNone(vm.docker)
            self.assertIsNone(vm.podman)

    def test_poll_deadline(self):
        vm = self.vm()
        def fake(_vmid, command, **_kwargs):
            return {"pid": 42} if command == "guest-exec" else {"exited": False}
        with patch.object(Q.os.path, "exists", return_value=True), patch.object(Q, "qga_call", side_effect=fake), patch.object(Q, "VM_RUNTIME_TIMEOUT", 0.06):
            start = time.monotonic()
            Q.probe_vm_runtime(vm, {"local": "pve1"})
            self.assertLess(time.monotonic() - start, 0.15)
        self.assertIsNone(vm.docker)

    def test_real_entrypoint_fake_qga(self):
        info = dict(AGENTS_LOCAL[103], runtime_bits=3)
        with patch.dict(AGENTS_LOCAL, {103: info}), Cluster() as c:
            p = run(c, "--fix", "web01", "--only", "tag", input="yes\n")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("tags: debian12;docker;podman;web", c.conf(103))
