"""qmlint config (settings screen, get, set) and the setup of qmlint --init."""

import json
import os
import sys
import unittest
from unittest.mock import patch

from fixture import Cluster
from helpers import LAUNCH, QMLINT, load_qmlint, run, run_pty

Q = load_qmlint()
O = Q.OPTS


def settings(text):
    cp = Q._cfgparser()
    cp.read_string(text)
    return dict(((s, k), v) for s in cp.sections() for k, v in cp[s].items())


def text_of(screen, w=100, h=30):
    return "\n".join("".join(t for t, _ in row).rstrip() for row in screen.rows(w, h))


class TestOptions(unittest.TestCase):
    """The option list, the template and load_config must agree."""

    def test_every_option_of_the_template(self):
        free = ("storage", "tag_format", "tag_windows")
        want = [(s, k) for s, k, _, _ in Q.template_options(Q.CONFIG_TEMPLATE)
                if s not in free and ":" not in k and not (
                    s == "tag_colors" and k not in ("mode", "prune_unused"))]
        self.assertEqual([k for k in want if k not in O], [])
        self.assertEqual([k for k in O if k not in want and k[0] != "eol"], [])

    def test_defaults_are_valid(self):
        for o in O.values():
            self.assertIsNone(o.error(Q.default_of(o)), o.name)
        for key, value in Q.AUTOTAG_CFG.items():
            self.assertEqual(Q.default_of(O["tags", "autotag_" + key]), str(value))

    def test_qmlint_accepts_every_choice(self):
        with Cluster(single=True) as c:
            path = os.path.join(c.dir, "x.conf")
            for i in range(max(len(o.choices or []) for o in O.values())):
                text = "".join("[%s]\n" % s + "".join("%s = %s\n" % (
                    o.key, o.choices[min(i, len(o.choices) - 1)][0]) for o in O.values()
                    if o.sec == s and o.choices) for s in dict.fromkeys(k[0] for k in O))
                with open(path, "w") as f:
                    f.write(text)
                p = run(c, "config", "show", "--config", path)
                self.assertEqual((p.returncode, p.stderr), (0, ""), text)

    def test_checks(self):
        for name, bad, good in (("tags.autotag_interval", "4", "5"), ("tags.node", "maybe", "Yes"),
                                ("tags.order", "os, vlan", "vlan, os, runtime, manual, environment"),
                                ("update.proxy", "proxy:3128", "http://proxy:3128"),
                                ("checks.ignore", "ssd, foo", "SSD ksm"), ("eol.rhel", "foo", "eus, els"),
                                ("tags.prod", "a b;c", "live, prod")):
            opt = O[tuple(name.split(".", 1))]
            self.assertTrue(opt.error(bad), name)
            self.assertIsNone(opt.error(good), name)
        self.assertEqual(O["tags", "node"].norm("on"), "yes")


class TestEditSetting(unittest.TestCase):
    TEXT = "# mine\n[tags]\n# why\n#node = no\nvlan = no  # Bob\nprod = a,\n  b\n# end\n\n[storage]\nx = ssd\n"

    def test_replaces_only_that_line(self):
        self.assertEqual(Q.edit_setting(self.TEXT, "tags", "node", "yes"),
                         self.TEXT.replace("#node = no", "node = yes"))
        self.assertEqual(Q.edit_setting(self.TEXT, "tags", "vlan", "yes"),
                         self.TEXT.replace("vlan = no  # Bob", "vlan = yes  # Bob"))
        self.assertEqual(Q.edit_setting(self.TEXT, "tags", "prod", "c"),
                         self.TEXT.replace("prod = a,\n  b\n", "prod = c\n"))

    def test_back_to_the_default(self):
        self.assertEqual(Q.edit_setting(self.TEXT, "tags", "vlan", None),
                         self.TEXT.replace("vlan = no  # Bob", "#vlan = yes"))
        self.assertEqual(Q.edit_setting(self.TEXT, "storage", "x", None),
                         self.TEXT.replace("x = ssd\n", ""))
        both = Q.edit_setting(self.TEXT, "tags", "node", "yes")
        self.assertEqual(Q.edit_setting(both, "tags", "node", None), self.TEXT)

    def test_new_key_and_section(self):
        out = Q.edit_setting(self.TEXT, "cpu", "prefer", "level")
        self.assertEqual(settings(out), {("cpu", "prefer"): "level", **settings(self.TEXT)})
        self.assertIn("# end\n", out)

    def test_every_option_in_the_template(self):
        for o in O.values():
            value = "7" if o.span else (o.choices[-1][0] if o.choices else "x")
            out = Q.edit_setting(Q.CONFIG_TEMPLATE, o.sec, o.key, value)
            self.assertEqual(settings(out), {o.id: value})
            self.assertEqual(Q.edit_setting(out, o.sec, o.key, None), Q.CONFIG_TEMPLATE)

    def test_refuses_what_cannot_be_stored(self):
        with self.assertRaises(ValueError):
            Q.edit_setting(self.TEXT, "tags", "node", "a # b")


