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
import re
import os
import shutil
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
tags: openbsd;appliance;mail

[pre-upgrade]
description: before 7.8
machine: q35
snaptime: @DAYS:100@
vmstate: local-lvm:vm-104-state-pre-upgrade

[weekly]
parent: pre-upgrade
snaptime: @DAYS:40@

[fresh]
parent: weekly
snaptime: @DAYS:2@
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
tags: prod;debian12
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
    # Windows 11 by OS type/tag only (stopped): UEFI without EFI disk and TPM, balloon off,
    # migrate lock left over
    109: ("pve1", "stopped", """\
agent: 1
balloon: 0
bios: ovmf
boot: order=scsi0
cpu: x86-64-v2-AES
lock: migrate
machine: pc-q35-9.0+pve0
memory: 8192
name: kiosk11.example.com
net0: virtio=BC:24:11:00:01:09,bridge=vmbr0
onboot: 0
ostype: win11
scsi0: local-zfs:vm-109-disk-0,discard=on,iothread=1,ssd=1,size=64G
scsihw: virtio-scsi-single
tags: test;win11
"""),
    # Template: must be ignored
    900: ("pve1", "stopped", """\
name: tpl-debian
template: 1
scsi0: local-zfs:base-900-disk-0,size=8G
"""),
}

# --------------------------------------------------------------------------
# Containers: node, status, config. Edge cases for every CT check.
# --------------------------------------------------------------------------
CTS = {
    # compliant
    300: ("pve1", "running", """\
arch: amd64
cores: 1
features: nesting=1
hostname: dns01
memory: 512
net0: name=eth0,bridge=vmbr0,ip=dhcp,type=veth
onboot: 1
ostype: debian
rootfs: local-zfs:subvol-300-disk-0,size=8G
startup: order=1
tags: debian12
unprivileged: 1

[before-dist-upgrade]
snaptime: @DAYS:10@
"""),
    # Docker without keyctl, volume mount point not in backup
    301: ("pve1", "running", """\
features: nesting=1
hostname: docker1
mp0: local-zfs:subvol-301-disk-1,mp=/var/lib/docker,size=50G
onboot: 1
ostype: ubuntu
rootfs: local-zfs:subvol-301-disk-0,size=16G
tags: ubuntu24;docker
unprivileged: 1
"""),
    # remote (SSH): bind mount without shared=1 in a cluster, device lines, UID map
    302: ("pve2", "running", """\
features: nesting=1
hostname: jellyfin
mp0: ceph:vm-302-disk-1,mp=/config,backup=1,size=10G
mp1: /mnt/media,mp=/media
onboot: 1
ostype: debian
rootfs: ceph:vm-302-disk-0,size=8G
tags: debian12
unprivileged: 1
lxc.cgroup2.devices.allow: c 226:* rwm
lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir
lxc.idmap: u 0 100000 1000
lxc.idmap: u 1000 1000 1
"""),
    # remote, privileged + nesting, EOL, AppArmor off, all capabilities
    303: ("pve2", "running", """\
features: nesting=1
hostname: vpn
onboot: 1
ostype: debian
rootfs: ceph:vm-303-disk-0,size=4G
tags: debian11
lxc.apparmor.profile: unconfined
lxc.cap.drop:
lxc.cgroup2.devices.allow: c 10:200 rwm
"""),
    # stopped on ZFS (OS read from the subvol), bind mount on a shared storage with shared=1
    304: ("pve1", "stopped", """\
features: nesting=1
hostname: nassync
mp0: /mnt/pve/nas/sync,mp=/sync,shared=1
onboot: 0
ostype: debian
rootfs: local-zfs:subvol-304-disk-0,size=8G
tags: test;debian12
unprivileged: 1
"""),
    # stopped on LVM-thin (OS not readable), OS tag says EOL, excluded from backup
    305: ("pve1", "stopped", """\
hostname: oldapp
onboot: 0
ostype: centos
rootfs: local-lvm:vm-305-disk-0,size=8G
tags: centos7
unprivileged: 1
"""),
    # unmanaged OS: OS checks skipped
    306: ("pve1", "running", """\
hostname: router
onboot: 1
ostype: unmanaged
rootfs: local-zfs:subvol-306-disk-0,size=2G
startup: order=0
unprivileged: 1
lxc.cgroup2.devices.allow: c 10:200 rwm
"""),
    # remote, privileged Docker without nesting
    307: ("pve2", "running", """\
hostname: cirunner
mp0: ceph:vm-307-disk-1,mp=/builds,backup=1,size=20G
onboot: 1
ostype: ubuntu
rootfs: ceph:vm-307-disk-0,size=16G
tags: ubuntu22;docker
"""),
    # Alpine: no systemd, no nesting needed
    309: ("pve1", "running", """\
hostname: smtp
onboot: 1
ostype: alpine
rootfs: local-zfs:subvol-309-disk-0,size=2G
tags: alpine3.25
unprivileged: 1
"""),
    # prod, HA with local rootfs, lock left over
    310: ("pve1", "running", """\
features: nesting=1
hostname: db01
lock: backup
mp0: ceph:vm-310-disk-1,mp=/var/lib/postgresql,backup=1,size=50G
onboot: 1
ostype: debian
rootfs: local-zfs:subvol-310-disk-0,size=8G
tags: prod;debian12
unprivileged: 1
"""),
    # wrong ostype, unused volume, pending change
    311: ("pve1", "running", """\
features: nesting=1
hostname: wiki
memory: 1024
onboot: 1
ostype: ubuntu
rootfs: local-zfs:subvol-311-disk-0,size=8G
tags: debian12
unprivileged: 1
unused0: local-zfs:subvol-311-disk-1

[pve:pending]
memory: 2048

[pre-migration]
snaptime: @DAYS:120@
"""),
    # template: ignored
    399: ("pve1", "stopped", """\
hostname: tpl-ct
ostype: debian
rootfs: local-zfs:basevol-399-disk-0,size=2G
template: 1
"""),
}

