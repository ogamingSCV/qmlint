"""Simulated 2-node Proxmox VE cluster for the qmlint tests.

build(tmpdir) writes:
  pve/                 fake /etc/pve (VM configs incl. [PENDING], 'local' symlink -> pve1)
  run/                 fake /var/run/qemu-server (pid files, agent + QMP sockets)
  state.json           API answers for the fake pvesh, plus VM status
and returns the environment variables qmlint needs to run against it.

Node pve1 is the local node (configs from files, agent/QMP via sockets),
pve2 is a remote node (agent and status via the fake pvesh).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "bin")

# --------------------------------------------------------------------------
# VMs: node, status, config text ([PENDING] allowed)
# --------------------------------------------------------------------------
VMS = {
    # Windows, almost everything wrong, agent off
    101: ("pve1", "running", """\
agent: 0
boot: order=ide2;sata0;net0
cores: 2
ide2: local:iso/virtio-win-0.1.266.iso,media=cdrom,size=700M
memory: 4096
name: dc1.example.com
net0: e1000=BC:24:11:00:01:01,bridge=vmbr0
onboot: 0
ostype: win10
sata0: local-zfs:vm-101-disk-0,cache=writeback,size=60G
scsihw: lsi
tags: prod;win2k19
"""),
    # Windows Server 2019 via agent; wrong tag, pci controller, ballooning without driver
    102: ("pve1", "running", """\
agent: 1
balloon: 4096
bios: ovmf
boot: order=scsi0
cpu: x86-64-v2-AES
efidisk0: local-zfs:vm-102-disk-1,size=1M
machine: pc-q35-9.0+pve0
memory: 8192
name: dc10.example.com
net0: virtio=BC:24:11:00:01:02,bridge=vmbr0
onboot: 1
ostype: win10
scsi0: local-zfs:vm-102-disk-0,size=80G
scsihw: virtio-scsi-pci
tags: prod;win2k22;dc
"""),
    # Debian 12 via agent; pending changes, wrong tag, ssd flag on HDD storage
    103: ("pve1", "running", """\
agent: 1
boot: order=scsi0;net0
cpu: x86-64-v2-AES
ide2: none,media=cdrom
machine: q35
memory: 2048
name: web01.example.com
net0: virtio=BC:24:11:00:01:03,bridge=vmbr0
onboot: 1
ostype: l26
scsi0: local-zfs:vm-103-disk-0,cache=writeback,discard=on,iothread=1,ssd=1,size=32G
scsi1: hddpool:vm-103-disk-1,discard=on,iothread=1,ssd=1,backup=0,size=100G
scsihw: virtio-scsi-single
tags: web;debian11

[PENDING]
boot: order=scsi0
scsi0: local-zfs:vm-103-disk-0,discard=on,iothread=1,ssd=1,size=32G
"""),
    # Appliance: agent enabled but not answering, ISO inserted, balloon off
    104: ("pve1", "running", """\
agent: 1
balloon: 0
boot: order=scsi0
cpu: x86-64-v3
ide2: local:iso/openbsd79.iso,media=cdrom
machine: q35
memory: 1024
name: securemail.example.com
net0: virtio=BC:24:11:00:01:04,bridge=vmbr0
onboot: 1
ostype: l26
scsi0: local-lvm:vm-104-disk-0,discard=on,iothread=1,size=20G
scsihw: virtio-scsi-single
tags: appliance;openbsd;mail
"""),
    # Agent answers, but without OS info (BSD)
    105: ("pve1", "running", """\
agent: 1
boot: order=scsi0
cpu: x86-64-v2-AES
machine: q35
memory: 1024
name: bsdbox.example.com
net0: virtio=BC:24:11:00:01:05,bridge=vmbr0
onboot: 1
ostype: other
scsi0: local-zfs:vm-105-disk-0,discard=on,iothread=1,ssd=1,size=10G
scsihw: virtio-scsi-single
tags: freebsd14
"""),
    # Debian 12, runs an outdated QEMU binary, unused disk, snapshot section
    106: ("pve1", "running", """\
