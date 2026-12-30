#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_notes import (  # noqa: E402
    ATTACHING,
    FAILED,
    SAVED,
    SAVING,
    WRITING,
    Notes,
    status_text,
)

ME = "sup@example.com"


def draft(version_id, content, email=ME, **extra):
    return {"user_email": email, "version_id": version_id, "content": content, **extra}


class NotesTests(unittest.TestCase):
    def test_reviewed_versions_with_a_transcript_can_be_written(self):
        notes = Notes()
        notes.mark_reviewed(6990, "mk020_v003")
        notes.mark_reviewed("6991", "mk030_v001")
        notes.mark_reviewed(6992, "mk040_v001")
        to_write = notes.to_write(lambda v: v != "6992")
        self.assertEqual([n["name"] for n in to_write], ["mk020_v003", "mk030_v001"])

    def test_published_and_in_flight_notes_are_not_written_again(self):
        notes = Notes()
        notes.mark_reviewed(6990, "a")
        notes.mark_reviewed(6991, "b")
        notes.load_drafts([draft("6990", "done", published=True)], ME, {})
        notes.set_state(6991, WRITING)
        self.assertEqual(notes.to_write(lambda v: True), [])
        self.assertEqual(notes.writing(), 1)

    def test_a_note_with_text_is_not_written_over(self):
        notes = Notes()
        notes.mark_reviewed(6990, "a")
        notes.set_content(6990, "Soften the key.")
        self.assertEqual(notes.to_write(lambda v: True), [])
        notes.set_content(6990, "  ")
        self.assertEqual(len(notes.to_write(lambda v: True)), 1)

    def test_drafts_from_dna_keep_only_this_person(self):
        notes = Notes()
        notes.load_drafts(
            [
                draft("6990", "mine", email="SUP@example.com"),
                draft("6991", "theirs", email="other@example.com"),
                draft("-1", "scratch"),
                draft("6993", "sent", published=True),
                "junk",
            ],
            ME,
            {"6990": "mk020_v003"},
        )
        shown = notes.shown()
        self.assertEqual([(n["name"], n["content"], n["state"]) for n in shown],
                         [("mk020_v003", "mine", SAVED)])

    def test_a_note_in_flight_is_not_overwritten_by_dna(self):
        notes = Notes()
        notes.set_content(6990, "typed here", SAVING)
        notes.load_drafts([draft("6990", "older")], ME, {})
        self.assertEqual(notes.get(6990)["content"], "typed here")

    def test_annotated_frames(self):
        notes = Notes()
        notes.mark_reviewed(6990, "a")
        notes.set_pictures(6990, [(12, "/tmp/a_f0012.png")])
        self.assertEqual(len(notes.shown()), 1)  # shown though it has no text
        notes.set_state(6990, ATTACHING)
        self.assertEqual(notes.writing(), 1)
        self.assertIn("annotated", status_text(notes.get(6990)))
        notes.load_drafts([draft("6990", "x", attachment_ids=["web-1"])], ME, {})
        self.assertEqual(notes.get(6990)["other_attachments"], ["web-1"])
        self.assertEqual(notes.get(6990)["content"], "")  # in flight: text left alone

    def test_states_and_status_text(self):
        notes = Notes()
        notes.mark_reviewed(6990, "a")
        self.assertEqual(notes.shown(), [])  # nothing to show yet
        notes.set_state(6990, WRITING)
        self.assertIn("writing", status_text(notes.get(6990)))
        notes.set_content(6990, "Soften the key.")
        self.assertEqual(notes.get(6990)["state"], SAVED)
        notes.set_state(6990, FAILED, "Could not write the note: no LLM")
        self.assertEqual(status_text(notes.get(6990)), "Could not write the note: no LLM")
        self.assertEqual(notes.get(6990)["content"], "Soften the key.")
        notes.clear()
        self.assertIsNone(notes.get(6990))


class PlaceholderTests(unittest.TestCase):
    def test_says_what_is_going_on(self):
        from dna_sup_notes import ATTACHING, FAILED, WRITING, placeholder_text

        self.assertIn("Still generating", placeholder_text({"state": WRITING}))
        self.assertIn("annotated frames", placeholder_text({"state": ATTACHING}))
        self.assertIn("could not write", placeholder_text({"state": FAILED}))
        self.assertIn("move to another version", placeholder_text({"state": None}, True))
        self.assertIn("nothing said", placeholder_text({"state": None}, False))


if __name__ == "__main__":
    unittest.main()