_DEB12 = 'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nNAME="Debian GNU/Linux"\nVERSION_ID="12"\nID=debian\n'
_DEB11 = 'PRETTY_NAME="Debian GNU/Linux 11 (bullseye)"\nNAME="Debian GNU/Linux"\nVERSION_ID="11"\nID=debian\n'
_UBU24 = 'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nNAME="Ubuntu"\nVERSION_ID="24.04"\nID=ubuntu\n'
_UBU22 = 'PRETTY_NAME="Ubuntu 22.04.5 LTS"\nNAME="Ubuntu"\nVERSION_ID="22.04"\nID=ubuntu\n'
_ALP = 'NAME="Alpine Linux"\nID=alpine\nVERSION_ID=3.25.1\nPRETTY_NAME="Alpine Linux v3.25"\n'
# What is inside each CT: os-release, how /etc/os-release links to it, dockerd
CT_FILES = {
    300: (_DEB12, "relative", False), 301: (_UBU24, "absolute", True),
    302: (_DEB12, "file", False), 303: (_DEB11, "file", False), 304: (_DEB12, "relative", False),
    306: ("ID=openwrt\n", "file", False), 307: (_UBU22, "file", True),
    309: (_ALP, "file", False), 310: (_DEB12, "file", False), 311: (_DEB12, "file", False),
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
# pve2 seen from pve2 itself (the SSH collector): same answers as the API below
AGENTS_PVE2 = {
    107: {"id": "mswindows", "name": "Microsoft Windows", "pretty-name": "Windows 10 Pro",
          "kernel-release": "26100", "variant-id": "client"},
    201: {"id": "debian", "name": "Debian GNU/Linux", "version-id": "10",
          "kernel-release": "4.19.0-27-amd64"},
}
QMP_PVE2 = {107: True, 201: False}
OUTDATED_QEMU_PVE2 = {201}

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
    "/cluster/tasks": [
        {"upid": "UPID:pve1:00001:vzdump:310", "node": "pve1", "type": "vzdump", "id": "310",
         "user": "root@pam", "starttime": 1700000000},
        {"upid": "UPID:pve1:00002:qmstart:103", "node": "pve1", "type": "qmstart", "id": "103",
         "user": "root@pam", "starttime": 1700000000, "endtime": 1700000005, "status": "OK"},
    ],
    "/cluster/backup": [
        {"id": "backup-daily", "all": 1, "exclude": "108,305", "enabled": 1},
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
    # ISOs that exist (an undo of an eject checks this)
    "/nodes/pve1/storage/local-zfs/content/local-zfs:vm-106-disk-9": {
        "volid": "local-zfs:vm-106-disk-9", "size": 10737418240, "format": "raw"},
    "/nodes/pve1/storage/local/content/local:iso/virtio-win-0.1.266.iso": {
        "volid": "local:iso/virtio-win-0.1.266.iso", "format": "iso"},
    "/nodes/pve1/storage/local/content/local:iso/openbsd79.iso": {
        "volid": "local:iso/openbsd79.iso", "format": "iso"},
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
\texclude 108,305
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
ct: 310
\tstate started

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
                                "vm:201": {"node": "pve2", "state": "error"},
                                "ct:310": {"node": "pve1", "state": "started", "running": 1}}}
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
    for vmid, (node, status, conf) in CTS.items():
        name = next(l.split(":", 1)[1].strip() for l in conf.splitlines()
                    if l.startswith("hostname:"))
        r = {"type": "lxc", "vmid": vmid, "node": node, "status": status, "name": name}
        if "template: 1" in conf:
            r["template"] = 1
        out.append(r)
    return out