agent: 1
boot: order=scsi0
cpu: x86-64-v2-AES
machine: q35
memory: 2048
name: app01.example.com
net0: virtio=BC:24:11:00:01:06,bridge=vmbr0
onboot: 1
ostype: l26
scsi0: ceph:vm-106-disk-0,discard=on,iothread=1,ssd=1,size=16G
scsihw: virtio-scsi-single
tags: debian12;prod
unused0: local-zfs:vm-106-disk-9

[before-upgrade]
scsi0: local-zfs:vm-106-disk-0,size=8G
snaptime: 1700000000
"""),
    # Windows 11 on remote node, fully compliant
    107: ("pve2", "running", """\
agent: 1
bios: ovmf
boot: order=scsi0
cpu: x86-64-v2-AES
efidisk0: ceph:vm-107-disk-1,size=1M
machine: pc-q35-11.0+pve2
memory: 8192
name: ws11.example.com
net0: virtio=BC:24:11:00:01:07,bridge=vmbr0
onboot: 1
ostype: win11
scsi0: ceph:vm-107-disk-0,cache=writeback,discard=on,iothread=1,ssd=1,size=100G
scsihw: virtio-scsi-single
tags: win11
tpmstate0: ceph:vm-107-disk-2,size=4M,version=v2.0
"""),
    # Stopped test VM: onboot on (non-prod), cpu host, KSM off, not in a backup job
    108: ("pve1", "stopped", """\
agent: 1
allow-ksm: 0
boot: order=scsi0
cpu: host
machine: q35
memory: 2048
name: testbox.example.com
net0: virtio=BC:24:11:00:01:08,bridge=vmbr0
onboot: 1
ostype: l26
scsi0: local-zfs:vm-108-disk-0,discard=on,iothread=1,ssd=1,size=8G
scsihw: virtio-scsi-single
startup: order=5,up=30
tags: test
"""),
    # Debian 10 (EOL) on remote node, legacy boot, outdated QEMU
    201: ("pve2", "running", """\
agent: 1
boot: cdn
bootdisk: virtio0
memory: 1024
name: legacy.example.com
net0: virtio=BC:24:11:00:02:01,bridge=vmbr0
onboot: 1
ostype: l26
tags: debian10
virtio0: local-zfs:vm-201-disk-0,size=20G
"""),
    # Template: must be ignored
    900: ("pve1", "stopped", """\
