"""Fake pvesh for the qmlint tests.

Reads API answers from $QMLINT_TEST_STATE, VM configs from $QMLINT_PVE_DIR.
Writes (set/create) are logged as JSON lines to $QMLINT_TEST_LOG and applied:
config changes go into the VM config file ([PENDING] for running VMs, except
for options Proxmox applies immediately), status changes into the state file.
"""
import json
import os
import re
import sys

STATE = os.environ["QMLINT_TEST_STATE"]
PVE = os.environ.get("QMLINT_TEST_CONF_DIR") or os.environ["QMLINT_PVE_DIR"]
LOG = os.environ.get("QMLINT_TEST_LOG")
HOTPLUG = {"tags", "onboot", "startup", "description", "name"}


def out(obj):
    print(json.dumps(obj))
    sys.exit(0)


def fail(msg, rc=2):
    sys.stderr.write(msg + "\n")
    sys.exit(rc)


def parse(argv):
    method, path, params, i = argv[1], argv[2], {}, 3
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            val = argv[i + 1] if i + 1 < len(argv) else ""
            params[a[2:]] = val
            i += 2
        else:
            i += 1
    params.pop("output-format", None)
    return method, path, params


def conf_path(node, vmid, kind="qemu"):
    return os.path.join(PVE, "nodes", node, "qemu-server" if kind == "qemu" else "lxc",
                        "%s.conf" % vmid)


def pending_name(kind):
    return "PENDING" if kind == "qemu" else "pve:pending"


def read_conf(path):
    """Sections of a guest config; the pending section is always called 'PENDING' here."""
    sections, order, cur = {None: {}}, [None], None
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            m = re.match(r"^\[(.+)\]\s*$", line)
            if m:
                cur = "PENDING" if m.group(1) == "pve:pending" else m.group(1)
                sections[cur] = {}
                order.append(cur)
                continue
            if not line.strip() or line.startswith("#") or ":" not in line:
                continue
            k, v = line.split(":", 1)
            sections[cur][k.strip()] = v.strip()
    return sections, order


def write_conf(path, sections, order, kind="qemu"):
    parts = []
    for name in order:
        body = sections.get(name) or {}
        if name is not None and not body:
            continue
        head = "" if name is None else "[%s]\n" % (pending_name(kind) if name == "PENDING"
                                                     else name)
        parts.append(head + "".join("%s: %s\n" % kv for kv in sorted(body.items())))
    with open(path, "w") as f:
        f.write("\n".join(parts))


def log(method, path, params):
    if LOG:
        with open(LOG, "a") as f:
            f.write(json.dumps({"method": method, "path": path, "params": params}) + "\n")