def days(conf):
    """@DAYS:n@ -> epoch time n days ago (snapshot times)."""
    import time
    return re.sub(r"@DAYS:(\d+)@", lambda m: str(int(time.time()) - int(m.group(1)) * 86400 - 600),
                  conf)


class Cluster(object):
    """A built fixture with running fake sockets. Use as context manager."""

    def __init__(self, single=False, files=True):
        """single: only node pve1 (no pvesh needed at all); files: write storage.cfg etc."""
        self.single = single
        self.vms = dict((k, v) for k, v in VMS.items() if not single or v[0] == "pve1")
        self.cts = dict((k, v) for k, v in CTS.items() if not single or v[0] == "pve1")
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
        with open(self.cpuinfo + "-pve2", "w") as f:
            f.write("processor\t: 0\nmodel name\t: Xeon\nflags\t\t: %s\n\n" % CPU_FLAGS["pve2"])
        self.run2 = os.path.join(self.dir, "run-pve2")
        os.makedirs(self.run2)
        self.fs = os.path.join(self.dir, "fs")
        self._build_cts()
        self.sshcfg = os.path.join(self.dir, "ssh.json")
        self.sshlog = os.path.join(self.dir, "ssh.log")
        os.makedirs(os.path.join(self.dir, "systemd"))
        with open(self.sshcfg, "w") as f:
            json.dump({n: {"QMLINT_RUN_DIR": self.run if n == "pve1" else self.run2,
                           "QMLINT_CPUINFO": self.cpuinfo + ("" if n == "pve1" else "-pve2"),
                           "QMLINT_CGROUP_DIR": self.cg(n), "QMLINT_PROC_DIR": self.proc(n)}
                       for n in ("pve1", "pve2")}, f)
        self._servers = []
        os.makedirs(self.run)
        for vmid, (node, status, conf) in self.vms.items():
            d = os.path.join(self.pve, "nodes", node, "qemu-server")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "%d.conf" % vmid), "w") as f:
                f.write(days(conf))
        os.makedirs(os.path.join(self.pve, "nodes", "pve1", "lxc"), exist_ok=True)
        for vmid, (node, status, conf) in self.cts.items():
            d = os.path.join(self.pve, "nodes", node, "lxc")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "%d.conf" % vmid), "w") as f:
                f.write(days(conf))
        os.symlink("nodes/pve1", os.path.join(self.pve, "local"))
        vmlist = dict((str(k), {"node": v[0], "type": "qemu", "version": 1})
                      for k, v in self.vms.items())
        vmlist.update((str(k), {"node": v[0], "type": "lxc", "version": 1})
                      for k, v in self.cts.items())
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
            self.write("datacenter.cfg", "tag-style: ordering=config\n")   # canonical tag order
        res = [r for r in resources() if r["vmid"] in self.vms or r["vmid"] in self.cts]
        state = {"api": API, "resources": res, "local": LOCAL}
        with open(self.state, "w") as f:
            json.dump(state, f)
        self._tool_answers(LOCAL)
        self._start_fakes()

    def cg(self, node):
        return os.path.join(self.dir, "cg-" + node)

    def proc(self, node):
        return os.path.join(self.dir, "proc-" + node)

    def _build_cts(self):
        """cgroup + /proc layout of running CTs, the ZFS subvol of stopped ones."""
        for n in ("pve1", "pve2"):
            os.makedirs(self.cg(n))
            os.makedirs(os.path.join(self.proc(n), "self"))        # "there is a /proc here"
        for vmid, (node, status, conf) in self.cts.items():
            files = CT_FILES.get(vmid)
            if status == "running":
                pid = 40000 + vmid
                ns = os.path.join(self.cg(node), str(vmid), "ns")
                os.makedirs(os.path.join(ns, "init.scope"))
                open(os.path.join(ns, "cgroup.procs"), "w").close()        # empty, as on PVE
                with open(os.path.join(ns, "init.scope", "cgroup.procs"), "w") as f:
                    f.write("%d\n" % pid)
                root = os.path.join(self.proc(node), str(pid), "root")
            elif "local-zfs:subvol-" in conf:
                vol = re.search(r"local-zfs:(subvol-[\w-]+)", conf).group(1)
                root = os.path.join(self.fs, "rpool", "data", vol)
            else:
                continue
            if not files:
                continue
            text, link, docker = files
            os.makedirs(os.path.join(root, "etc"))
            os.makedirs(os.path.join(root, "usr", "lib"))
            os.makedirs(os.path.join(root, "usr", "bin"))
            target = os.path.join(root, "etc", "os-release")
            if link == "file":
                with open(target, "w") as f:
                    f.write(text)
            else:
                with open(os.path.join(root, "usr", "lib", "os-release"), "w") as f:
                    f.write(text)
                os.symlink("../usr/lib/os-release" if link == "relative" else "/usr/lib/os-release",
                           target)
            if docker:
                open(os.path.join(root, "usr", "bin", "dockerd"), "w").close()

    def write(self, name, text):
        with open(os.path.join(self.pve, name), "w") as f:
            f.write(text)

    def _start_fakes(self):
        import fakes  # tests/fakes.py
        for vmid, mode in AGENTS_LOCAL.items():
            self._servers.append(fakes.serve_qga(os.path.join(self.run, "%d.qga" % vmid), mode))
        for vmid, active in QMP_LOCAL.items():
            self._servers.append(fakes.serve_qmp(os.path.join(self.run, "%d.qmp" % vmid), active))
        self._qemu_procs("pve1", self.run, OUTDATED_QEMU_LOCAL)
        if self.single:
            return
        # pve2 as seen by the SSH collector running "there"
        for vmid, mode in AGENTS_PVE2.items():
            self._servers.append(fakes.serve_qga(os.path.join(self.run2, "%d.qga" % vmid), mode))
        for vmid, active in QMP_PVE2.items():
            self._servers.append(fakes.serve_qmp(os.path.join(self.run2, "%d.qmp" % vmid), active))
        self._qemu_procs("pve2", self.run2, OUTDATED_QEMU_PVE2)

    def _qemu_procs(self, node, run_dir, outdated):
        """Pid files and the /proc entries of the QEMU processes (no real processes: starting
        thousands of them is slow). Stopped VMs on pve1 get a stale pid file."""
        for vmid, (n, status, _) in self.vms.items():
            if n != node:
                continue
            pid = 50000 + vmid
            if status == "running" or node != "pve1":
                d = os.path.join(self.proc(node), str(pid))
                os.makedirs(d)
                with open(os.path.join(d, "cmdline"), "w") as f:
                    f.write("/usr/bin/kvm\0-id\0%d\0-name\0vm\0" % vmid)
                os.symlink("/usr/bin/qemu-system-x86_64" + (" (deleted)" if vmid in outdated
                                                            else ""), os.path.join(d, "exe"))
            with open(os.path.join(run_dir, "%d.pid" % vmid), "w") as f:
                f.write(str(pid))

    def _tool_answers(self, local):
        """What the fake ceph/lsblk/pvs/zpool print: ready-made text files, so that these can
        be tiny shell scripts instead of a Python start each."""
        d = os.path.join(self.dir, "tools")
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        nodes = [{"id": -1, "type": "root", "name": "default"}]
        nodes += [{"id": i, "type": "osd", "device_class": c}
                  for i, c in enumerate(local["ceph_classes"])]
        files = {"ceph": json.dumps({"nodes": nodes, "stray": []}) + "\n",
                 "pvs": "".join("  %s|%s\n" % tuple(x) for x in local["pvs"])}
        for dev, rows in local["lsblk"].items():
            files["lsblk." + dev.rsplit("/", 1)[-1]] = "".join("%s %s\n" % tuple(x) for x in rows)
        for pool, devs in local["zpool"].items():
            text = "%s\t1T\t100G\t900G\n" % pool + "".join("\t%s\t1T\t-\t-\n" % x for x in devs)
            logs = local.get("zpool_logs", {}).get(pool)
            if logs:
                text += "logs\t-\t-\t-\n" + "".join("\t%s\t100G\t-\t-\n" % x for x in logs)
            files["zpool." + pool] = text
        for name, text in files.items():
            with open(os.path.join(d, name), "w") as f:
                f.write(text)

    def env(self, **extra):
        env = dict(os.environ)
        env.update({
            "PATH": BIN + os.pathsep + env.get("PATH", ""),
            "QMLINT_PVE_DIR": self.pve,
            "QMLINT_TEST_CONF_DIR": self.pve,      # where the fake pvesh finds the configs
            "QMLINT_RUN_DIR": self.run,
            "QMLINT_TEST_STATE": self.state,
            "QMLINT_TEST_PYTHON": sys.executable,
            "QMLINT_TEST_LOG": self.log,
            "QMLINT_TEST_READLOG": self.readlog,
            "QMLINT_CACHE_DIR": self.cache,
            "QMLINT_CPUINFO": self.cpuinfo,
            "QMLINT_CGROUP_DIR": self.cg("pve1"),
            "QMLINT_PROC_DIR": self.proc("pve1"),
            "QMLINT_FS_PREFIX": self.fs,
            "QMLINT_TEST_SSH": self.sshcfg,
            "QMLINT_TEST_SSH_LOG": self.sshlog,
            "QMLINT_SYSTEMD_DIR": os.path.join(self.dir, "systemd"),
            "QMLINT_JOURNAL_FILE": os.path.join(self.dir, "journal.log"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_COLOR": "1",
            "COLUMNS": "400",
        })
        env.pop("QMLINT_JUST_UPDATED", None)
        for name in [n for n in env if n.lower().endswith("_proxy")]:
            del env[name]                      # the same result on every machine
        env.update(extra)
        return env

    def patch_state(self, fn):
        """fn(state dict) changes the fake API state."""
        with open(self.state) as f:
            st = json.load(f)
        fn(st)
        with open(self.state, "w") as f:
            json.dump(st, f)
        self._tool_answers(st["local"])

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
        if vmid in CTS:
            path = os.path.join(self.pve, "nodes", CTS[vmid][0], "lxc", "%d.conf" % vmid)
        else:
            path = os.path.join(self.pve, "nodes", VMS[vmid][0], "qemu-server", "%d.conf" % vmid)
        with open(path) as f:
            return f.read()

    def ssh_calls(self):
        if not os.path.exists(self.sshlog):
            return []
        with open(self.sshlog) as f:
            return [l.strip() for l in f if l.strip()]

    def close(self):
        for s in self._servers:
            s.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