name: tpl-debian
template: 1
scsi0: local-zfs:base-900-disk-0,size=8G
"""),
}

# Guest agent behaviour per local VM: osinfo dict, "nobsd" (no osinfo), "dead"
AGENTS_LOCAL = {
    102: {"id": "mswindows", "name": "Microsoft Windows", "pretty-name": "Windows Server 2019 Standard",
          "kernel-release": "17763", "variant-id": "server"},
    103: {"id": "debian", "name": "Debian GNU/Linux", "pretty-name": "Debian GNU/Linux 12 (bookworm)",
          "version-id": "12", "kernel-release": "6.1.0-28-amd64"},
    104: "dead",
    105: "nobsd",
    106: {"id": "debian", "name": "Debian GNU/Linux", "version-id": "12",
          "kernel-release": "6.1.0-28-amd64"},
}
# QMP balloon driver state per local VM (True = driver reports stats)
QMP_LOCAL = {101: True, 102: False, 103: True, 105: True, 106: True}
OUTDATED_QEMU_LOCAL = {106}

# Host CPU flags: pve1 (local) supports x86-64-v4, pve2 only v3 -> CPUs differ
_V3 = ("fpu vme sse sse2 ssse3 sse4_1 sse4_2 cx16 lahf_lm popcnt aes avx avx2 bmi1 bmi2 f16c "
       "fma abm movbe xsave vmx")
CPU_FLAGS = {"pve1": _V3 + " avx512f avx512bw avx512cd avx512dq avx512vl",
             "pve2": _V3}

API = {
    "/storage": [
        {"storage": "local", "type": "dir", "content": "iso,vztmpl,backup"},
        {"storage": "local-zfs", "type": "zfspool", "pool": "rpool/data", "content": "images,rootdir"},
        {"storage": "hddpool", "type": "zfspool", "pool": "tank", "content": "images"},
        {"storage": "local-lvm", "type": "lvmthin", "vgname": "pve", "thinpool": "data",
         "content": "images,rootdir"},
        {"storage": "ceph", "type": "rbd", "pool": "vms", "content": "images", "shared": 1},
        {"storage": "san01", "type": "lvm", "vgname": "vg_san01", "content": "images", "shared": 1},
        {"storage": "nas", "type": "nfs", "content": "images,backup", "shared": 1},
    ],
    "/cluster/backup": [
        {"id": "backup-daily", "all": 1, "exclude": "108", "enabled": 1},
        {"id": "backup-off", "vmid": "108", "enabled": 0},
    ],
    "/nodes/pve1/qemu/101/status/current": {"status": "running",
                                            "running-machine": "pc-i440fx-9.2+pve1"},
    # remote node pve2
    "/nodes/pve2/qemu/107/agent/get-osinfo": {"result": {
        "id": "mswindows", "name": "Microsoft Windows", "pretty-name": "Windows 10 Pro",
        "kernel-release": "26100", "variant-id": "client"}},
    "/nodes/pve2/qemu/201/agent/get-osinfo": {"result": {
        "id": "debian", "name": "Debian GNU/Linux", "version-id": "10",
        "kernel-release": "4.19.0-27-amd64"}},
    "/nodes/pve2/qemu/107/status/current": {
        "status": "running", "running-machine": "pc-q35-11.0+pve2", "running-qemu": "11.0.0",
        "ballooninfo": {"actual": 8589934592, "free_mem": 1000, "total_mem": 2000}},
    "/nodes/pve2/qemu/201/status/current": {
        "status": "running", "running-machine": "pc-i440fx-9.2+pve1", "running-qemu": "9.2.0",
        "ballooninfo": {"actual": 1073741824}},
    "/nodes/pve2/status": {"cpuinfo": {"model": "Intel(R) Xeon(R) E-2236", "cpus": 12,
                                       "flags": CPU_FLAGS["pve2"]}},
    "/nodes/pve2/apt/versions": [{"Package": "pve-qemu-kvm", "Version": "11.0.0-3"}],
    "/nodes/pve2/disks/list": [
        {"devpath": "/dev/nvme0n1", "type": "nvme", "serial": "S5GXNX0T123456",
         "by_id_link": "/dev/disk/by-id/nvme-Samsung_SSD_980_S5GXNX0T123456"}],
    "/nodes/pve2/disks/zfs/rpool": {"name": "rpool", "children": [
        {"name": "nvme-Samsung_SSD_980_S5GXNX0T123456-part3", "leaf": 1}]},
    "/nodes/pve1/ceph/osd": {"root": {"children": [{"type": "host", "children": [
        {"type": "osd", "device_class": "ssd"}, {"type": "osd", "device_class": "nvme"}]}]}},
    "/nodes/pve2/ceph/osd": {"root": {"children": [{"type": "host", "children": [
        {"type": "osd", "device_class": "ssd"}]}]}},
}

# /etc/pve files that qmlint reads directly (same content as the API answers above)
STORAGE_CFG = """\
dir: local
\tpath /var/lib/vz
\tcontent iso,vztmpl,backup

zfspool: local-zfs
\tpool rpool/data
\tsparse
\tcontent images,rootdir

zfspool: hddpool
\tpool tank
\tcontent images

lvmthin: local-lvm
\tthinpool data
\tvgname pve
\tcontent images,rootdir

rbd: ceph
\tpool vms
\tcontent images
\tkrbd 0

lvm: san01
\tvgname vg_san01
\tcontent images
\tshared 1

nfs: nas
\texport /export/vms
\tpath /mnt/pve/nas
\tserver 10.0.0.5
\tcontent images,backup
"""

JOBS_CFG = """\
vzdump: backup-daily
\tschedule 21:00
\tall 1
\tenabled 1
\texclude 108
\tmode snapshot
\tstorage nas