def main():
    if os.environ.get("QMLINT_TEST_PVESH_DELAY"):          # simulate perl start-up cost
        import time
        time.sleep(float(os.environ["QMLINT_TEST_PVESH_DELAY"]))
    method, path, params = parse(sys.argv)
    if os.environ.get("QMLINT_TEST_READLOG"):
        with open(os.environ["QMLINT_TEST_READLOG"], "a") as f:
            f.write("%s %s\n" % (method, path))
    with open(STATE) as f:
        state = json.load(f)
    api = state["api"]

    if method == "get":
        if path == "/cluster/tasks" and os.environ.get("QMLINT_TEST_TASKS_LATE"):
            n = os.path.join(os.path.dirname(STATE), "tasks-late")
            if os.path.exists(n):              # second call: a migration started meanwhile
                out([{"upid": "UPID:pve1:9:qmigrate:109", "node": "pve1", "type": "qmigrate",
                      "id": "109"}])
            open(n, "w").close()
            out([])
        if path == "/cluster/resources":
            res = state["resources"]
            if params.get("type") == "vm":
                res = [r for r in res if r["type"] in ("qemu", "lxc")]
            elif not params.get("type"):
                res = res + [dict(n, type="node") for n in api.get("/nodes", [])]
            out(res)
        m = re.match(r"^/nodes/([^/]+)/(qemu|lxc)/(\d+)/pending$", path)
        if m:
            secs, _ = read_conf(conf_path(m.group(1), m.group(3), m.group(2)))
            items = [{"key": k, "value": v} for k, v in secs[None].items()]
            for k, v in (secs.get("PENDING") or {}).items():
                hit = next((i for i in items if i["key"] == k), None)
                if hit is None:
                    hit = {"key": k}
                    items.append(hit)
                hit["pending"] = v
            out(items)
        m = re.match(r"^/nodes/([^/]+)/(qemu|lxc)/(\d+)/status/current$", path)
        if m:
            r = next((r for r in state["resources"] if str(r["vmid"]) == m.group(3)), None)
            res = dict(api.get(path) or {})
            res["status"] = (r or {}).get("status", "stopped")
            out(res)
        if path in api:
            out(api[path])
        m = re.match(r"^/nodes/([^/]+)/storage/([^/]+)/(status|content)(?:/(.+))?$", path)
        if m and path not in api:
            sid, what, volid = m.group(2), m.group(3), m.group(4)
            backups = [b for b in state.get("backups", []) if b["volid"].startswith(sid + ":")]
            if what == "status":
                out({"avail": 500 * 2 ** 30, "total": 1000 * 2 ** 30, "active": 1})
            if volid:
                hit = next((b for b in backups if b["volid"] == volid), None)
                if hit:
                    out(hit)
                fail("volume '%s' does not exist" % volid, 500)
            out([b for b in backups if not params.get("vmid")
                 or str(b["vmid"]) == str(params["vmid"])])
        m = re.match(r"^/nodes/([^/]+)/tasks/([^/]+)/(status|log)$", path)
        if m:
            fails = state.get("task_fail", {})
            upid = m.group(2)
            if m.group(3) == "log":
                out([{"n": i + 1, "t": t} for i, t in enumerate(
                    state.get("task_log", {}).get(upid, ["TASK OK"]))])
            out({"status": "stopped", "exitstatus": fails.get(upid, "OK"), "upid": upid})
        if "/agent/" in path:
            fail("QEMU guest agent is not running", 500)
        fail("no such path: %s" % path, 404)

    log(method, path, params)
    if method == "set" and path == "/cluster/options":
        opts = api[path]
        if params.get("delete") == "tag-style":
            opts.pop("tag-style", None)
        elif "tag-style" in params:
            opts["tag-style"] = dict(item.split("=", 1) for item in params["tag-style"].split(","))
        with open(STATE, "w") as f:
            json.dump(state, f)
        dc = os.path.join(PVE, "datacenter.cfg")
        previous = open(dc).read().splitlines() if os.path.exists(dc) else []
        previous = [line for line in previous if not line.startswith("tag-style:")]
        if "tag-style" in opts:
            previous.append("tag-style: " + params["tag-style"])
        with open(dc, "w") as f:
            f.write("\n".join(previous) + "\n")
        out(None)

    if method == "create" and path.endswith("/agent/ping"):
        osinfo = path.replace("/ping", "/get-osinfo")
        if osinfo in api:
            out({})
        fail("QEMU guest agent is not running", 500)

    m = re.match(r"^/nodes/([^/]+)/storage/([^/]+)/content/(.+)$", path)
    if method == "set" and m:
        left = state.get("protect_fail", 0)
        if left:                       # PBS verification still holds the lock
            state["protect_fail"] = left - 1
            with open(STATE, "w") as f:
                json.dump(state, f)
            fail("400 Bad Request: unable to acquire lock on snapshot directory", 500)
        for b in state.get("backups", []):
            if b["volid"] == m.group(3):
                b.update((k, int(v) if k == "protected" else v) for k, v in params.items())
        with open(STATE, "w") as f:
            json.dump(state, f)
        out(None)

    m = re.match(r"^/nodes/([^/]+)/storage/([^/]+)/content/(.+)$", path)
    if method == "delete" and m:
        hit = next((b for b in state.get("backups", []) if b["volid"] == m.group(3)), None)
        if hit is None:
            fail("volume '%s' does not exist" % m.group(3), 500)
        if hit.get("protected"):
            fail("backup is protected", 500)
        if state.get("delete_fail"):
            fail(state["delete_fail"], 500)
        state["backups"].remove(hit)
        with open(STATE, "w") as f:
            json.dump(state, f)
        out(None)

    m = re.match(r"^/nodes/([^/]+)/vzdump$", path)
    if method == "create" and m:
        import time
        node, vmid = m.group(1), params["vmid"]
        upid = "UPID:%s:fake:vzdump:%s" % (node, vmid)
        if upid not in state.get("task_fail", {}):
            n = len(state.setdefault("backups", []))
            state["backups"].append({
                "volid": "%s:backup/vzdump-lxc-%s-2026_12_21-00_00_%02d.tar.zst" % (
                    params["storage"], vmid, n), "vmid": int(vmid), "ctime": int(time.time()) + n,
                "content": "backup", "protected": int(params.get("protected", 0)),
                "size": 123456789 + n, "notes": params.get("notes-template", "")})
            with open(STATE, "w") as f:
                json.dump(state, f)
        out(upid)

    m = re.match(r"^/nodes/([^/]+)/lxc$", path)
    if method == "create" and m and params.get("restore"):
        node, vmid = m.group(1), params["vmid"]
        unpriv = params.get("unprivileged") == "1"
        upid = "UPID:%s:fake:vzrestore:%s:%s" % (node, vmid, "u" if unpriv else "p")
        if upid in state.get("task_fail", {}):
            out(upid)
        p = conf_path(node, vmid, "lxc")
        secs, order = read_conf(p)
        main = secs[None]
        main.pop("unprivileged", None)
        if unpriv:
            main["unprivileged"] = "1"
        for k in [k for k in main if k == "rootfs" or re.match(r"^mp\d+$", k)]:
            if k in params:
                sid = params[k].split(":")[0]
                rest = params[k].split(",", 1)[1:]
                main[k] = ",".join(["%s:subvol-%s-disk-%s" % (sid, vmid, k)] + rest)
        write_conf(p, {None: main}, [None], "lxc")
        out(upid)

    m = re.match(r"^/nodes/([^/]+)/qemu/(\d+)/migrate$", path)
    if method == "create" and m:
        node, vmid = m.groups()
        target = params["target"]
        src = conf_path(node, vmid)
        dst = conf_path(target, vmid)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(src, dst)
        for r in state["resources"]:
            if str(r["vmid"]) == vmid:
                r["node"] = target
        vl = os.path.join(PVE, ".vmlist")
        if os.path.exists(vl):
            with open(vl) as f:
                data = json.load(f)
            if vmid in data.get("ids", {}):
                data["ids"][vmid]["node"] = target
                with open(vl, "w") as f:
                    json.dump(data, f)
        with open(STATE, "w") as f:
            json.dump(state, f)
        out("UPID:%s:fake:qmigrate:%s" % (node, vmid))

    m = re.match(r"^/nodes/([^/]+)/(qemu|lxc)/(\d+)/status/(shutdown|start|stop|reboot)$", path)
    if method == "create" and m:
        node, kind, vmid, action = m.groups()
        for r in state["resources"]:
            if str(r["vmid"]) == vmid:
                r["status"] = "running" if action in ("start", "reboot") else "stopped"
        if action in ("start", "reboot"):   # pending changes apply on start
            p = conf_path(node, vmid, kind)
            secs, order = read_conf(p)
            secs[None].update(secs.pop("PENDING", {}) or {})
            order = [o for o in order if o != "PENDING"]
            write_conf(p, secs, order, kind)
        with open(STATE, "w") as f:
            json.dump(state, f)
        out("UPID:%s:fake:%s" % (node, action))

    m = re.match(r"^/nodes/([^/]+)/(qemu|lxc)/(\d+)/snapshot/([^/]+)$", path)
    if method == "delete" and m:
        node, kind, vmid, name = m.groups()
        p = conf_path(node, vmid, kind)
        secs, order = read_conf(p)
        if name not in secs:
            fail("snapshot '%s' does not exist" % name, 500)
        secs.pop(name)
        write_conf(p, secs, [o for o in order if o != name], kind)
        out("UPID:%s:fake:delsnapshot:%s" % (node, vmid))

    m = re.match(r"^/nodes/([^/]+)/(qemu|lxc)/(\d+)/config$", path)
    if method == "set" and m:
        node, kind, vmid = m.groups()
        if "tags" in params and str(state.get("fail_tags")) == vmid:
            fail("cannot update tags", 500)
        p = conf_path(node, vmid, kind)
        secs, order = read_conf(p)
        running = any(str(r["vmid"]) == vmid and r["status"] == "running"
                      for r in state["resources"])
        cdrom = lambda k, v: "media=cdrom" in v
        for k in [x for x in params.pop("delete", "").split(",") if x]:
            if running and k not in HOTPLUG and not k.startswith("unused"):
                pend = secs.setdefault("PENDING", {})
                pend["delete"] = ",".join([d for d in pend.get("delete", "").split(",") if d] + [k])
                if "PENDING" not in order:
                    order.insert(1, "PENDING")
            else:
                secs[None].pop(k, None)
                (secs.get("PENDING") or {}).pop(k, None)
        for k, v in list(params.items()):         # 'storage:1,...' allocates a new volume
            a = re.match(r"^([^:,]+):\d+(,.*)?$", v)
            if a and re.match(r"^(efidisk|tpmstate|scsi|sata|ide|virtio|mp)\d+$", k):
                params[k] = "%s:vm-%s-disk-%d%s" % (a.group(1), vmid, 10 + len(k), a.group(2) or "")
        for k, v in params.items():
            if running and k not in HOTPLUG and not cdrom(k, v):
                secs.setdefault("PENDING", {})[k] = v
                if "PENDING" not in order:
                    order.insert(1, "PENDING")
            else:
                secs[None][k] = v
        write_conf(p, secs, order, kind)
        out(None)

    fail("unsupported: %s %s" % (method, path), 400)


if __name__ == "__main__":
    main()
