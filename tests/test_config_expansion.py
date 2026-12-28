"""Additive configuration expansion from a verified qmlint release."""
import ast
import configparser
import io
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from helpers import QMLINT, load_qmlint

Q = load_qmlint()


class TestConfigExpansion(unittest.TestCase):
    def test_template_is_a_plain_literal(self):
        """Versions up to 1.20 read it from the downloaded file without running it."""
        with open(QMLINT, encoding="utf-8") as f:
            node = next(n for n in ast.parse(f.read()).body if isinstance(n, ast.Assign)
                        and getattr(n.targets[0], "id", "") == "CONFIG_TEMPLATE")
        self.assertEqual(ast.literal_eval(node.value), Q.CONFIG_TEMPLATE)

    def test_exact_insertions_and_idempotence(self):
        old = "# keep header\r\n[collect]\r\nssh = no  # custom\r\n# vm_runtime = no\r\n\r\n[tags]\r\nprod = live\r\nunknown = myvalue\r\n[storage]\r\nspecial = hdd\r\n[node:pve01]\r\ncollect.ssh = yes"
        new = Q.expand_config_text(old, Q.CONFIG_TEMPLATE)
        # Original text is a subsequence of result, including whitespace and CRLF.
        pos = 0
        for line in old.splitlines(keepends=True):
            pos = new.index(line, pos) + len(line)
        self.assertEqual(new.count("vm_runtime ="), 1)
        self.assertIn("[tag_colors]\r\n", new)
        self.assertIn("#mode = prompt", new)
        self.assertIn("#sorting = prompt", new)
        self.assertIn("prod = live", new)
        self.assertIn("unknown = myvalue", new)
        self.assertNotIn("#local-zfs = ssd", new)
        self.assertEqual(Q.expand_config_text(new, Q.CONFIG_TEMPLATE), new)

    def test_legacy_and_active_values_preserved(self):
        old = "[tag_colors]\nenabled = no\nprod = AAAAAA:FFFFFF\n[tags]\nsorting = off\n"
        new = Q.expand_config_text(old, Q.CONFIG_TEMPLATE)
        cp = Q._cfgparser()
        cp.read_string(new)
        self.assertEqual(dict(cp["tag_colors"]), {"enabled": "no", "prod": "AAAAAA:FFFFFF"})
        self.assertEqual(dict(cp["tags"]), {"sorting": "off"})
        self.assertEqual(new.count("prod = AAAAAA:FFFFFF"), 1)
        self.assertNotIn("#prod = 1E3A8A", new)

    def test_template_active_keys_become_comments(self):
        old = "[legacy]\nkey = value\n"
        template = "[legacy]\n# guidance\n#old = x\nnew = enabled\n[fresh]\nmode = auto\n"
        new = Q.expand_config_text(old, template)
        self.assertIn("#new = enabled", new)
        self.assertIn("#mode = auto", new)
        self.assertEqual(Q.expand_config_text(new, template), new)

    def test_invalid_config_and_template(self):
        for old in ("not ini", "[tags]\nprod=yes\nprod=no\n", "[tags]\nmissing separator\n"):
            with self.assertRaises(configparser.Error):
                Q.expand_config_text(old, Q.CONFIG_TEMPLATE)
        with self.assertRaises(ValueError):
            Q.expand_config_text("[tags]\n", "# empty")
        with self.assertRaises(ValueError):
            Q.expand_config_text("[DEFAULT]\nmode=auto\n[tags]\n", Q.CONFIG_TEMPLATE)

    def test_fresh_file_and_existing_mode(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "nested" / "qmlint.conf"
            self.assertTrue(Q.expand_config_file(str(path), Q.CONFIG_TEMPLATE))
            self.assertEqual(path.read_text(), Q.stamp_config(Q.CONFIG_TEMPLATE))
            self.assertFalse(Q.expand_config_file(str(path), Q.CONFIG_TEMPLATE))
            path.write_bytes(b"[collect]\nssh = no\n")
            path.chmod(0o640)
            self.assertTrue(Q.expand_config_file(str(path), Q.CONFIG_TEMPLATE))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
            self.assertTrue(path.read_bytes().startswith(b"[collect]\nssh = no\n"))

    def test_no_write_when_malformed_or_readonly(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "qmlint.conf"
            path.write_text("invalid ini")
            output = io.StringIO()
            with redirect_stderr(output):
                Q.expand_config_after_update(str(path), Q.CONFIG_TEMPLATE)
            self.assertIn("Config expansion skipped", output.getvalue())
            self.assertEqual(path.read_text(), "invalid ini")
            path.write_text("[tags]\n")
            with patch.object(Q.os, "replace", side_effect=PermissionError("read only")), redirect_stderr(output):
                Q.expand_config_after_update(str(path), Q.CONFIG_TEMPLATE)
            self.assertEqual(path.read_text(), "[tags]\n")
            self.assertEqual(os.listdir(d), ["qmlint.conf"])

    def test_race_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "qmlint.conf"
            path.write_text("[tags]\n")
            real = Q.expand_config_text
            def race(old, template):
                result = real(old, template)
                if old:
                    path.write_text("[tags]\nsorting = off\n")
                return result
            with patch.object(Q, "expand_config_text", side_effect=race):
                with self.assertRaises(ValueError):
                    Q.expand_config_file(str(path), Q.CONFIG_TEMPLATE)
            self.assertEqual(path.read_text(), "[tags]\nsorting = off\n")
            alias = Path(d) / "alias"
            alias.symlink_to(path)
            with self.assertRaises(ValueError):
                Q.expand_config_file(str(alias), Q.CONFIG_TEMPLATE)
            self.assertTrue(alias.is_symlink())

    def test_policy_save_preserves_private_permissions_and_rejects_race(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "qmlint.conf"
            path.write_text("[update]\nproxy = secret\n[tag_colors]\nmode = prompt\n")
            path.chmod(0o600)
            before = path.stat()
            self.assertTrue(Q.save_color_mode(str(path), "auto"))
            after = path.stat()
            self.assertEqual(stat.S_IMODE(after.st_mode), 0o600)
            self.assertEqual((after.st_uid, after.st_gid), (before.st_uid, before.st_gid))
            self.assertIn("proxy = secret", path.read_text())
            self.assertIn("mode = auto", path.read_text())
            actual = Q.set_keys
            def race(*args, **kwargs):
                new = actual(*args, **kwargs)
                path.write_text("[tag_colors]\nmode = off\n")
                return new
            with patch.object(Q, "set_keys", side_effect=race):
                self.assertFalse(Q.save_color_mode(str(path), "prompt"))
            self.assertEqual(path.read_text(), "[tag_colors]\nmode = off\n")
            self.assertEqual(os.listdir(d), ["qmlint.conf"])
            alias = Path(d) / "alias"
            alias.symlink_to(path)
            self.assertFalse(Q.save_color_mode(str(alias), "auto"))
            self.assertTrue(alias.is_symlink())
            fresh = Path(d) / "new.conf"
            self.assertTrue(Q.save_color_mode(str(fresh), "auto"))
            self.assertEqual(stat.S_IMODE(fresh.stat().st_mode), 0o600)