vzdump: backup-off
\tschedule sun 02:00
\tenabled 0
\tvmid 108

realm-sync: sync-ldap
\tschedule daily
\trealm ldap
"""

# HA: 102 replicated to pve2 (ok), 107 on Ceph (ok), 201 local without replication + error,
# 103 ignored. 106 is prod on Ceph without HA -> recommendation.
HA_RESOURCES = """\
vm: 102
\tstate started
\tgroup prefer-pve1
\tmax_restart 1

vm: 103
\tstate ignored

vm: 107
\tstate started

vm: 201
\tstate started
"""
HA_STATUS = {"master_node": "pve1", "node_status": {"pve1": "online", "pve2": "online"},
             "service_status": {"vm:102": {"node": "pve1", "state": "started", "running": 1},
                                "vm:103": {"node": "pve1", "state": "started"},
                                "vm:107": {"node": "pve2", "state": "started", "running": 1},
                                "vm:201": {"node": "pve2", "state": "error"}}}
HA_GROUPS = """\
group: prefer-pve1
\tnodes pve1:2,pve2:1
\tnofailback 0
\trestricted 0
"""
REPLICATION_CFG = """\
local: 102-0
\ttarget pve2
\tschedule */15
"""

USER_CFG = """\
user:root@pam:1:0::::::
pool:infra:Infrastructure:101,102::
"""

# Local disk layout for the fake zpool / pvs / lsblk on pve1
LOCAL = {
    "zpool": {"rpool": ["/dev/nvme0n1p3"], "tank": ["/dev/sdb", "/dev/sdc"]},
    "zpool_logs": {"tank": ["/dev/nvme0n1p4"]},
    "pvs": [["/dev/sda3", "pve"]],
    "ceph_classes": ["ssd", "nvme"],
    "lsblk": {"/dev/nvme0n1p3": [["0", "part"], ["0", "disk"]],
              "/dev/nvme0n1p4": [["0", "part"], ["0", "disk"]],
              "/dev/sda3": [["1", "part"], ["1", "disk"]],
              "/dev/sdb": [["1", "disk"]], "/dev/sdc": [["1", "disk"]]},
}


def resources():
    out = []
    for vmid, (node, status, conf) in VMS.items():
        name = next((l.split(":", 1)[1].strip() for l in conf.splitlines()
                     if l.startswith("name:")), "VM %d" % vmid)
        r = {"type": "qemu", "vmid": vmid, "node": node, "status": status, "name": name}
        if "template: 1" in conf:
            r["template"] = 1
        out.append(r)
    out.append({"type": "lxc", "vmid": 300, "node": "pve1", "status": "running", "name": "ct1"})
    return out


class Cluster(object):
    """A built fixture with running fake sockets. Use as context manager."""

    def __init__(self, single=False, files=True):
        """single: only node pve1 (no pvesh needed at all); files: write storage.cfg etc."""
        self.single = single
        self.vms = dict((k, v) for k, v in VMS.items() if not single or v[0] == "pve1")
        self.dir = tempfile.mkdtemp(prefix="qmlint-test.")
        self.pve = os.path.join(self.dir, "pve")
        self.run = os.path.join(self.dir, "run")
        self.state = os.path.join(self.dir, "state.json")
        self.log = os.path.join(self.dir, "pvesh.log")
        self.readlog = os.path.join(self.dir, "pvesh-all.log")
        self.cache = os.path.join(self.dir, "cache")
        self.cpuinfo = os.path.join(self.dir, "cpuinfo")
        with open(self.cpuinfo, "w") as f:
            f.write("processor\t: 0\nmodel name\t: AMD EPYC\nflags\t\t: %s\n\n"
                    % CPU_FLAGS["pve1"])
        self._procs = []
        self._servers = []
        os.makedirs(self.run)
        for vmid, (node, status, conf) in self.vms.items():
            d = os.path.join(self.pve, "nodes", node, "qemu-server")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "%d.conf" % vmid), "w") as f:
                f.write(conf)
        os.makedirs(os.path.join(self.pve, "nodes", "pve1", "lxc"), exist_ok=True)
        os.symlink("nodes/pve1", os.path.join(self.pve, "local"))
        vmlist = dict((str(k), {"node": v[0], "type": "qemu", "version": 1})
                      for k, v in self.vms.items())
        vmlist["300"] = {"node": "pve1", "type": "lxc", "version": 1}
        self.write(".vmlist", json.dumps({"version": 1, "ids": vmlist}))
        if files and not single:
            os.makedirs(os.path.join(self.pve, "ha"))
            self.write("ha/resources.cfg", HA_RESOURCES)
            self.write("ha/manager_status", json.dumps(HA_STATUS))
            self.write("ha/groups.cfg", HA_GROUPS)
            self.write("replication.cfg", REPLICATION_CFG)
        if files:
            self.write("storage.cfg", STORAGE_CFG)
            self.write("jobs.cfg", JOBS_CFG)
            self.write("user.cfg", USER_CFG)
        res = [r for r in resources() if r["vmid"] in self.vms or r["type"] == "lxc"]
        state = {"api": API, "resources": res, "local": LOCAL}
        with open(self.state, "w") as f:
            json.dump(state, f)
        self._start_fakes()

    def write(self, name, text):
        with open(os.path.join(self.pve, name), "w") as f:
            f.write(text)

    def _start_fakes(self):
        import fakes  # tests/fakes.py
        for vmid, mode in AGENTS_LOCAL.items():
            self._servers.append(fakes.serve_qga(os.path.join(self.run, "%d.qga" % vmid), mode))
        for vmid, active in QMP_LOCAL.items():
            self._servers.append(fakes.serve_qmp(os.path.join(self.run, "%d.qmp" % vmid), active))
        # pid files: a process looking like QEMU ('-id <vmid>' in its command line);
        # an outdated QEMU is a deleted binary copy. Stopped VMs get a stale pid file.
        self.outdated_qemu = False          # could a deleted-binary QEMU be simulated here?
        for vmid, (node, status, _) in self.vms.items():
            if node != "pve1":
                continue
            pid = None
            if status != "running":
                pid = 999999
            elif vmid in OUTDATED_QEMU_LOCAL and sys.platform.startswith("linux"):
                pid = fakes.spawn_deleted_binary(self.dir, vmid)
                self.outdated_qemu = pid is not None
            if pid is None:
                pid = fakes.spawn_qemu_like(vmid)
            if pid != 999999:
                self._procs.append(pid)
            with open(os.path.join(self.run, "%d.pid" % vmid), "w") as f:
                f.write(str(pid))

    def env(self, **extra):
        env = dict(os.environ)
        env.update({
            "PATH": BIN + os.pathsep + env.get("PATH", ""),
            "QMLINT_PVE_DIR": self.pve,
            "QMLINT_TEST_CONF_DIR": self.pve,      # where the fake pvesh finds the configs
            "QMLINT_RUN_DIR": self.run,
            "QMLINT_TEST_STATE": self.state,
            "QMLINT_TEST_LOG": self.log,
            "QMLINT_TEST_READLOG": self.readlog,
            "QMLINT_CACHE_DIR": self.cache,
            "QMLINT_CPUINFO": self.cpuinfo,
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_COLOR": "1",
            "COLUMNS": "400",
        })
        env.pop("QMLINT_JUST_UPDATED", None)
        env.update(extra)
        return env

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(l) for l in f if l.strip()]

    def api_calls(self):
        """All pvesh invocations (reads and writes) as 'method path'."""
        if not os.path.exists(self.readlog):
            return []
        with open(self.readlog) as f:
            return [l.strip() for l in f if l.strip()]

    def conf(self, vmid):
        node = VMS[vmid][0]
        with open(os.path.join(self.pve, "nodes", node, "qemu-server", "%d.conf" % vmid)) as f:
            return f.read()

    def close(self):
        for s in self._servers:
            s.close()
        for pid in self._procs:
            try:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
            except OSError:
                pass
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
