"""Configurable tag ordering and cluster color reconciliation."""
import tempfile
import unittest
from unittest.mock import patch
from helpers import load_qmlint

Q = load_qmlint()


class TestTagColors(unittest.TestCase):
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
            self.assertIn("ubuntu30:E95420:111827", style)
            self.assertIn("vlan2:D1D5DB:1F2937", style)
            self.assertIn("vlan10:D1D5DB:1F2937", style)
            self.assertEqual(len(changes), 4)
            self.assertEqual(Q.color_plan({"tag-style": style}, ["ubuntu24", "ubuntu30", "vlan2", "vlan10", "manual"])[1], [])

    def test_builtin_palette(self):
        for tag, color in {"prod": "1E3A8A:FFFFFF", "test": "FACC15:111827",
                           "dev": "64748B:FFFFFF", "stage": "64748B:FFFFFF",
                           "vlan42": "D1D5DB:1F2937", "alma10": "0069DA:FFFFFF",
                           "docker": "2496ED:111827", "podman": "892CA0:FFFFFF"}.items():
            self.assertEqual(Q.color_rule(tag), color)

    def test_invalid_remote_format(self):
        for style in ("unexpected", "color-map=bad", "color-map=tag:000000:FFFFFF;tag:000000:FFFFFF"):
            with self.assertRaises(ValueError):
                Q.color_plan({"tag-style": style}, ["prod"])

    def test_read_only_decline_incomplete_and_race(self):
        g = self.guest("prod")
        before = {"tag-style": "shape=circle"}
        with patch.object(Q, "pvesh", return_value=before) as api:
            Q.check_cluster_colors([g], fix=False)
            api.assert_called_once_with("get", "/cluster/options")
        with patch.object(Q, "pvesh", return_value=before) as api:
            Q.check_cluster_colors([g], fix=True, confirm=lambda _: "n")
            api.assert_called_once_with("get", "/cluster/options")
        with patch.object(Q, "pvesh", side_effect=[before, {"tag-style": "shape=square"}]) as api:
            Q.check_cluster_colors([g], fix=True, confirm=lambda _: "y")
            self.assertEqual(api.call_count, 2)
        g.error = "unreadable"
        with patch.object(Q, "pvesh") as api:
            Q.check_cluster_colors([g], fix=True)
            api.assert_not_called()

    def test_confirm_set_only_tag_style_with_digest(self):
        g = self.guest("prod")
        before = {"tag-style": "shape=circle", "digest": "abc"}
        new = "shape=circle,color-map=prod:1E3A8A:FFFFFF"
        after = {"tag-style": new, "digest": "new"}
        with patch.object(Q, "pvesh", side_effect=[before, before, None, after]) as api:
            self.assertTrue(Q.check_cluster_colors([g], fix=True, confirm=lambda _: "y"))
            api.assert_any_call("set", "/cluster/options", {"tag-style": new, "digest": "abc"})

    def test_no_digest_and_error(self):
        g = self.guest("prod")
        before = {"tag-style": "shape=circle"}
        with patch.object(Q, "pvesh", side_effect=[before, before, Q.PveshError("denied")]) as api:
            self.assertFalse(Q.check_cluster_colors([g], fix=True, confirm=lambda _: "y"))
            api.assert_any_call("set", "/cluster/options", {"tag-style": "shape=circle,color-map=prod:1E3A8A:FFFFFF"})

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
        enabled, order = Q.TAG_COLORS_ENABLED, list(Q.TAG_ORDER)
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
            Q.TAG_ORDER[:] = order
