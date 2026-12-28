"""Configurable tag ordering and cluster color reconciliation."""
import tempfile
import io
from contextlib import redirect_stdout
import json
import re
import sys
import unittest
from unittest.mock import patch
from helpers import load_qmlint, run, run_pty, LAUNCH, QMLINT
from fixture import Cluster

Q = load_qmlint()


class TestTagColors(unittest.TestCase):
    def setUp(self):
        # Isolate reconciliation from synthetic local and API inventories.
        self.inventory = patch.object(Q, "local_color_inventory",
                                      return_value=(frozenset({("pve1", "lxc", 100)}), frozenset({"prod"})))
        self.inventory_mock = self.inventory.start()
        self.addCleanup(self.inventory.stop)
        self.live = patch.object(Q, "live_color_inventory", side_effect=lambda: self.inventory_mock.return_value)
        self.live_mock = self.live.start()
        self.addCleanup(self.live.stop)
        self.style = patch.object(Q, "local_tag_style", return_value=("tag-style: shape=circle", "shape=circle"))
        self.style_mock = self.style.start()
        self.addCleanup(self.style.stop)

    def test_template_lists_every_builtin_rule(self):
        for tag, color in Q.TAG_COLOR_RULES.items():
            self.assertIn("\n#%s = %s\n" % (tag, color), Q.CONFIG_TEMPLATE)

    def test_patterns_do_not_catch_other_words(self):
        for tag in ("debug", "wine", "window", "ol9", "ollama", "archive", "nested",
                    "noagent"):
            self.assertIsNone(Q.color_rule(tag), tag)
        for tag in ("deb12", "win11", "win2k22", "windows10", "rhel9.4", "oracle9.6", "proxmox", "arch",
                    "openbsd7.8"):
            self.assertIsNotNone(Q.color_rule(tag), tag)

    def guest(self, tags):
        g = Q.CT({"vmid": 100, "name": "guest"})
        g.cur = {"tags": tags}
        return g

    def test_exact_wildcard_future_version_preserve(self):
        opts = {"tag-style": "shape=circle,color-map=manual:010203:FFFFFF;ubuntu24:000000:FFFFFF",
                "console": "html5"}
        with patch.dict(Q.TAG_COLOR_RULES, {"ubuntu24": "123456:FFFFFF"}):
            style, changes = Q.color_plan(opts, ["ubuntu24", "ubuntu30", "vlan2", "vlan10", "manual"])
            self.assertIn("shape=circle", style)
            self.assertIn("manual:010203:FFFFFF", style)
            self.assertIn("ubuntu24:123456:FFFFFF", style)
            self.assertIn("ubuntu30:DD4814:FFFFFF", style)
            self.assertIn("vlan2:D1D5DB:1F2937", style)
            self.assertIn("vlan10:D1D5DB:1F2937", style)
            self.assertEqual(len(changes), 4)
            self.assertEqual(Q.color_plan({"tag-style": style}, ["ubuntu24", "ubuntu30", "vlan2", "vlan10", "manual"])[1], [])

    def test_builtin_palette(self):
        for tag, color in {"prod": "003366:FFFFFF", "test": "FACC15:111827",
                           "dev": "64748B:FFFFFF", "stage": "7C3AED:FFFFFF",
                           "proxmox": "E57000:FFFFFF", "ansible": "FF5851:FFFFFF",
                           "pfsense": "1C1475:FFFFFF", "oracle9.6": "C74634:FFFFFF",
                           "vlan42": "D1D5DB:1F2937", "alma10": "0069DA:FFFFFF",
                           "docker": "2496ED:111827", "podman": "892CA0:FFFFFF"}.items():
            self.assertEqual(Q.color_rule(tag), color)

    def test_invalid_remote_format(self):
        for style in ("unexpected", "color-map=bad", "color-map=tag:000000:FFFFFF;tag:000000:FFFFFF"):
            with self.assertRaises(ValueError):
                Q.color_plan({"tag-style": style}, ["prod"])

    def test_message_names_the_wrong_entry(self):
        for colors, text in (("a:000000;web:12345", "entry 'web:12345' is not <tag>:<RRGGBB>"),
                             ("a:000000;", "entry '' is not"),
                             ("web:000000;a:111111;web:222222", "tag 'web' has two colors")):
            with self.assertRaisesRegex(ValueError, re.escape(text)) as e:
                Q.color_plan({"tag-style": "color-map=" + colors}, ["prod"])
            self.assertIn("Tag Style Override", str(e.exception))

    def test_read_only_decline_incomplete_and_race(self):
        g = self.guest("prod")
        before = {"tag-style": {"shape": "circle"}}
        with patch.object(Q, "pvesh", return_value=before) as api:
            Q.check_cluster_colors([g], fix=False)
            api.assert_not_called()
        with patch.object(Q, "pvesh", return_value=before) as api:
            Q.check_cluster_colors([g], fix=True, confirm=lambda _: "n")
            api.assert_not_called()
        with patch.object(Q, "pvesh", return_value={"tag-style": {"shape": "dense"}}) as api:
            self.assertFalse(Q.check_cluster_colors([g], fix=True, confirm=lambda _: "y"))
            api.assert_called_once_with("get", "/cluster/options", timeout=15)
        g.error = "unreadable"
        with patch.object(Q, "pvesh") as api:
            Q.check_cluster_colors([g], fix=True)
            api.assert_not_called()

    def test_confirm_set_only_tag_style_with_digest(self):
        g = self.guest("prod")
        before = {"tag-style": {"shape": "circle"}, "digest": "abc"}
        new = "shape=circle,color-map=prod:003366:FFFFFF"
        after = {"tag-style": {"color-map": "prod:003366:FFFFFF", "shape": "circle"}, "digest": "new"}
        snapshot = self.style_mock.return_value
        self.style_mock.side_effect = [snapshot, snapshot, ("tag-style: " + new, new)]
        with patch.object(Q, "pvesh", side_effect=[before, None, after]) as api:
            self.assertTrue(Q.check_cluster_colors([g], fix=True, confirm=lambda _: "y"))
            api.assert_any_call("set", "/cluster/options", {"tag-style": new, "digest": "abc"})

    def test_no_digest_and_error(self):
        g = self.guest("prod")
        before = {"tag-style": {"shape": "circle"}}
        with patch.object(Q, "pvesh", side_effect=[before, Q.PveshError("denied")]) as api:
            self.assertFalse(Q.check_cluster_colors([g], fix=True, confirm=lambda _: "y"))
            api.assert_any_call("set", "/cluster/options", {"tag-style": "shape=circle,color-map=prod:003366:FFFFFF"})

    def test_order_and_podman(self):
        g = self.guest("")
        g.detected = {"id": "debian", "tag": "debian13", "label": "Debian 13"}
        g.docker = True
        g.podman = True
        conf = {"tags": "prod;manual;vlan20", "net0": "name=eth0,bridge=vmbr0,tag=20"}
        with patch.object(Q, "TAG_ORDER", ["vlan", "manual", "environment", "os", "runtime"]):
            self.assertEqual(Q.normalized_tags(g, conf)[0],
                             ["vlan20", "manual", "prod", "debian13", "docker", "podman"])
        g.podman = None
        self.assertIn("podman", Q.normalized_tags(g, {"tags": "debian13;podman"})[0])

    def test_invalid_config_disables_colors(self):
        original = dict(Q.TAG_COLOR_RULES)
        enabled, order, mode = Q.TAG_COLORS_ENABLED, list(Q.TAG_ORDER), Q.TAG_COLOR_MODE
        try:
            with tempfile.NamedTemporaryFile(mode="w") as f:
                f.write("[tags]\norder=manual,os,environment,runtime,vlan\n[tag_colors]\nenabled=yes\ninvalid*=oops\n")
                f.flush()
                Q.load_config(f.name)
                self.assertEqual(Q.TAG_ORDER[0], "manual")
                self.assertFalse(Q.TAG_COLORS_ENABLED)
        finally:
            Q.TAG_COLOR_RULES.clear()
            Q.TAG_COLOR_RULES.update(original)
            Q.TAG_COLORS_ENABLED = enabled
            Q.TAG_COLOR_MODE = mode
            Q.TAG_ORDER[:] = order

    def test_prune_managed_only_and_idempotent(self):
        style = "shape=circle,color-map=ubuntu22:000000:FFFFFF;ubuntu24:000000:FFFFFF;manual:ABCDEF:123456;vlan20:D1D5DB:1F2937"
        result, changes = Q.color_plan({"tag-style": style}, ["ubuntu24", "vlan20"], prune=True)
        self.assertIn("ubuntu24:DD4814:FFFFFF", result)
        self.assertIn("manual:ABCDEF:123456", result)
        self.assertIn("vlan20:D1D5DB:1F2937", result)
        self.assertNotIn("ubuntu22:", result)
        self.assertIn(("ubuntu22", "000000:FFFFFF", None), changes)
        self.assertEqual(Q.color_plan({"tag-style": result}, ["ubuntu24", "vlan20"], prune=True)[1], [])
        self.assertIn("ubuntu22:", Q.color_plan({"tag-style": style}, ["ubuntu24"], prune=False)[0])

    def test_last_override_removed_and_registered_preserved(self):
        opts = {"tag-style": {"color-map": "prod:000000:FFFFFF"}, "registered-tags": "prod"}
        self.assertEqual(Q.color_plan(opts, [], prune=True)[0], "")
        self.style_mock.return_value = ("tag-style: color-map=prod:000000:FFFFFF", "color-map=prod:000000:FFFFFF")
        self.inventory_mock.return_value = (frozenset(), frozenset())
        snapshot = self.style_mock.return_value
        self.style_mock.side_effect = [snapshot, snapshot, ("", "")]
        with patch.object(Q, "pvesh", side_effect=[opts, None, {"registered-tags": "prod"}]) as api:
            self.assertTrue(Q.check_cluster_colors([], fix=True, confirm=lambda _: "y"))
            api.assert_any_call("set", "/cluster/options", {"delete": "tag-style"})

    def test_inventory_race_and_failure(self):
        g = self.guest("prod")
        self.style_mock.return_value = ("tag-style: color-map=ubuntu22:000000:FFFFFF", "color-map=ubuntu22:000000:FFFFFF")
        current = self.inventory_mock.return_value
        self.live_mock.side_effect = None
        self.live_mock.return_value = (current[0], current[1] | {"ubuntu22"})
        with patch.object(Q, "pvesh") as api:
            self.assertFalse(Q.check_cluster_colors([g], fix=True, confirm=lambda _: "y"))
            api.assert_called_once_with("get", "/cluster/options", timeout=15)
        self.inventory_mock.side_effect = ValueError("unreachable node")
        with patch.object(Q, "pvesh") as api:
            self.assertFalse(Q.check_cluster_colors([g], fix=True))
            api.assert_not_called()

    def test_full_inventory_templates_stopped_pending_and_offline(self):
        self.inventory.stop()
        self.live.stop()
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, patch.object(Q, "PVE_DIR", d):
            root = Path(d)
            for path, content in (
                ("nodes/pve1/qemu-server/100.conf", "template: 1\ntags: debian12\n[PENDING]\ntags: debian13\n"),
                ("nodes/pve2/lxc/101.conf", "tags: ubuntu22\n"),
            ):
                target = root / path
                target.parent.mkdir(parents=True)
                target.write_text(content)
            resources = [{"node": "pve1", "type": "qemu", "vmid": 100, "template": 1},
                         {"node": "pve2", "type": "lxc", "vmid": 101, "status": "stopped"}]
            nodes = [{"node": n, "status": "online"} for n in ("pve1", "pve2")]
            members = {"nodename": "pve1", "cluster": {"quorate": 1, "nodes": 2},
                       "nodelist": {n: {"online": 1} for n in ("pve1", "pve2")}}
            (root / ".members").write_text(json.dumps(members))
            (root / ".vmlist").write_text(json.dumps({"ids": {str(r["vmid"]): r for r in resources}}))
            with patch.object(Q, "pvesh") as api:
                self.assertEqual(Q.local_color_inventory()[1], {"debian12", "debian13", "ubuntu22"})
                api.assert_not_called()
            combined = [dict(n, type="node") for n in nodes] + resources
            with patch.object(Q, "pvesh", return_value=combined) as api:
                self.assertEqual(Q.live_color_inventory()[1], {"debian12", "debian13", "ubuntu22"})
                api.assert_called_once_with("get", "/cluster/resources", timeout=15)
            with patch.object(Q, "pvesh", return_value=combined[:-1]):
                with self.assertRaises(ValueError):
                    Q.live_color_inventory()
            with patch.object(Q, "pvesh", side_effect=[resources, nodes]) as api:
                self.assertEqual(Q.live_color_inventory()[1], {"debian12", "debian13", "ubuntu22"})
                self.assertEqual(api.call_count, 2)
            offline = [dict(nodes[0], type="node"), dict(nodes[1], type="node", status="offline")] + resources
            with patch.object(Q, "pvesh", return_value=offline) as api:
                with self.assertRaises(ValueError):
                    Q.live_color_inventory()
                api.assert_called_once_with("get", "/cluster/resources", timeout=15)
            members["nodelist"]["pve2"]["online"] = 0
            (root / ".members").write_text(json.dumps(members))
            with self.assertRaises(ValueError):
                Q.local_color_inventory()

    def test_cli_color_prune_and_filter_guard(self):
        # No fake agent/QMP sockets: this test is deliberately config-only.
        with patch.object(Cluster, "_start_fakes"), Cluster(single=True) as c:
            c.write(".members", json.dumps({"nodename": "pve1", "version": 1}))
            c.write("datacenter.cfg", "tag-style: ordering=config,shape=full,color-map=ubuntu99:000000:FFFFFF;custom:000000:FFFFFF\n")
            c.patch_state(lambda state: state["api"].update({
                "/nodes": [{"node": "pve1", "status": "online"}],
                "/cluster/options": {"tag-style": {"ordering": "config", "shape": "full",
                                     "color-map": "ubuntu99:000000:FFFFFF;custom:000000:FFFFFF"},
                                     "registered-tags": "ubuntu99"}
            }))
            c.write("qmlint.conf", "[tag_colors]\nenabled=yes\n")
            args = ["--config", c.pve + "/qmlint.conf"]
            result = run(c, *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Remove unused ubuntu99", result.stdout)
            self.assertLess(result.stdout.index("Containers"), result.stdout.index("Tag colors:"))
            self.assertNotIn("Remove unused custom", result.stdout)
            self.assertNotIn("get /cluster/options", c.api_calls())
            self.assertNotIn("get /nodes", c.api_calls())
            # On systems without /proc/self (e.g. macOS), collection uses
            # API-reported running state and may ping the guest agent. PVE's
            # ping endpoint uses "create" but performs no config mutation.
            def mutations():
                return [call for call in c.calls() if not (
                    call["method"] == "create" and not call["params"] and
                    re.fullmatch(r"/nodes/[^/]+/qemu/[0-9]+/agent/ping", call["path"]))]
            self.assertEqual(mutations(), [])
            result = run(c, *args, "--vm")
            self.assertNotIn("Tag colors:", result.stdout)
            result = run(c, *args, "--fix", "--only", "tag", input="n\nn\n")
            self.assertEqual(mutations(), [])
            # Explicit prompt mode cannot write in a pipe, even if stdin says yes.
            result = run(c, *args, "--fix", "--only", "tag", input="n\n")
            self.assertEqual(mutations(), [])
            c.write("qmlint.conf", "[tag_colors]\nmode=auto\n")
            result = run(c, *args, "--fix", "--only", "tag", input="n\n")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Tag colors synchronized", result.stdout)
            self.assertEqual(result.stdout.count("Tag colors synchronized"), 1)
            self.assertNotIn("optional cluster change(s)", result.stdout)
            self.assertLess(result.stdout.index("Containers"), result.stdout.index("Tag colors synchronized"))
            writes = mutations()
            self.assertEqual(len(writes), 1)
            self.assertEqual((writes[0]["method"], writes[0]["path"]), ("set", "/cluster/options"))
            self.assertNotIn("ubuntu99:", writes[0]["params"]["tag-style"])
            self.assertIn("custom:000000:FFFFFF", writes[0]["params"]["tag-style"])
            self.assertIn("ordering=config", writes[0]["params"]["tag-style"])
            self.assertIn("shape=full", writes[0]["params"]["tag-style"])
            previous_calls = len(c.api_calls())
            result = run(c, *args)
            self.assertNotIn("Tag colors", result.stdout)
            self.assertNotIn("get /cluster/options", c.api_calls()[previous_calls:])
            self.assertNotIn("get /nodes", c.api_calls()[previous_calls:])

    def test_color_does_not_change_ordering_and_unmanaged_background_only(self):
        opts = {"tag-style": "case-sensitive=1,shape=circle,ordering=alphabetical,color-map=manual:123456"}
        style, changes = Q.color_plan(opts, ["prod"], prune=True)
        self.assertIn("ordering=alphabetical", style)
        self.assertIn("manual:123456", style)
        self.assertIn("case-sensitive=1", style)
        self.assertEqual(len(changes), 1)
        self.assertEqual(Q.color_plan({"tag-style": style}, ["prod"], prune=True)[1], [])

    def test_policy_config_and_save_preserves_other_sections(self):
        with tempfile.TemporaryDirectory() as d:
            path = d + "/qmlint.conf"
            with open(path, "w") as f:
                f.write("[collect]\nvm_runtime=no\n[tag_colors]\nenabled=no\nprod=123456:FFFFFF\n")
            with patch.object(Q, "TAG_COLOR_MODE", None), patch.dict(Q.TAG_COLOR_RULES):
                Q.load_config(path)
                self.assertEqual(Q.TAG_COLOR_MODE, "off")
                self.assertTrue(Q.save_color_mode(path, "auto"))
                Q.load_config(path)
                self.assertEqual(Q.TAG_COLOR_MODE, "auto")
            with open(path) as f:
                self.assertIn("vm_runtime=no", f.read())

    def test_sorting_independent_and_confirmed(self):
        before = {"tag-style": {"shape": "circle", "color-map": "manual:123456"}}
        after = {"tag-style": {"shape": "circle", "color-map": "manual:123456", "ordering": "config"}}
        self.style_mock.return_value = ("tag-style: shape=circle,color-map=manual:123456", "shape=circle,color-map=manual:123456")
        snapshot = self.style_mock.return_value
        self.style_mock.side_effect = [snapshot, snapshot, snapshot, ("tag-style: shape=circle,color-map=manual:123456,ordering=config", "shape=circle,color-map=manual:123456,ordering=config")]
        with patch.object(Q, "TAG_ORDER_SUPPORTED", False), patch.object(Q, "TAG_SORT_MODE", None), \
             patch.object(Q, "read_key", return_value="y"), patch.object(Q, "save_tag_policy", return_value=True) as saved, \
             patch.object(Q, "pvesh", side_effect=[before, None, after]) as api:
            Q.check_cluster_sorting([self.guest("prod")], True, "/unused")
            self.assertTrue(Q.TAG_ORDER_SUPPORTED)
            api.assert_any_call("set", "/cluster/options", {"tag-style": "shape=circle,color-map=manual:123456,ordering=config"})
            saved.assert_called_once_with("/unused", "tags", "sorting", "on")
        self.style_mock.side_effect = None
        with patch.object(Q, "TAG_ORDER_SUPPORTED", False), patch.object(Q, "TAG_SORT_MODE", None), \
             patch.object(Q, "read_key", return_value="o"), patch.object(Q, "save_tag_policy", return_value=True), \
             patch.object(Q, "pvesh", return_value=before) as api:
            Q.check_cluster_sorting([self.guest("prod")], True, "/unused")
            self.assertEqual(Q.TAG_SORT_MODE, "off")
            api.assert_not_called()

    def test_real_api_style_object(self):
        style, changes = Q.color_plan({"tag-style": {"ordering": "config", "shape": "full", "case-sensitive": 1}}, ["prod"])
        self.assertIn("ordering=config", style)
        self.assertIn("shape=full", style)
        self.assertIn("case-sensitive=1", style)
        self.assertEqual(len(changes), 1)
        self.assertEqual(Q.tag_style_semantic({"ordering": "config", "shape": "full"}),
                         Q.tag_style_semantic("shape=full,ordering=config"))
        with self.assertRaises(ValueError):
            Q.color_plan({"tag-style": {"color-map": ["invalid"]}}, ["prod"])

    def test_local_datacenter_race_aborts_and_compliant_no_api(self):
        before = {"tag-style": {"ordering": "config", "shape": "full"}}
        snapshot = ("tag-style: shape=full,ordering=config", "shape=full,ordering=config")
        self.style_mock.side_effect = [snapshot, ("tag-style: shape=full,ordering=config\nconsole: html5", snapshot[1])]
        with patch.object(Q, "pvesh", return_value=before) as api:
            self.assertFalse(Q.check_cluster_colors([self.guest("prod")], auto=True))
            api.assert_called_once_with("get", "/cluster/options", timeout=15)
        self.style_mock.side_effect = None
        self.style_mock.return_value = ("tag-style: color-map=prod:003366:FFFFFF", "color-map=prod:003366:FFFFFF")
        with patch.object(Q, "pvesh") as api:
            self.assertTrue(Q.check_cluster_colors([self.guest("prod")], auto=True))
            api.assert_not_called()

    def test_simplified_prompt_choices(self):
        before = {"tag-style": {"ordering": "config", "shape": "full"}}
        after = {"tag-style": {"ordering": "config", "shape": "full", "color-map": "prod:003366:FFFFFF"}}
        original = "ordering=config,shape=full"
        expected = original + ",color-map=prod:003366:FFFFFF"
        snapshot = ("tag-style: " + original, original)
        updated = ("tag-style: " + expected, expected)
        for choice in ("y", "a", "o", "n"):
            with self.subTest(choice=choice), patch.object(Q, "TAG_COLOR_MODE", "prompt"), \
                 patch.object(Q, "read_key", return_value=choice) as ask, \
                 patch.object(Q, "save_color_mode", return_value=True) as saved, \
                 patch.object(Q, "pvesh", side_effect=[before, None, after]) as api:
                self.style_mock.side_effect = [snapshot, snapshot, updated]
                result = Q.check_cluster_colors([self.guest("prod")], fix=True, config_path="/tmp/q", mode="prompt")
                self.assertEqual(ask.call_args[0][1], "yaon")
                self.assertNotIn("p=", ask.call_args[0][0])
                if choice in ("y", "a"):
                    self.assertTrue(result)
                    api.assert_any_call("set", "/cluster/options", {"tag-style": expected})
                    if choice == "a":
                        saved.assert_called_once_with("/tmp/q", "auto")
                        self.assertEqual(Q.TAG_COLOR_MODE, "auto")
                    else:
                        saved.assert_not_called()
                        self.assertEqual(Q.TAG_COLOR_MODE, "prompt")
                else:
                    self.assertFalse(result)
                    api.assert_not_called()
                    if choice == "o":
                        saved.assert_called_once_with("/tmp/q", "off")
                    else:
                        saved.assert_not_called()

    def test_pruning_all_colors_preserves_shape_and_ordering(self):
        style, changes = Q.color_plan({"tag-style": {"ordering": "config", "shape": "full",
                       "case-sensitive": 1, "color-map": "prod:000000:FFFFFF"}}, [], prune=True)
        self.assertEqual(Q.tag_style_semantic(style), {"ordering": "config", "shape": "full", "case-sensitive": "1"})
        self.assertEqual(len(changes), 1)

    def test_post_write_local_divergence_not_verified(self):
        before = {"tag-style": {"shape": "circle"}}
        after = {"tag-style": {"shape": "circle", "color-map": "prod:003366:FFFFFF"}}
        with patch.object(Q, "pvesh", side_effect=[before, None, after]) as api:
            self.assertFalse(Q.check_cluster_colors([self.guest("prod")], auto=True))
            self.assertEqual(sum(call.args[0] == "set" for call in api.call_args_list), 1)

    def test_interactive_default_sort_and_color_prompt_after_table(self):
        with patch.object(Cluster, "_start_fakes"), Cluster(single=True) as c:
            c.write(".members", json.dumps({"nodename": "pve1", "version": 1}))
            c.write("datacenter.cfg", "tag-style: shape=full\n")
            c.write("qmlint.conf", "[tags]\n#sorting = prompt\n[tag_colors]\n#mode = prompt\n")
            config = c.pve + "/qmlint.conf"
            cmd = [sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never", "--config", config]
            text = run_pty(cmd, c.env(), [("Enable sorting?", "n"), ("Apply tag style?", "n")], timeout=15)
            self.assertIn("Enable sorting?", text)
            self.assertIn("Apply tag style?", text)
            self.assertIn("\n\nTag sorting:", text)
            self.assertIn("\n\nTag colors:", text)
            self.assertLess(text.index("Cluster-wide: affects all users and nodes."), text.index("Enable sorting?"))
            self.assertLess(text.index("Containers"), text.index("Enable sorting?"))
            self.assertLess(text.index("Enable sorting?"), text.index("Apply tag style?"))
            self.assertNotIn("get /cluster/options", c.api_calls())
            with open(config) as f:
                self.assertEqual(f.read(), "[tags]\n#sorting = prompt\n[tag_colors]\n#mode = prompt\n")
            c.write("qmlint.conf", "[tags]\nsorting=off\n[tag_colors]\nmode=prompt\n")
            text = run_pty(cmd, c.env(), [("Apply tag style?", "n")], timeout=15)
            self.assertNotIn("Enable sorting?", text)
            self.assertIn("Apply tag style?", text)
            self.assertIn("\n\nTag colors:", text)
            self.assertLess(text.index("Containers"), text.index("Apply tag style?"))
            self.assertNotIn("get /cluster/options", c.api_calls())

    def test_sorting_previous_style_only_changed_property(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                fields = {"shape": "full", "case-sensitive": "1"}
                if explicit:
                    fields["ordering"] = "alphabetical"
                before = Q.tag_style_string(fields)
                after = Q.tag_style_string(dict(fields, ordering="config"))
                snapshot = ("tag-style: " + before, before)
                updated = ("tag-style: " + after, after)
                for verbose in (False, True):
                    with self.subTest(verbose=verbose), patch.object(Q, "TAG_ORDER_SUPPORTED", False), \
                         patch.object(Q, "TAG_SORT_MODE", None), patch.object(Q, "read_key", return_value="y"), \
                         patch.object(Q, "save_tag_policy", return_value=True), \
                         patch.object(Q, "pvesh", side_effect=[{"tag-style": fields}, None, {"tag-style": dict(fields, ordering="config")}]) as api, \
                         redirect_stdout(io.StringIO()) as out:
                        self.style_mock.side_effect = [snapshot, snapshot, snapshot, updated]
                        Q.check_cluster_sorting([self.guest("prod")], True, "/unused", verbose=verbose)
                        label = "alphabetical" if explicit else "(default: alphabetical)"
                        self.assertIn("Previous tag style: ordering=" + label + "\n", out.getvalue())
                        self.assertEqual("shape=full" in out.getvalue(), verbose)
                        api.assert_any_call("set", "/cluster/options", {"tag-style": after})

    def test_color_previous_full_style_only_verbose(self):
        fields = {"shape": "full", "ordering": "config"}
        style = Q.tag_style_string(fields)
        new_style = style + ",color-map=prod:003366:FFFFFF"
        snapshot = ("tag-style: " + style, style)
        updated = ("tag-style: " + new_style, new_style)
        for verbose in (False, True):
            with self.subTest(verbose=verbose), patch.object(Q, "pvesh", side_effect=[
                {"tag-style": fields}, None, {"tag-style": dict(fields, **{"color-map": "prod:003366:FFFFFF"})}
            ]) as api, redirect_stdout(io.StringIO()) as out:
                self.style_mock.side_effect = [snapshot, snapshot, updated]
                self.assertTrue(Q.check_cluster_colors([self.guest("prod")], auto=True, verbose=verbose))
                self.assertEqual("shape=full" in out.getvalue(), verbose)
                self.assertEqual("Add prod: (default)" in out.getvalue(), verbose)
                self.assertIn("Tag colors synchronized (1 added, 0 recolored, 0 removed)", out.getvalue())
                api.assert_any_call("set", "/cluster/options", {"tag-style": new_style})

    def test_auto_counts_noop_and_failure(self):
        before_style = "shape=full,ordering=config,color-map=test:000000:FFFFFF;ubuntu99:000000:FFFFFF"
        after_style = "shape=full,ordering=config,color-map=test:FACC15:111827;prod:003366:FFFFFF"
        snapshot = ("tag-style: " + before_style, before_style)
        updated = ("tag-style: " + after_style, after_style)
        self.inventory_mock.return_value = (self.inventory_mock.return_value[0], frozenset({"prod", "test"}))
        for verbose in (False, True):
            with self.subTest(verbose=verbose), patch.object(Q, "pvesh", side_effect=[
                {"tag-style": before_style}, None, {"tag-style": after_style}
            ]) as api, redirect_stdout(io.StringIO()) as out:
                self.style_mock.side_effect = [snapshot, snapshot, updated]
                self.assertTrue(Q.check_cluster_colors([self.guest("prod;test")], auto=True, verbose=verbose))
                output = out.getvalue()
                self.assertIn("✓ Tag colors synchronized (1 added, 1 recolored, 1 removed)", output)
                self.assertEqual("No API digest" in output, verbose)
                self.assertEqual("Remove unused ubuntu99" in output, verbose)
                self.assertEqual("Previous full tag-style" in output, verbose)
                self.assertNotIn("Applying tag color changes", output)  # non-TTY
                self.assertNotIn("\x1b[2K", output)
                api.assert_any_call("set", "/cluster/options", {"tag-style": after_style})
        self.style_mock.side_effect = None
        self.style_mock.return_value = updated
        with patch.object(Q, "pvesh") as api, redirect_stdout(io.StringIO()) as out:
            self.assertTrue(Q.check_cluster_colors([self.guest("prod;test")], auto=True))
            self.assertEqual(out.getvalue(), "")
            api.assert_not_called()
        self.style_mock.return_value = snapshot
        with patch.object(Q, "pvesh", side_effect=Q.PveshError("permission denied")), redirect_stdout(io.StringIO()) as out:
            self.assertFalse(Q.check_cluster_colors([self.guest("prod;test")], auto=True))
            self.assertIn("permission denied", out.getvalue())
            self.assertNotIn("synchronized", out.getvalue())

    def test_auto_interactive_spinner_only_on_actual_change(self):
        with patch.object(Cluster, "_start_fakes"), Cluster(single=True) as c:
            c.write(".members", json.dumps({"nodename": "pve1", "version": 1}))
            c.write("datacenter.cfg", "tag-style: shape=full,ordering=config\n")
            c.patch_state(lambda state: state["api"].update({
                "/nodes": [{"node": "pve1", "status": "online"}],
                "/cluster/options": {"tag-style": {"shape": "full", "ordering": "config"}}
            }))
            c.write("qmlint.conf", "[tags]\nsorting=off\n[tag_colors]\nmode=auto\n")
            cmd = [sys.executable, LAUNCH, QMLINT, "--no-update-check", "--color", "never", "--config", c.pve + "/qmlint.conf"]
            text = run_pty(cmd, c.env(), [], timeout=15)
            self.assertIn("Applying tag color changes…", text)
            self.assertIn("✓ Tag colors synchronized", text)
            self.assertLess(text.index("Containers"), text.index("Applying tag color changes…"))
            self.assertNotIn("Add prod:", text)
            previous_calls = len(c.api_calls())
            text = run_pty(cmd, c.env(), [], timeout=15)
            self.assertNotIn("Applying tag color changes", text)
            self.assertNotIn("Tag colors", text)
            self.assertNotIn("get /cluster/options", c.api_calls()[previous_calls:])
