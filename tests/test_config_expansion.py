"""Additive configuration expansion from a verified qmlint release."""
import configparser
import io
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from helpers import load_qmlint, have, keypair, sign

Q = load_qmlint()


class TestConfigExpansion(unittest.TestCase):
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
            self.assertEqual(path.read_text(), Q.CONFIG_TEMPLATE)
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

    def test_literal_only_extraction(self):
        data = b'CONFIG_TEMPLATE = "[test]\\n#key=1\\n"\nraise Exception("do not execute")\n'
        self.assertEqual(Q.signed_config_template(data), "[test]\n#key=1\n")
        with self.assertRaises(ValueError):
            Q.signed_config_template(b'CONFIG_TEMPLATE = build_template()')
        with self.assertRaises(ValueError):
            Q.signed_config_template(b'CONFIG_TEMPLATE = "x"\nCONFIG_TEMPLATE = "y"')

    @unittest.skipUnless(have("ssh-keygen"), "needs ssh-keygen")
    def test_verified_install_and_failed_signature(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "installed"
            target.write_bytes(b"old executable")
            conf = Path(d) / "custom.conf"
            before = b"[tags]\nsorting=off\n"
            conf.write_bytes(before)
            release = Path(d) / "qmlint"
            release.write_bytes(b'__version__ = "99.0.0"\nCONFIG_TEMPLATE = "[tags]\\n#sorting=prompt\\n[tag_colors]\\n#mode=prompt\\n"\n')
            key, pub = keypair(d)
            sign(key, str(release))
            sig = Path(str(release) + ".sig").read_bytes()
            updater = Q.Updater()
            data = release.read_bytes()
            with patch.object(Q, "RELEASE_KEYS", [pub]), patch.object(updater, "_fetch", side_effect=[data + b"# tampered", sig]):
                with self.assertRaises(Q.UpdateError):
                    updater.install(str(target), str(conf))
            self.assertEqual(target.read_bytes(), b"old executable")
            self.assertEqual(conf.read_bytes(), before)
            with patch.object(Q, "RELEASE_KEYS", [pub]), patch.object(updater, "_fetch", side_effect=[data, sig]), redirect_stdout(io.StringIO()):
                self.assertEqual(updater.install(str(target), str(conf)), "99.0.0")
            self.assertEqual(target.read_bytes(), data)
            self.assertIn(b"[tag_colors]\n#mode=prompt", conf.read_bytes())
            self.assertTrue(conf.read_bytes().startswith(before))
            self.assertFalse(Q.expand_config_file(str(conf), Q.signed_config_template(data)))

    def test_restart_expands_only_once_and_only_matching_version(self):
        with patch.dict(os.environ, {"QMLINT_JUST_UPDATED": Q.__version__}, clear=True),              patch.object(Q, "expand_config_after_update") as expand:
            self.assertEqual(Q.update_restart_config("/config"), Q.__version__)
            self.assertIsNone(Q.update_restart_config("/config"))
            expand.assert_called_once_with("/config", Q.CONFIG_TEMPLATE)
        with patch.dict(os.environ, {"QMLINT_JUST_UPDATED": Q.__version__,
                                    "QMLINT_CONFIG_EXPANDED": Q.__version__}, clear=True),              patch.object(Q, "expand_config_after_update") as expand:
            self.assertEqual(Q.update_restart_config("/config"), Q.__version__)
            expand.assert_not_called()
        with patch.dict(os.environ, {"QMLINT_JUST_UPDATED": "0.0.0"}, clear=True),              patch.object(Q, "expand_config_after_update") as expand:
            Q.update_restart_config("/config")
            expand.assert_not_called()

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
