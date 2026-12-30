#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_annotations import Annotations, is_paint_change, picture_name  # noqa: E402


class PureTests(unittest.TestCase):
    def test_is_paint_change(self):
        for name in (
            "sourceGroup000000_paint.frame:12.order",
            "sourceGroup000000_paint.pen:1:12:user.points",
            "sourceGroup000000_paint.text:3:40:user.text",
        ):
            self.assertTrue(is_paint_change(name), name)
        self.assertFalse(is_paint_change("sourceGroup000000_paint.find.frames"))
        self.assertFalse(is_paint_change("sourceGroup000000_paint.paint.nextId"))
        self.assertFalse(is_paint_change("sourceGroup000000_source.media.movie"))
        self.assertFalse(is_paint_change(""))
        self.assertFalse(is_paint_change(None))

    def test_picture_name(self):
        self.assertEqual(picture_name("mk020_comp_v003", 1042), "mk020_comp_v003_f1042.png")
        self.assertEqual(picture_name("shot 1/comp: v3", 7), "shot_1_comp_v3_f0007.png")
        self.assertEqual(picture_name("", 7), "version_f0007.png")


class AnnotationsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.a = Annotations(self.folder)

    def picture(self, frame, name="mk020_v003"):
        path = self.a.new_path(name, frame)
        open(path, "wb").write(b"png")
        return path

    def test_a_frame_drawn_on_again_replaces_its_picture(self):
        first = self.picture(12)
        self.assertIsNone(self.a.set(6990, 12, first))
        second = self.picture(12)
        self.assertNotEqual(first, second)
        self.assertEqual(os.path.basename(first), os.path.basename(second))
        self.assertIsNone(self.a.set("6990", 12, second))
        self.assertFalse(os.path.exists(first))
        self.assertEqual(self.a.pictures(6990), [(12, second)])

    def test_sending(self):
        p12, p5 = self.picture(12), self.picture(5)
        self.a.set(6990, 12, p12)
        self.a.set(6990, 5, p5)
        self.assertEqual(self.a.unsent(6990), [(5, p5), (12, p12)])
        self.assertEqual(self.a.versions_with_unsent(), ["6990"])
        self.assertTrue(self.a.sent(6990, 5, p5, "att-5"))
        self.assertEqual(self.a.unsent(6990), [(12, p12)])
        self.assertEqual(self.a.attachment_ids(6990), ["att-5"])
        # drawn on again while the old picture was on its way
        newer = self.picture(12)
        self.a.set(6990, 12, newer)
        self.assertFalse(self.a.sent(6990, 12, p12, "att-old"))
        self.assertEqual(self.a.unsent(6990), [(12, newer)])

    def test_replacing_or_removing_a_sent_picture_returns_its_attachment(self):
        p = self.picture(5)
        self.a.set(6990, 5, p)
        self.a.sent(6990, 5, p, "att-5")
        self.assertEqual(self.a.set(6990, 5, self.picture(5)), "att-5")
        self.assertIsNone(self.a.remove(6990, 5))
        self.assertEqual(self.a.pictures(6990), [])
        self.assertIsNone(self.a.remove(6990, 99))

    def test_clear(self):
        self.a.set(6990, 5, self.picture(5))
        self.a.clear()
        self.assertEqual(self.a.pictures(6990), [])
        self.assertFalse(os.path.exists(self.folder))


if __name__ == "__main__":
    unittest.main()
