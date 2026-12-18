"""qmlint --init onboarding (storage media)."""

import os
import tempfile
import unittest

from fixture import Cluster
from helpers import run


def storage_block(path):
    with open(path) as f:
        text = f.read()
    block = text[text.index("[storage]"):text.index("[tags]")]
    return [l for l in block.splitlines()[1:] if l.strip() and not l.startswith("#")], text


class TestInit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Cluster()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def setUp(self):
        self.conf = os.path.join(tempfile.mkdtemp(), "qmlint.conf")

    def init(self, answers):
        return run(self.c, "--init", "--config", self.conf, input=answers)

    def test_lists_image_storages_with_detection(self):
        # order: ceph, hddpool, local-lvm, local-zfs, nas, san01 ('local' has no images)
        p = self.init("\n" * 6)
        self.assertEqual(p.returncode, 0, p.stderr)
        for s in ("detected: ssd (Ceph OSD classes)", "detected: hdd (zpool tank)",
                  "detected: hdd (VG pve)", "detected: ssd (zpool rpool)"):
            self.assertIn(s, p.stdout)
        self.assertNotIn("  local  ", p.stdout)
        self.assertEqual(p.stdout.count("unknown"), 2)                  # nas, san01
        self.assertIn("no storage overrides needed", p.stdout)

    def test_answers_written_comments_kept(self):
        p = self.init("\n\n\n\ns\nh\n")
        self.assertIn("Created", p.stdout)
        entries, text = storage_block(self.conf)
        self.assertEqual(entries, ["nas = ssd", "san01 = hdd"])
        self.assertIn("# Storage media for storages", text)
        self.assertIn("[checks]", text)

    def test_same_as_detected_is_not_written(self):
        self.init("s\nh\n\n\n\n\n")                                    # ceph=ssd, hddpool=hdd
        self.assertEqual(storage_block(self.conf)[0], [])

    def test_rerun_keeps_and_resets(self):
        self.init("\n\n\n\ns\nh\n")
        p = self.init("\n\n\n\na\n\n")                                  # nas back to auto
        self.assertIn("Updated", p.stdout)
        self.assertEqual(storage_block(self.conf)[0], ["san01 = hdd"])

    def test_override_used_by_report(self):
        self.init("\n\n\n\n\n\n")
        with open(self.conf, "a") as f:
            f.write("")
        with open(self.conf) as f:
            text = f.read().replace("[storage]\n", "[storage]\nhddpool = ssd\n", 1)
        with open(self.conf, "w") as f:
            f.write(text)
        p = run(self.c, "--config", self.conf, "-v", "web01")
        self.assertNotIn("should be removed", p.stdout)


if __name__ == "__main__":
    unittest.main()