class ScreenCase(unittest.TestCase):
    def setUp(self):
        self.c = Cluster(single=True)
        self.addCleanup(self.c.close)
        for name, value in (("PVE_DIR", self.c.pve), ("SDN", {}), ("NODES", {})):
            p = patch.object(Q, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.path = os.path.join(self.c.pve, "qmlint", "qmlint.conf")

    def write(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(text)

    def read(self):
        with open(self.path) as f:
            return f.read()

    def keys(self, screen, *keys):
        out = None
        for k in keys:
            out = screen.key(k)
        return out


class TestScreen(ScreenCase):
    def open(self, **kw):
        return Q.SettingsScreen(Q.ConfigEdit(self.path), Q.preview_guests(), **kw)

    def test_change_and_save(self):
        self.write("# my note\n[tags]\n#node = no\n")
        s = self.open()
        self.keys(s, "right", "down", "down", "space")
        out = text_of(s)
        self.assertRegex(out, r"▸ Node tag +yes  changed")
        self.assertIn("● 1 change not saved", out)
        self.assertRegex(out, r"Preview  \d+ \S+ +\S+ → \S*pve1")
        self.assertNotIn("node = yes", self.read())
        self.keys(s, "s")
        self.assertIn("- node = no (default)\n + node = yes", text_of(s))
        self.keys(s, "y")
        self.assertIn("✓ Saved (1 setting)", text_of(s))
        self.assertEqual(self.read(), "# my note\n[tags]\nnode = yes\n")
        with open(self.path + ".old") as f:
            self.assertEqual(f.read(), "# my note\n[tags]\n#node = no\n")
        self.assertEqual(self.keys(s, "q"), "quit")

    def test_choose_with_explanation(self):
        s = self.open()
        self.keys(s, "l", "j", "j", "enter", "down")
        self.assertIn("(•) yes         add the tag", text_of(s))
        self.keys(s, "esc")
        self.assertEqual(s.edit.changed, {})
        self.keys(s, "enter", "down", "down", "enter")
        self.assertEqual(s.edit.changed, {("tags", "node"): "remove"})
        self.keys(s, "r")
        self.assertEqual(s.edit.changed, {})

    def test_back_to_the_old_value_is_no_change(self):
        self.write("[tags]\nnode = on\n")
        s = self.open()
        self.keys(s, "right", "down", "down", "space", "space", "space")
        self.assertEqual(s.edit.changed, {})

    def test_quit_asks(self):
        s = self.open()
        self.assertIsNone(self.keys(s, "right", "space", "q"))
        self.assertIn("Save changes?", text_of(s))
        self.assertIsNone(self.keys(s, "esc"))
        self.assertEqual(self.keys(s, "q", "n"), "quit")
        self.assertFalse(os.path.exists(self.path))
        s = self.open()
        self.assertEqual(self.keys(s, "right", "space", "q", "y"), "quit")
        self.assertEqual(settings(self.read()), {("tags", "vlan"): "no"})

    def test_number_is_checked(self):
        s = self.open()
        self.keys(s, "down", "right", "down", "enter", "backspace", "backspace", "3", "enter")
        self.assertIn("must be a number from 5 to 1440", text_of(s))
        self.keys(s, "0", "0", "enter")
        self.assertEqual(s.edit.changed, {("tags", "autotag_interval"): "300"})

    def test_letters_are_text_while_typing(self):
        s = self.open()
        self.keys(s, "/", *"proxy")
        self.assertIn("▸ Proxy", text_of(s))
        self.keys(s, "enter", "enter", *"http://q:1")
        self.keys(s, "enter")
        self.assertEqual(s.edit.changed, {("update", "proxy"): "http://q:1"})

    def test_marks(self):
        self.write("[checks]\nignore = ssd\n")
        s = self.open()
        self.keys(s, "/", *"ignored")
        self.keys(s, "enter", "enter")
        self.assertIn("[x] ssd", text_of(s, h=60))
        self.keys(s, "space", "enter")
        self.assertEqual(s.edit.changed, {("checks", "ignore"): "agent, ssd"})

    def test_storages_on_demand(self):
        rows = [{"sid": "san01", "node": None, "type": "lvm", "media": "unknown", "how": "VG x"},
                {"sid": "zfs", "node": "pve1", "type": "zfspool", "media": "ssd", "how": "zpool r"}]
        s = self.open(load_storages=lambda: Q.storage_options(rows))
        self.keys(s, "down", "down", "enter")
        self.assertTrue(s.busy)
        self.assertIn("Asking all nodes", text_of(s))
        s.work()
        self.assertIn("auto (unknown)", text_of(s))
        self.keys(s, "space", "down", "space", "space", "s", "y")
        self.assertEqual(settings(self.read()), {("storage", "san01"): "ssd",
                                                 ("node:pve1", "zfs"): "hdd"})

    def test_actions_need_saved_settings(self):
        s = self.open()
        self.assertEqual(self.keys(s, "down", "right", "enter"), "autotag")
        self.keys(s, "down", "enter", "0", "enter", "up")
        self.assertIsNone(self.keys(s, "enter"))
        self.assertIn("Save your changes first", text_of(s))

    def test_edited_meanwhile_is_not_overwritten(self):
        self.write("[tags]\n")
        s = self.open()
        self.keys(s, "right", "space")
        self.write("[tags]\n# somebody else\n")
        self.keys(s, "s", "y")
        self.assertIn("Not saved: config changed", text_of(s))
        self.assertEqual(self.read(), "[tags]\n# somebody else\n")
        self.assertTrue(s.edit.changed)

    def test_vlan_no_means_no_vnet(self):
        s = self.open()
        self.keys(s, "right", "space")
        self.assertRegex(text_of(s), r"VNet tags +no")
        self.keys(s, "down", "enter", "home", "up", "up", "up", "enter")
        s.edit.set(O["tags", "vnet"], "vlan")
        self.assertEqual(s.edit.changed[("tags", "vnet")], "vlan")      # not the default now

    def test_fits_every_window(self):
        for w, h in ((200, 60), (100, 30), (80, 24), (79, 24), (60, 15), (30, 8), (10, 3)):
            s = self.open()
            for k in ("", "right", "enter", "esc", "space", "d", "esc", "/", "esc", "q", "esc", "end"):
                if k:
                    s.key(k)
                rows = s.rows(w, h)
                self.assertLessEqual(max(Q._row_len(r) for r in rows), max(20, w - 1))
                if h >= 15:
                    self.assertLessEqual(len(rows), h, (w, h, k))
        self.assertIn("q quit", text_of(self.open(), 80, 24).splitlines()[-1])
        s = self.open()
        s.key("right")
        self.assertIn("q quit", text_of(s, 80, 24).splitlines()[-1])


class TestSetup(ScreenCase):
    def open(self, autotag=False, sdn=False, rhel=False, cpus=False, storages=()):
        rows = [{"sid": s, "node": None, "type": "lvm", "media": m, "how": ""} for s, m in storages]
        opts, media = Q.storage_options(rows)
        return Q.SetupScreen(Q.ConfigEdit(self.path), Q.preview_guests(), opts, media, autotag, sdn,
                             rhel, cpus)

    def asked(self, s):
        return [w if isinstance(w, str) else w.name for w, _ in s.steps]

    def test_only_what_matters(self):
        base = ["tags.vlan", "tags.node", "tags.snapshots", "tags.sorting", "tag_colors.mode",
                "autotag", "summary"]
        self.assertEqual(self.asked(self.open()), base)
        self.assertEqual(self.asked(self.open(sdn=True, rhel=True, cpus=True, storages=[("a", "ssd")])),
                         ["storage", "tags.vlan", "tags.vnet"] + base[1:5] +
                         ["eol.rhel", "cpu.prefer"] + base[5:])

    def test_enter_all_the_way_changes_nothing(self):
        for text in (None, "[tags]\nnode = yes\nsorting = off\n[eol]\nrhel = eus, els\n"):
            if text:
                self.write(text)
            s = self.open(rhel=True, autotag=bool(text), storages=[("san", "unknown")])
            self.keys(s, *["enter"] * (len(s.steps) - 1))
            self.assertEqual(s.steps[s.at][0], "summary")
            self.assertEqual((s.edit.changed, s.auto), ({}, bool(text)))
            self.assertIn("Everything stays at the " + ("current" if text else "default"), text_of(s))
            self.assertIsNone(self.keys(s, "enter"))             # Enter alone does not save
            self.assertEqual(self.keys(s, "y"), "saved")
        self.assertEqual(self.read(), text)

    def test_answers(self):
        s = self.open(storages=[("san", "unknown"), ("zfs", "ssd")])
        out = text_of(s)
        self.assertIn("1 of 8", out)
        self.assertNotIn("zfs", out)
        self.assertIn("1 detected automatically", out)
        self.keys(s, "space", "enter", "enter", "down")
        self.assertRegex(text_of(s), r"Preview  .* → \S*pve1")
        self.keys(s, "enter", "down", "left", "enter", "enter", "down", "down")
        self.assertIn("auto         correct it on every full run without asking  recommended", text_of(s))
        self.keys(s, "enter", "enter")
        self.assertRegex(text_of(s), r"\( \) on .*recommended")        # node + snapshot tag need it
        self.keys(s, "down", "enter")
        out = text_of(s)
        self.assertRegex(out, r"tags\.node +no \(default\) → yes")
        self.assertIn("Then auto-tagging is turned on", out)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.keys(s, "y"), "saved")
        self.assertEqual(settings(self.read()), {
            ("storage", "san"): "ssd", ("tags", "node"): "yes", ("tags", "snapshots"): "yes",
            ("tags", "sorting"): "auto"})

    def test_skip_the_rest_and_quit(self):
        s = self.open()
        self.keys(s, "enter", "down", "esc")
        self.assertRegex(text_of(s), r"tags\.node .*yes")
        self.assertEqual(self.keys(s, "q"), "quit")
        self.assertFalse(os.path.exists(self.path))


class TestTerminal(ScreenCase):
    """The real program in a pseudo terminal."""

    def pty(self, args, answers, **env):
        return run_pty([sys.executable, LAUNCH, QMLINT, "--no-update-check"] + args,
                       self.c.env(**dict({"TERM": "xterm", "COLUMNS": "100", "LINES": "30"}, **env)),
                       answers, timeout=60)

    def test_config(self):
        for term in ("xterm", "some-new-terminal"):              # unknown on older systems
            if os.path.exists(self.path):
                os.unlink(self.path)
            out = self.pty(["config"], [("VLAN tags", "l s"), ("save", "y"), ("Saved (1", "q")],
                           TERM=term)
            self.assertIn("✓ Saved %s" % self.path, out)
            self.assertIn("[tags] vlan: yes (default) → no", out)
            self.assertEqual(settings(self.read()), {("tags", "vlan"): "no"})
            self.assertNotIn("\x1b[40m", out)                    # keeps the terminal's background

    def test_no_screen_shows_the_text(self):
        self.assertIn("No config yet", self.pty(["config"], [], TERM="dumb"))

    def test_first_install_asks_everything_later_only_storages(self):
        out = self.pty(["--init", "--missing"], [("qmlint setup", "\x1b"), ("without saving", "y")])
        self.assertIn("✓ Created %s" % self.path, out)
        self.assertEqual(settings(self.read()), {})
        out = self.pty(["--init", "--missing"], [("Enter=skip: ", "s")] * 2)
        self.assertNotIn("Esc skip", out)
        self.assertEqual(settings(self.read())["storage", "nas"], "ssd")

    def test_quit_writes_nothing(self):
        out = self.pty(["--init"], [("qmlint setup", "\x1b"), ("without saving", "q")])
        self.assertIn("Nothing changed", out)
        self.assertFalse(os.path.exists(self.path))

    def test_ctrl_c(self):
        out = self.pty(["config"], [("VLAN tags", "l "), ("not saved", "\x03")])
        self.assertIn("Not saved: 1 change(s)", out)
        self.assertFalse(os.path.exists(self.path))

    def test_auto_tagging_asks_only_once(self):
        steps = [("qmlint setup", "\r"), ("VLANs?", "\r"), ("node they are", "\r"), ("snapshots?", "\r"),
                 ("same order", "\r"), ("colors for", "\r")]
        out = self.pty(["--init"], steps + [("background?", "j\r"), ("without saving", "y")])
        self.assertIn("✓ Auto-tagging is on", out)
        self.assertNotIn("Enable auto-tagging?", out)
        with open(os.path.join(self.c.pve, "qmlint", "autotag")) as f:
            self.assertTrue(json.load(f)["enabled"])

    def test_auto_tagging_off_asks(self):
        state = os.path.join(self.c.pve, "qmlint", "autotag")
        os.makedirs(os.path.dirname(state))
        for answer, left in (("n", True), ("y", False)):
            with open(state, "w") as f:
                json.dump({"enabled": True, "nodes": ["pve1"], "last": 1}, f)
            self.pty(["config"], [("VLAN tags", "jl\r"), ("on all nodes? [y/N]", answer),
                                  ("goes back", "\r"), ("Interval", "q")])
            with open(state) as f:
                self.assertIs(json.load(f)["enabled"], left)

    def test_editor(self):
        editor = os.path.join(self.c.dir, "editor.py")
        with open(editor, "w") as f:
            f.write("import sys\nopen(sys.argv[1], 'a').write('[cpu]\\nprefer = level\\n')\n")
        self.write("[tags]\nvlan = no\n")
        out = self.pty(["config"], [("VLAN tags", "\x1bOFl\r"), ("goes back", "\r"), ("Edit as", "q")],
                       EDITOR="%s %s" % (sys.executable, editor), VISUAL="")
        self.assertIn("✓ Saved", out)
        self.assertEqual(settings(self.read()), {("tags", "vlan"): "no", ("cpu", "prefer"): "level"})


class TestCommands(ScreenCase):
    def q(self, *args):
        return run(self.c, "config", *args)

    def test_get_set_unset(self):
        self.assertEqual(self.q("get", "tags.node").stdout, "no\n")
        p = self.q("set", "tags.node", "yes")
        self.assertIn("[tags] node: no (default) → yes", p.stdout)
        self.assertEqual(self.q("get", "tags.node").stdout, "yes\n")
        before = os.stat(self.path).st_mtime_ns
        self.assertIn("unchanged", self.q("set", "tags.node", "yes").stdout)
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)
        self.assertEqual(self.q("unset", "tags.node").returncode, 0)
        self.assertEqual(settings(self.read()), {})

    def test_free_sections_and_nodes(self):
        for name, value in (("storage.san01", "ssd"), ("node:pve1.local-zfs", "hdd"),
                            ("node:pve1.cpu.prefer", "level"), ("eol.ubuntu:20.04", "2030-04-23"),
                            ("tag_colors.pve1", "0F766E:FFFFFF")):
            self.assertEqual(self.q("set", name, value).returncode, 0, name)
        got = settings(self.read())
        self.assertEqual(got["node:pve1", "cpu.prefer"], "level")
        self.assertEqual(got["eol", "ubuntu:20.04"], "2030-04-23")
        self.assertEqual(run(self.c, "config", "show").stderr, "")

    def test_errors(self):
        for args, text in ((("set", "tags.node", "maybe"), "must be one of: no, yes, remove"),
                           (("set", "tags.nodes", "yes"), "did you mean tags.node?"),
                           (("set", "storage.x", "fast"), "must be ssd or hdd"),
                           (("set", "node:pve1.storage.x", "ssd"), "not a setting for one node"),
                           (("set", "tags.node"), "Usage"), (("get",), "Usage"),
                           (("get", "node"), "use <section>.<option>"), (("foo",), "Usage")):
            p = self.q(*args)
            self.assertNotEqual(p.returncode, 0, args)
            self.assertIn(text, p.stderr, args)
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
