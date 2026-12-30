# qmlint

Linter and fixer for Proxmox VE VMs: checks disk, controller, agent, boot and backup settings
against best practices and fixes them safely.

One colour-coded table for all VMs in the cluster, grouped by OS, with every setting that
should be changed (red), could be changed (yellow) or is already fine (green) - plus guided,
confirm-first fixes.

Fast: VM configs, storages and backup jobs are read straight from `/etc/pve`, guest agents
and QEMU through their local sockets. On a single-node host a run needs no `pvesh` call at
all (typically under a second); in a cluster one call fetches the status of the other nodes.

> Not affiliated with or endorsed by Proxmox Server Solutions GmbH.

## Install

On a Proxmox VE node, as root:

```bash
curl -fsSL https://github.com/ogamingSCV/qmlint/releases/latest/download/setup.sh | bash
```

Or copy `setup.sh` to the host and run `bash setup.sh`. The installer downloads the latest
release, **verifies its signature**, installs `/usr/local/sbin/qmlint` and adds bash
completion (`qmlint <Tab>` lists the commands, `--only <Tab>` the fix categories, also in
comma lists; qmlint refreshes the completion file itself after updates). Guest names for
`sudo qmlint <Tab>` come from `/var/cache/qmlint/names` (your user cannot read `/etc/pve`),
which every run writes as root:sudo 0640 - group via `[completion] group`. On the first node it then starts the [setup](#setup): the most important settings as
questions. The settings are cluster-wide (`/etc/pve/qmlint/qmlint.conf`), so on the second and
third node it only asks about storages it cannot detect as SSD or HDD, usually none. Running
`setup.sh` again updates qmlint and keeps the settings; `qmlint --init` starts the setup again.

Requirements: Proxmox VE 7+ (Python 3 and OpenSSH are part of every installation).

## Usage

```bash
qmlint                          # report for all VMs and containers of the cluster
qmlint -v                       # + details and findings per VM / CT
qmlint dc1 105                  # only some guests (VMID, name, short hostname or unique prefix)
qmlint --vm / --ct              # only VMs / only containers
qmlint --os linux               # only Linux guests (windows, linux, bsd, other; comma list)
                                # (selections also limit what is collected: faster)
qmlint --wide                   # nothing shortened (FQDN, full boot order, all columns)
qmlint --refresh                # re-detect SSD/HDD storages (otherwise cached for 24 h)

qmlint show dc1                 # one VM/CT in detail: facts, every check, how to fix each finding
qmlint accept web01 raw         # accept findings on purpose (exception, shown as °)
qmlint accepted                 # list exceptions: active, expired, no longer needed
qmlint log [dc1]                # every change qmlint made (who, when, old → new)
qmlint undo last                # revert the newest qmlint run (again: one step further back)
qmlint housekeeping             # planned / due deletions of conversion backups
qmlint config                   # all settings on one screen, with explanation and preview
qmlint --init                   # setup: the most important settings as questions
qmlint autotag enable           # keep tags and colors correct in the background (off by default)
qmlint redo last                # re-apply what the last undo reverted
qmlint <command> --help         # help for one command (show, accept, undo, ...)
qmlint explain                  # list of all checks
qmlint explain discard          # what a check means, why it matters, how to fix it

qmlint --fix                    # plan all safe fixes, apply after typing 'yes'
                                # (or category names from the plan, e.g. 'onboot,tag')
qmlint --fix -i                 # ask y/N per change: needed changes first, then optional ones
qmlint --fix --only             # pick fix categories from a menu (with affected VM counts)
qmlint --fix --only discard,tag # one category (or several) for all VMs in one go
qmlint --fix dc1 --now          # also shut down + start the VM so pending changes apply
```

`--fix` only changes safe settings: cache, discard, iothread, ssd, boot order, guest agent
option, start at boot, OS type, OS tag, ISO eject, SCSI controller where no driver is at
risk, machine version pinning for Windows, the CPU type (`cpu`, see below), a missing EFI
disk for UEFI VMs (`efidisk`) and TPM 2.0 for Windows 11 (`tpm`) - both on the boot disk's
storage -, the balloon device (`balloon`, not for VMs with PCI passthrough) and leftover locks
(`unlock`: only if no task runs for the guest anywhere in the cluster, checked again right
before; `suspended` and `mounted` are never touched). On running VMs most changes become
*pending* and apply at the next full stop/start (`--now` does that for you, with a separate
confirmation and without ever forcing a stop). For containers `--fix` sets `ostype`, the OS
tag, start at boot, `backup=1` on volume mount points (`mpbackup`), `nesting=1` (`nesting`),
`keyctl=1` for Docker (`keyctl`) and removes leftover locks. `--now` restarts containers the
same way (clean shutdown, never forced).

`--fix cpu` sets `host` on a single node or when every node has the same CPU (Windows only
with the `nested` tag, VBS), otherwise the highest x86-64 level all nodes support; other CPU
options are kept. `[cpu] prefer = level` always uses the level.

**Explicit categories** are never part of a plain `--fix`, a bare `yes` or the menu default.
They only run with `--only <category>`, in a terminal: qmlint shows a warning for the
category, asks `y/N/a/q` for every single item (`a` = keep it as an exception), lists the
selection and runs it only after `yes`.

| Category | What it does |
|---|---|
| `snapshot` | deletes snapshots older than `warn_days` (irreversible; name, date, RAM state and description are shown) |
| `unused` | deletes detached disks/volumes (`unusedN`, size shown; irreversible) |
| `nic` | NIC model → `virtio`, MAC kept (Windows: netkvm driver first, new adapter) |
| `diskbackup` | `backup=0` → `backup=1` on VM disks (accept deliberate ones) |
| `bus` | SATA/IDE disk → next free `scsiN`, boot order adjusted; stopped VMs, running ones only with `--now` (Windows: vioscsi driver first) |
| `winscsi` | Windows with the boot disk on SCSI: controller → `virtio-scsi-single` (vioscsi driver first) |
| `machine` | i440fx → q35 (Windows keeps its version number); Linux NIC names change, Windows sees new hardware - `-v` and `qmlint explain machine` say what changes |
| `raw` | removes `lxc.apparmor.profile: unconfined`, an empty `lxc.cap.drop` and the AppArmor `/dev/null` mount from CT configs |
| `qemu` | VMs running an outdated QEMU binary (`Q!`): live migration to the node with the most free RAM (shared storage, CPU type and HA rules permitting; the VM pauses only for the final switch, the downtime is read from the task log) - otherwise a clean restart, marked RESTART/DOWNTIME per VM |
| `unpriv` | privileged CT → unprivileged: shutdown, backup (stop mode, protected) to `[unpriv] storage` (asked and saved on first use), restore with `--unprivileged 1` onto the same storages, `nesting=1`, start, health check; automatic rollback to the original backup if the restore fails or the CT does not run. Refused for bind mounts, device passthrough, raw lines, NFS/CIFS mounts, snapshots, HA and replication. `qmlint undo` restores the archive (changes inside the CT since then are lost) |
| `convbackup` | deletes backups made by `unpriv` conversions (each one checked first; `a` keeps it and cancels a scheduled deletion) |
| `privnesting` | removes `nesting=1` from privileged CTs |

Config changes of explicit categories are logged and can be undone; deleted snapshots and
volumes, bus changes and removed raw lines cannot (the old config is still in the backup of
the run); an `unpriv` conversion is undone by restoring its backup archive. Combine with `--os` to convert only some guests, e.g.
`qmlint --fix --only bus --os linux --now`.

```bash
qmlint --fix --only snapshot            # walk through old snapshots of all guests
qmlint accept web01 snap before-upgrade # keep one snapshot on purpose
```

**Conversion backups.** After `--only unpriv` qmlint asks once for all converted CTs - the
prompt can stay open while you check them: `[d]` delete the backups now, `[s]` delete them in
`keep_days` (14, Enter) or `[k]` keep them. Scheduled deletions are run by
`qmlint-housekeeping.timer` (daily). **It is not part of the installation**: qmlint installs it,
with a one-line notice, on the node where you schedule the first deletion - never before, and
not for `[d]` or `[k]`. `qmlint housekeeping` shows what is planned and runs what is due by hand
(asks for `yes`). Every step is logged to the
journal (`journalctl -t qmlint`) and the change log. Before a deletion qmlint checks that the
backup is exactly the recorded one - same volume ID, creation time, size, qmlint note, still
protected, the storage ID still points to the same server/datastore/namespace or path, the
conversion is in the change log and the CT is still in the state the conversion left it -
otherwise it skips it and shows `~` in `-v`. In a cluster the node where
it was scheduled does the deletion (another node that has the timer takes over 2 days after the due
date; overdue ones show `~`), guarded by a pmxcfs lock; qmlint uses the local
API as root (`pvesh`), no extra credentials. Kept backups are flagged after `keep_days`; `undo`
of a conversion cancels its scheduled deletion.

**Other nodes** are read over SSH: qmlint runs itself on each node (`ssh root@<node> python3 -`,
the root keys PVE sets up between cluster nodes) and collects what only that node can see -
guest agents, QEMU/CT processes, storage media, CPU flags - in one connection per node. If
SSH does not work, that node is read via the API (slower) and qmlint says so; offline nodes
are skipped. `--no-ssh` or `[collect] ssh = no` uses the API only.

### What is checked

| Column | Check |
|---|---|
| Guest OS / agent | agent enabled + reachable, OS detected via agent, end of life, `Q!` = VM runs an outdated QEMU binary |
| OSType / OS tag | match the OS reported by the guest agent (tags like `debian12`, `win2k22`, `rhel9.4`; the minor version is included for RHEL, Rocky, Alma, Oracle (`oracle9.6`), SLES, openSUSE, the BSDs and Alpine - change it per OS in `[tag_format]`) |
| Machine / CPU / FW | q35, pinned version for Windows, CPU type (see below), UEFI + EFI disk (+ TPM for Windows 11) |
| SCSI / Disks | `virtio-scsi-single`, disks on SCSI/VirtIO instead of SATA/IDE, unused disks (`+Nu`) |
| CDISBK | **C**ache, **D**iscard, **I**othread, **S**SD flag (by storage media), **B**alloon driver, **K**SM |
| CD / NIC / Boot dev | no ISO left inserted, VirtIO NIC (~ also: VLAN set by hand although an SDN VNet exists for it), boot order = boot disk only |
| Startup / OnB / Bkp | start order, start at boot (by `prod` / `test` tags; not required for HA VMs), included in a backup job: required for `prod` (✗), optional for all others (~) - accept guests that deliberately have no backup |
| HA | HA state (error, fence, ignored, migrating), HA VMs whose disks are on local storage without replication, `prod` VMs that could be HA (shared storage, 2+ nodes). Hidden when HA is not used |
| S | `L` = lock left in the config (backup, migrate, snapshot ...), VMs and CTs |
| Snap | number of snapshots and age of the oldest: older than 30 days ~, older than 90 ✗, more than 5 ~ (`[snapshots]`); hidden without snapshots. VMs and CTs |

### Containers

The OS is read from `/etc/os-release` inside the CT - no agent needed: running CTs through
their process, stopped CTs on ZFS from the subvol, CTs on other nodes over SSH. Stopped CTs on
LVM-thin/Ceph show `?` (the OS tag is used for the end-of-life hint).

| Check | Rule |
|---|---|
| OS / OSType / OS tag | end of life, `ostype` matches the OS (PVE configures network/hostname by it), OS tag like for VMs; `ostype: unmanaged` skips these |
| Priv | privileged CT ✗ (root in the CT = root on the host) |
| Features | `nesting=1` missing on unprivileged systemd distros (Debian 12+, Ubuntu 22.04+, RHEL 9+ ...) ~; nesting on a privileged CT ✗ |
| Docker | shown if `dockerd` exists; ✗ if `nesting=1` (and `keyctl=1` on unprivileged CTs) is missing |
| Mounts | volume mount point without `backup=1` ✗ (silently not backed up); bind mount: ~ single node, ✗ in a cluster without `shared=1`, ~ with it; unused volumes `+Nu` |
| Raw | `lxc.apparmor.profile: unconfined` / empty `lxc.cap.drop` ~; device lines and UID maps as information (with the `devN:` replacement) |
| Network | VLAN set by hand although an SDN VNet exists for it ~ |
| OnB / Bkp / HA | as for VMs |

### CPU type rules

qmlint reads the CPU flags of every node (local `/proc/cpuinfo`, other nodes via one API call
each, cached for 24 h) and derives the highest x86-64 level each node supports. A VM is
*movable* if it is HA-managed or all its disks (incl. EFI/TPM) are on shared or replicated
storage. Tag VMs that run VMs themselves (KVM, Hyper-V, WSL2, KubeVirt …) with `nested`.

| CPU type | Rule |
|---|---|
| unset / `kvm64` | ✗ always (no AES-NI/AVX) |
| `x86-64-v2` | ~ (no AES-NI) |
| `x86-64-v2-AES` / `v3` / `v4` | ✓ if every node supports the level; otherwise ✗ when movable, ~ with local disks only, ✗ if the VM's own node cannot run it |
| `host` | ✓ single node or identical node CPUs; different CPUs: ✗ movable, ~ local disks only; Windows without `nested`: ~ (VBS) |
| named model (`EPYC-Rome` …) | ✓ |
| tagged `nested` | the CPU type must pass on vmx/svm: `host`, `flags=+nested-virt` or a custom model with `+vmx`/`+svm`, otherwise ✗ |
| RHEL/Rocky/Alma 10+ | below `x86-64-v3` ✗ (via guest agent or OS tag) |

Hints name the highest level all nodes support, e.g. `x86-64-v3,flags=+nested-virt`.
`+n` in the CPU column marks a type with the nested flag; the report footer shows the node
CPUs (`Node CPUs: pve1 v4 · pve2 v3 (differ · highest common level v3)`).

### Change log and undo

Every `--fix` (and `undo`) run saves the complete configs of the guests it touches to
`/etc/pve/qmlint/backup/<run>/<vmid>.conf` before writing, and logs each change in
`/etc/pve/qmlint/changes.log` (time, run, node, user, guest, key, old → new). Both are
cluster-wide, so `log` and `undo` work on every node.

```bash
qmlint log                       # history, grouped by run (undone changes are marked)
qmlint undo                      # the last runs with their state (active / undone)
qmlint undo last                 # newest run with active changes; again = further back
qmlint undo 20261221-140218      # a whole run
qmlint undo snlas910             # the newest run with active changes on this guest
qmlint undo snlas910 onboot      # only this change
qmlint redo last                 # re-apply the most recent undo; again = further forward
```

Every change keeps its own state (active / undone), derived from the log: undo one key of a
big run, and a later `undo last` reverts the rest of that run before going further back.
Undo and redo show a plan and ask for `yes`, like `--fix` (`--now` works too). They set
exactly the changed keys back through the API (pending on running guests). Changes that
someone made since, ISOs that no longer exist and replaced or renamed guests are skipped
and shown - the original configs stay in the backup for manual recovery. Backups older than 90 days and log lines beyond the newest
5000 are removed automatically (`[fix] backup_days`, `log_lines`).

### Exceptions

Deviations that are intended (a privileged CT for an old app, Docker's AppArmor workaround,
`host` CPU on a single node) can be accepted. They stay visible with `°`, but are not
counted, do not turn a guest red and `--fix` leaves them alone.

```bash
qmlint accept snlas910 raw --reason "Docker AppArmor workaround" --until 2027-06-30
qmlint accept snlas910            # pick from the open findings
qmlint unaccept snlas910 raw
qmlint accepted                   # with status: active / expired / no longer needed
```

In `qmlint --fix -i`, `a` accepts a change instead of applying it. Exceptions live in
`/etc/pve/qmlint/accepted` (cluster-wide, they follow the guests; `/etc/qmlint.accepted` on
hosts without `/etc/pve`). One line per exception, easy to edit by hand:

```
# guest       check     [finding]                  [until]            # reason
snlas910      raw       lxc.apparmor.profile       until=2027-06-30   # Docker AppArmor workaround
db01          cpu                                                     # host CPU on purpose
tag:docker    raw       apparmor                                      # every guest tagged docker
*             ksm                                                     # all guests
```

Guest = name, VMID, `tag:<tag>` or `*`. The finding words must all appear in the finding;
without them the line covers every finding of that check. After `until=` the finding counts
again. `--until` also takes a period (`90d`, `12w`, `6m`, `1y`); after `a` in `--fix` and after
`qmlint accept` you are asked for it. Unlike `[checks] ignore` in the config, exceptions are per
guest and stay visible.

## Configuration

`/etc/pve/qmlint/qmlint.conf` holds everything specific to a cluster or customer, is the same
on every node; updates never change its settings (`/etc/qmlint.conf` on hosts without
`/etc/pve`). `qmlint --print-config` shows the commented template.

### Settings screen

`qmlint config` shows all settings on one screen, each with an explanation, its default and, for
tags, a preview with one of your guests:

```
 qmlint settings                                      ● 1 change not saved
──────────────────────────────────────────────────────────────────────────
 ▸ Tags                 VLAN tags               yes
   Auto-tagging         VNet tags               vlan
   Storage            ▸ Node tag                yes  changed
   Checks               Snapshot tag            no
   ...
──────────────────────────────────────────────────────────────────────────
 Tag every guest with the node it is on.
 Preview  103 web01   debian12;web;vlan20 → debian12;web;pve01;vlan20
──────────────────────────────────────────────────────────────────────────
 ↑↓ move  Space change  Enter open  ← back  / search  d diff  s save  q quit
```

- `↑` `↓` move, `→` goes in, `←` or `Esc` back (or `h` `j` `k` `l`), `Space` changes a value, `Enter`
  lists the values with their explanation, `r` resets to the default, `/` searches.
- Nothing is written before `s` and `y`. The previous file is kept as `qmlint.conf.old`, and only
  the changed lines differ, your comments stay.
- Single colors, OS tag names, own end-of-life dates and `[node:<name>]` settings are under "Edit as
  text": your `$EDITOR`, checked before it is saved.

### Setup

`qmlint --init` asks for the most important settings: storages that cannot be detected, VLAN, node
and snapshot tags, tag order, colors and auto-tagging; VNet tags, RHEL support and the CPU type
only if the cluster has them or different CPUs. The value in use (at first the default) is
preselected, so `Enter` all the way changes nothing. It is saved at the end, after a summary.

### Scripts

```bash
qmlint config show                          # own settings and what is new
qmlint config get tags.node
qmlint config set tags.node yes             # checked; writes nothing if it is set already
qmlint config set node:pve01.local-zfs ssd
qmlint config unset tags.node
```

### The file


```ini
[storage]
san01 = ssd                 # shared storages qmlint cannot detect (SAN, NFS, iSCSI)

[node:pve02]
local-zfs = hdd             # local storages: per node (same name, different disks)
update.proxy = http://proxy2.example.local:3128   # any setting, only when run on pve02

[tags]
nonprod = test, dev, schulung

[checks]
ignore = ssd, ksm           # checks this host does not care about

[update]
proxy = http://proxy.example.local:3128
```

The setup asks about the storages of all nodes at once (other nodes are detected over
SSH): shared storages go to `[storage]`, local ones to `[node:<name>]`. Order of precedence
for storage media: `--ssd-storage`/`--hdd-storage`, `[node:<name>]`, `[storage]`, detection.

A node that still has an old `/etc/qmlint.conf` is offered to move it (`[Y/n]`, shows what
goes where): local storages into its `[node:<name>]` section, shared ones into `[storage]`,
settings that differ from the cluster value become node settings - nothing is lost, and
existing cluster values are never overwritten. Without a terminal (cron) nothing is written.

## Guest tag normalization

The existing `tag` check / guided fix now normalizes tags into this order:
environment (the configured prod/nonprod tag sets), OS, runtime, manual tags,
then numerically sorted VLANs. Existing manual tags keep their relative order.
For example: `prod;debian13;docker;ansible;paperless;vlan20;vlan40`.

OS tags use the existing configured OS format; legacy Ubuntu release-number
tags such as `22.04` are recognized only if Ubuntu is independently detected.
An existing `docker` tag is preserved if detection is unavailable or
the known executable paths do not confirm Docker; a positive CT detection
adds it. Only the fixed, bounded VM binary-presence probe described below is executed.

VLAN tags derive from explicitly configured NIC access VLANs (`tag=N`).
Trunks, untagged NICs and invalid VLAN values are not guessed; existing VLAN
tags are retained if any NIC is ambiguous, and confirmed access VLANs are
added. When every configured NIC has a valid explicit access VLAN, stale VLAN
tags are replaced. Tags do not change actual virtual networking.

NICs on an SDN VNet have no VLAN tag of their own. qmlint reads the applied SDN configuration
(`/etc/pve/sdn/.running-config`, not pending changes). `[tags] vlan` is for VLANs set on the
NIC, `[tags] vnet` for VNets - here VLAN 20 and VNet `servers` for it:

| `vlan` | `vnet` | NIC on `vmbr0` with VLAN 20 | NIC on VNet `servers` | |
|---|---|---|---|---|
| `yes` | `vlan` | `vlan20` | `vlan20` | all the same (default) |
| `yes` | `name` | `vlan20` | `servers` | separate |
| `yes` | `both` | `vlan20` | `vlan20;servers` | combined |
| `yes` | `no` | `vlan20` | – | only VLANs set on the NIC |
| `no` | `name` | – | `servers` | only VNets |
| `no` | `no` | – | – | none |

- `–`: network tags of these guests are left as they are. `vlan = no` without `vnet` means none.
- VXLAN and EVPN zones give `vxlanN`. QinQ (two VLANs) and simple zones (none) have no number:
  only the name can be used. A VLAN set on the NIC inside a VNet is not guessed either.
- The name has the color of its VLAN (`vlan*`), unless `[tag_colors]` has a rule for it.
- With `name` or `both`, a tag that equals the name of a VNet belongs to qmlint: `--fix` also
  removes it when the guest leaves that VNet. After going back to `vlan`, such tags count as
  manual tags and stay.
- A name that already has a meaning as a tag (`prod`, `docker`, `debian12`, `vlan30`) is not
  used; the guest gets the number instead.

If a NIC has a VLAN set by hand although a VNet for this VLAN exists on the same bridge, qmlint
shows a hint (`~`, check `vnet`). `[checks] vnet_hint = no` turns it off, `qmlint accept <guest>
vnet` does so for one guest. qmlint never moves a NIC to a VNet itself.

**Node tag.** `[tags] node` can tag every guest with the node it is on, right before the VLANs:
`prod;debian13;docker;web;pve01;vlan20`. For example only while you migrate guests:

| `node` | |
|---|---|
| `no` (default) | node names are ignored: nothing is added, changed or removed, your own tags stay |
| `yes` | adds the tag and replaces the old node name after a migration |
| `remove` | takes away all tags that equal the name of a node, also your own. Set it back to `no` when they are gone |

The tags are written by `qmlint --fix --only tag` or by [auto-tagging](#auto-tagging-in-the-background).
Without auto-tagging the tag stays wrong after a migration until the next `--fix`. qmlint sets no
color for it (Proxmox gives every tag its own), but `pve01 = 0F766E:FFFFFF` in `[tag_colors]`
does. A node name that already has a meaning as a tag (`docker`, `prod`, a VNet name) is not used.

**Snapshot tag.** `[tags] snapshots` can tag guests that have snapshots with their number, right
after the VLANs: `prod;debian13;web;vlan20;snap3`. Searching for `snap` in Proxmox finds them all.

| `snapshots` | |
|---|---|
| `no` (default) | such tags are ignored: nothing is added, changed or removed |
| `yes` | adds the tag, updates the number, removes it when the last snapshot is gone |
| `remove` | takes away all `snap<number>` tags, also your own. Set it back to `no` when they are gone |

Only [auto-tagging](#auto-tagging-in-the-background) (or one `qmlint autotag run`) writes it; `--fix`
does not and a wrong number is no finding. So the number can be as old as the last run, also after
a rollback. The temporary `vzdump` snapshot of a container backup is not counted. The color is amber
(`F59E0B:111827`) unless `[tag_colors]` has a rule such as `snap*`.

Use `qmlint show <guest>` to inspect findings and `qmlint --fix --only tag`
for a confirm-first proposal. The existing `tag` ignore/accept category applies
to the whole normalization.

### Tag ordering, runtime and cluster colors

Configure category order in qmlint.conf. Use every category exactly once:

```ini
[tags]
order = environment, os, runtime, manual, vlan
vlan = yes
vnet = vlan
sorting = prompt

[tag_colors]
mode = prompt
prune_unused = yes
prod = 003366:FFFFFF
test = FACC15:111827
dev = 64748B:FFFFFF
stage = 7C3AED:FFFFFF
ubuntu* = DD4814:FFFFFF
debian* = A80030:FFFFFF
rhel* = DC3545:FFFFFF
docker = 2496ED:111827
podman = 892CA0:FFFFFF
vlan* = D1D5DB:1F2937
```

Environment tags use navy for production, yellow for test, and muted slate
blue for development and purple for staging (aliases retain their default
grouping). `qmlint --print-config` lists every built-in rule. The
distro and engine palette uses recognizable brand-inspired hues. Official
references: [Ubuntu](https://design.ubuntu.com/brand/colour-palette),
[Debian](https://wiki.debian.org/DebianLogo),
[Red Hat](https://www.redhat.com/en/about/brand/standards/color), and
[AlmaLinux](https://almalinux.org/branding/brand-book). Other hues are
chosen defaults rather than asserted official color specifications; exact
overrides can customize each tag.

Sorting and colors are independent. Proxmox's API sorts tags alphabetically
unless Datacenter → Options → Tag Style Override has ordering set to
configuration ([upstream implementation](https://github.com/proxmox/pve-guest-common/blob/master/src/PVE/GuestHelpers.pm)).
A full interactive qmlint run offers to enable that setting (and remember
`sorting = on`) or disable sorting checks (`sorting = off`). Until ordering
is configuration-based, and whenever sorting is off, qmlint preserves
retained tag order and fixes missing or stale tags without proposing
order-only updates. `sorting = prompt` is the default.

`sorting = auto` works like `mode = auto` for colors: at the end of every full run (no guest
filter, also without a terminal) qmlint enables configuration ordering if needed and puts the
tags guests already have into the category order, without asking. It changes the order only -
adding, renaming and removing tags stays with `--fix`. Locked and offline guests and guests with
an accepted tag finding are left alone. The changes are in `qmlint log` (kind `sort`); `undo
last` skips them, because the next run would sort again.

Color policy defaults to a first-run prompt on full interactive scans;
implicit noninteractive runs are off. Set `mode = prompt` to always report
mismatches and ask before writes on interactive runs, `mode = auto` to
explicitly authorize safe cluster-wide color synchronization without
prompts, or `mode = off` (alias `never`) to disable color checks and writes.
Legacy `enabled = yes/no` maps to prompt/off unless mode is specified.
The interactive color prompt appears after the guest table and offers
`y` apply once, `a` apply and remember auto, `o` disable, or Enter/
`n` skip. Only explicit permanent choices update qmlint.conf; auto is
saved after the first successful application. Policy writes use a private,
guarded same-directory temporary file, preserve existing ownership and
permissions, and refuse symlinks or detected concurrent edits. Auto color
sync never alters Datacenter ordering. Automatic color mode stays silent
when already synchronized; actual changes show a terminal spinner and a
short verified added/recolored/removed summary (no animation in pipes).
Use `-v` for per-tag details and recovery information; failures remain visible.
The built-in palette covers the common environment
names, Ubuntu, Debian, Red Hat, Windows, Docker, Podman and VLANs. Rules use
case-insensitive shell-style `*` and `?`; exact names win, then the
longest literal prefix, then lexical order. RGB pairs contain no leading
hash. Invalid color rules disable synchronization instead of partially
applying it. VLANs share a light-gray default; numeric ordering is unchanged.

A complete, unfiltered qmlint run reads the local pmxcfs Datacenter
configuration and membership/guest inventory without starting pvesh, and reports
additions and recolors for used managed tags, and removals of unused
managed color overrides (disable removals with `prune_unused = no`).
It reads every guest config, including stopped guests, templates and pending
tag changes, and checks pmxcfs membership and inventory consistency. Only
after an actual write has been authorized does it cross-check API node/guest
inventory and the API tag-style against fresh pmxcfs snapshots. One combined
cluster-resource GET is used for node and guest validation (with a separate
node lookup only when the resource response omits nodes). PVE's parsed
GET object and property-string PUT representation are both supported.
It skips reconciliation on incomplete, offline or ambiguous inventory.
No guest tags or registered tag definitions are removed, and unmatched
custom color entries remain untouched. Prompt mode asks separately before
changing the cluster-wide tag-style, even on a normal interactive run. It preserves
unmanaged entries and other tag-style properties. It reads options again
after confirmation (independent read-only API requests run concurrently),
re-reads local guest inventory and options, aborts on detected concurrent
edits, and verifies the result in both the API and pmxcfs. Proxmox versions lacking a digest do not offer compare-and-swap;
do not run this while another administrator edits Datacenter options.
Normal output shows only the changed ordering or colors. Use `qmlint -v`
before applying changes to capture the previous full tag-style for
recovery; cluster tag-style changes are not in the guest config undo log. Restore manually via Datacenter
Options if needed, after checking for concurrent changes. Unknown formats
are read-only and skipped. For `--fix` runs, color reconciliation happens
once, after the guest fixes, so the final inventory includes newly added
tags and no duplicate prompt is needed. The guest table is rendered and
flushed before cluster optimization prompts; authorized mutations still
wait for verification before exiting.

CT runtime inspection recognizes Podman from its standard binary locations
without executing it, starting a daemon, or querying only root's workloads.
The runtime display indicates installed engines, not active workloads.
Docker's keyctl rule is unchanged; Podman installation without nesting
produces only an advisory to review actual nesting needs.
**Docker/Podman in VMs.** `[collect] vm_runtime` says how qmlint looks for them in running Linux
VMs (containers are always checked):

| Value | How | Limits |
|---|---|---|
| `interface` (default) | `docker0`, `podman0` or `cni-podman0` in the guest agent's list of network interfaces; runs nothing in the VM | proves presence only: rootless Podman, Podman without running containers and Docker without its default bridge stay "not known" |
| `agent` | a fixed, read-only shell command through the agent (`guest-exec`, 0.8 s budget) that looks for the binaries; sure either way | RHEL and its clones block `guest-exec` by default |
| `both` | `agent`, and `interface` where that gives no result | |
| `no` | does not look | |

`yes` from 1.16 means `both`. `qmlint show <vm>` says how a runtime was found or why it is not known.
Runtime tags you set yourself are always kept - the way to go for rootless Podman on RHEL.
`--no-agent` skips the check.

### Auto-tagging in the background

`qmlint autotag enable` installs `qmlint-autotag.timer` on all nodes. Every 30 minutes it gives
all guests, also new ones, the OS, network and Docker/Podman tags `qmlint --fix --only tag`
would set, in the right order and with their colors. It is off by default and changes nothing
else: environment tags (`prod`, `test`) and your own tags stay as they are, and locked guests,
guests on offline nodes and guests with an accepted `tag` finding are left alone.

```bash
qmlint autotag                  # status: last run, last changes, new guests without prod/test
qmlint autotag enable           # shows what would change and asks (--yes: without asking)
qmlint autotag run              # one run now
qmlint autotag disable          # removes the timers, tags stay
```

One online node does the work for the cluster, another one takes over if it stops. One node with qmlint is enough; if
others have none or an older version, `enable` offers to copy its own there, so that they can take over. **Safety limit:** if one
run would change more than 10 guests *and* more than 25 % of all guests, it changes nothing. The
A changed [node or snapshot tag](#guest-tag-normalization) alone does not count: all guests of a node move when it goes down. The
next `qmlint` run tells you, and after `qmlint --fix --only tag` auto-tagging continues by itself.

```ini
[tags]
autotag_interval = 30       # minutes
autotag_max_guests = 10     # 0 = ignore this value, only the other one counts
autotag_max_percent = 25
```

Changes are in `qmlint log` (kind `autotag`) and `qmlint undo <run>` reverts them; `undo last`
skips them. The timer runs as root, because `pvesh` and SSH to the other nodes need it, but with
`/usr`, `/boot` and `/etc` (except `/etc/pve`) read-only, and it never installs updates. The OS
comes from the guest agent, so a guest can at worst give itself a wrong OS tag.
After changing the interval run `qmlint autotag enable` again: it updates the timers on all nodes.

## Updates

Every run starts the update check and the data collection at the same time. The check reads
one small `VERSION` file (about 0.1-0.3 s). If a newer release exists, qmlint asks right away
- before printing anything - `qmlint 1.2.0 → 1.3.0 available. Update now (restarts qmlint)? [y/N]`:

- `y`: the collected data is discarded, the update is verified and installed, and qmlint
  restarts itself with the same arguments on the new version.
- `n` / Enter: the run continues as usual.

The check never delays a run: if it has not answered by the time the data is collected
(offline, firewall), qmlint just carries on. Without a terminal (cron, pipes) it only prints
a notice. `qmlint --update` checks right away; `qmlint --update --yes` installs without
asking (scripted rollouts). Turn the check off with `enabled = no` in `[update]` or
`--no-update-check`.

An update is only installed if

- its SSH signature is valid for the release key built into qmlint (`ssh-keygen -Y verify`,
  namespace `qmlint`),
- its version is higher than the installed one (no downgrades),
- it is valid Python.

The executable is replaced atomically. The new version then looks at the config, see below.

### Config after an update

`qmlint config show` lists your settings, options this version adds (with their explanation),
explanations that changed, and options qmlint does not know (typos). It changes nothing.

`qmlint config migrate` writes `qmlint.conf` anew: the template of the installed version with
your settings filled in. After an update qmlint offers the same (`y` yes, `d` show the
differences, Enter = not now).

- Settings never change: if a single one would differ, nothing is written.
- **Comments you wrote yourself may be removed.** The old file is kept as `qmlint.conf.old`
  (the one before the last migration).
- Without a terminal nothing is rebuilt; an update then only adds missing options as comments.
  `qmlint config migrate --yes` migrates without asking.
- The file notes the version of its explanations. A node with an older qmlint leaves a newer
  file alone.
- The file is replaced atomically with the same owner and mode. Symlinks, invalid files, files
  with `[DEFAULT]` settings and files edited at the same moment are refused.

## End-of-life dates

qmlint compares the version the guest reports (guest agent, `/etc/os-release` for containers)
with dates built into the script. For systems without a known date `qmlint show` says so.

**Whole versions (check `eol`):** `✗` when security updates have ended, `~` from 180 days before.

- Debian, Ubuntu, RHEL, Rocky, Alma, Oracle, CentOS (Stream), Fedora, SLES, openSUSE Leap, Alpine,
  Amazon Linux, Linux Mint, Devuan, NixOS, FreeBSD, OpenBSD, NetBSD, Windows 7 to 10, Windows
  Server 2008 to 2025.
- What counts is the end of the free or standard updates: Debian LTS, Ubuntu standard support,
  RHEL maintenance support, SLES general support of the service pack, Windows Server extended
  support.
- Not covered: Windows 11 (depends on version and edition) and Windows 10 LTSC. FreeBSD only by
  major version, because OPNsense and pfSense report the FreeBSD they are built on.

**Minor releases (check `minor`):** RHEL, Rocky, Alma and Oracle Linux only make updates for the
current minor release. `~` for 60 days after a new one, then `✗`. Versions 8 and newer.

**Paid support or other dates:** in `[eol]` of the config.

```ini
[eol]
rhel = eus                  # eus, enhanced-eus, e4s, els; several: rhel = eus, els
ubuntu = pro                # also: sles = ltss, windows = esu, debian = elts, ol = extended
windows:Server 2016 = 2030-01-08      # any date, overwrites the built-in one
```

This applies to all guests; use `qmlint accept <guest> eol` (or `minor`) for a single one. Red
Hat's new Extended Life Cycle (ELC) has no published dates per release yet: use `rhel:9.6 = date`.

**Source:** [endoflife.date](https://endoflife.date) (MIT licence), for RHEL minor releases Red
Hat's [release dates](https://access.redhat.com/articles/3078) and
[extended support](https://access.redhat.com/support/policy/updates/errata_legacy). The dates are
part of the signed release, hosts never download them. `qmlint explain eol` and `[eol]` in the
config show when they were last updated.

## Releasing (maintainer)

On the Mac, with SSH commit signing configured (e.g. 1Password) and the GitHub CLI
(`brew install gh && gh auth login`):

```bash
./release.sh patch            # 1.4.2 -> 1.4.3
./release.sh minor            # 1.4.2 -> 1.5.0
./release.sh 1.0.0            # explicit version, e.g. the first release
```

The script bumps `__version__` and `VERSION`, signs `qmlint` with the git signing key,
verifies the signature, commits and tags, publishes a GitHub release with `qmlint`,
`qmlint.sig`, `VERSION` and `setup.sh`, and pushes `main` last - hosts read `VERSION` from
`main`, so they only see a new version once its signed files can be downloaded. If anything
fails before the commit, the version bump is reverted.

Before that it compares the built-in end-of-life dates with endoflife.date and lists changes.
To include them, answer `N` and run `python3 tools/update-eol.py`, then test, commit, release.
New RHEL minor releases are found by themselves; their EUS dates have to be added by hand in that
script, it says so when one is missing.

If the signing key ever changes, add the new public key to `RELEASE_KEYS` in `qmlint` and
`setup.sh` and release once while the old key is still trusted.

## Development

```bash
python3 tests/run.py            # all tests, in parallel on all CPU cores
python3 tests/run.py -v fix     # only tests/test_fix*.py, with the time of every test
python3 tests/run.py -j 1       # one after another
```

The tests run qmlint against a simulated two-node cluster (`tests/fixture.py`): a fake
`pvesh` that applies config changes like a real host, fake guest agent and QMP sockets, fake
`zpool`/`pvs`/`lsblk`, plus end-to-end tests for the signed update, `setup.sh` and
`release.sh` with a throwaway key. No dependencies besides Python 3.9+, bash, git, curl and
OpenSSH. GitHub Actions runs them on every push (Python 3.9 / 3.11 / 3.13 = Proxmox VE 7 / 8 /
9) together with `shellcheck`, and `release.sh` refuses to release when they fail.

## License

MIT - see [LICENSE](LICENSE).
