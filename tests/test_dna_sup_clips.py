#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_clips import Clips, clip_key, duration_text  # noqa: E402


def clip(version_id, index=1, published=False, recording_id="rec"):
    return {
        "recording_id": recording_id,
        "version_id": version_id,
        "clip_index": index,
        "name": f"{version_id}_clip{index:02d}",
        "duration": 12.0,
        "published": published,
    }


class DurationTests(unittest.TestCase):
    def test_duration_text(self):
        self.assertEqual(duration_text(0), "0:00")
        self.assertEqual(duration_text(41.3), "0:41")
        self.assertEqual(duration_text(125.6), "2:06")
        self.assertEqual(duration_text(3725), "1:02:05")
        self.assertEqual(duration_text(None), "")
        self.assertEqual(duration_text("x"), "")


class ClipsTests(unittest.TestCase):
    def setUp(self):
        self.clips = Clips()
        self.clips.set(
            {
                "1": [clip("1", 1, True), clip("1", 2)],
                "2": [clip("2"), clip("2", 2)],
                "3": [clip("3", published=True)],
            }
        )

    def test_before_dna_answers(self):
        self.assertEqual(Clips().summary("1"), "Asking DNA for the recordings...")

    def test_of_one_version_only(self):
        self.assertEqual([c["clip_index"] for c in self.clips.of("1")], [1, 2])
        self.assertEqual(self.clips.of("9"), [])
        self.assertEqual(self.clips.of(None), [])

    def test_waiting(self):
        self.assertEqual(self.clips.waiting("1"), 1)
        self.assertEqual(self.clips.waiting(), 3)

    def test_summary_of_version(self):
        self.assertEqual(
            self.clips.summary("1"),
            "2 clips of this version: 1 to publish, 1 published. "
            "2 more clips to publish on other versions.",
        )
        self.assertEqual(
            self.clips.summary("3"),
            "1 clip of this version: 1 published. "
            "3 more clips to publish on other versions.",
        )

    def test_summary_without_clips(self):
        self.assertEqual(
            self.clips.summary("9"),
            "No recording of this version yet. "
            "3 more clips to publish on other versions.",
        )
        self.assertIn("3 clips to publish in this review", self.clips.summary(None))
        empty = Clips()
        empty.set({})
        self.assertEqual(empty.summary("9"), "No recording of this version yet.")
        self.assertTrue(empty.summary(None).startswith("No version in review."))

    def test_problem_shows_until_the_next_answer(self):
        self.clips.failed("Could not reach DNA")
        self.assertEqual(self.clips.summary("1"), "Could not reach DNA")
        self.clips.set({})
        self.assertEqual(self.clips.problem, "")

    def test_pictures_asked_for_once(self):
        key = clip_key(clip("1"))
        self.assertEqual(key, ("rec", "1", 1))
        self.assertTrue(self.clips.wants_picture(key))
        self.clips.asked_for_picture(key)
        self.assertFalse(self.clips.wants_picture(key))
        self.assertIsNone(self.clips.picture(key))
        self.clips.set_picture(key, b"jpeg")
        self.assertEqual(self.clips.picture(key), b"jpeg")

    def test_clear(self):
        self.clips.clear()
        self.assertFalse(self.clips.loaded)
        self.assertEqual(self.clips.of("1"), [])


if __name__ == "__main__":
    unittest.main()
