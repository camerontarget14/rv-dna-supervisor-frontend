#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import dna_sup_publish as P  # noqa: E402
from dna_sup_api import ApiError  # noqa: E402
from dna_sup_notes import ATTACHING, PUBLISHED, WRITING, Notes  # noqa: E402


class RowsTests(unittest.TestCase):
    def rows(self, notes, clips=None, transcripts=("6990",)):
        return P.publish_rows(
            notes.shown_or_reviewed(),
            {"7000": "mk090_v001"},
            lambda v: v in transcripts,
            clips or {},
            busy_states=(WRITING, ATTACHING),
            published_state=PUBLISHED,
        )

    def test_rows(self):
        notes = Notes()
        notes.mark_reviewed(6990, "mk020_v003")
        notes.set_content(6990, "Soften the key.")
        notes.mark_reviewed(6991, "mk030_v001")  # nothing at all
        notes.mark_reviewed(6992, "mk040_v001")
        notes.set_pictures(6992, [(12, "/tmp/x.png")])  # pictures only
        rows = self.rows(notes, {"6990": 2, "7000": 1})
        self.assertEqual(
            [(r["name"], r["note"], r["transcript"], r["clips"]) for r in rows],
            [
                ("mk020_v003", True, True, 2),
                ("mk040_v001", True, False, 0),
                ("mk090_v001", False, False, 1),
            ],
        )

    def test_a_note_being_prepared_or_already_published_is_not_offered(self):
        notes = Notes()
        notes.mark_reviewed(6990, "a")
        notes.set_content(6990, "text", WRITING)
        self.assertFalse(self.rows(notes)[0]["note"])
        notes.set_content(6990, "text", PUBLISHED)
        self.assertFalse(self.rows(notes)[0]["note"])
        notes.set_content(6990, "text, edited since")  # saved again
        self.assertTrue(self.rows(notes)[0]["note"])


class PublishVersionTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.fail = {}
        self.counts = {"published_count": 1, "failed_count": 0}
        originals = {}

        def fake(name, answer):
            def call(*args, **kwargs):
                self.calls.append((name, args[3:], kwargs))
                if name in self.fail:
                    raise self.fail[name]
                return answer() if callable(answer) else answer

            originals[name] = getattr(P, name)
            setattr(P, name, call)

        fake("publish_transcript", {"outcome": "created"})
        fake("publish_recording", {"published_count": 2})
        fake("publish_note", lambda: self.counts)
        fake("save_draft", None)
        fake("upload_attachment", "att-9")
        self.addCleanup(lambda: [setattr(P, n, f) for n, f in originals.items()])

    def run_it(self, **kwargs):
        options = dict(note=True, transcript=True, recording=True)
        options.update(kwargs)
        return P.publish_version("http://x", "s@example.com", "45", "6990", **options)

    def test_order_is_transcript_recording_note(self):
        result = self.run_it()
        self.assertEqual(
            [c[0] for c in self.calls],
            ["publish_transcript", "publish_recording", "publish_note"],
        )
        self.assertEqual(
            result["steps"],
            [
                (P.TRANSCRIPT, True, "published"),
                (P.RECORDING, True, "2 clips published"),
                (P.NOTE, True, "published"),
            ],
        )
        self.assertTrue(P.note_published(result))

    def test_only_what_is_ticked(self):
        self.run_it(transcript=False, recording=False)
        self.assertEqual([c[0] for c in self.calls], ["publish_note"])

    def test_unsent_pictures_go_with_the_note(self):
        result = self.run_it(
            transcript=False,
            recording=False,
            unsent_pictures=[(12, "/tmp/a.png")],
            kept_attachments=["web-1", "att-1"],
        )
        self.assertEqual(
            [c[0] for c in self.calls], ["upload_attachment", "save_draft", "publish_note"]
        )
        self.assertEqual(self.calls[1][2], {"attachment_ids": ["web-1", "att-1", "att-9"]})
        self.assertEqual(result["sent"], [(12, "/tmp/a.png", "att-9")])

    def test_one_part_failing_does_not_stop_the_others(self):
        self.fail["publish_transcript"] = ApiError("Not Found", 404)
        self.fail["publish_recording"] = ApiError("This version has no clips", 422)
        result = self.run_it()
        self.assertEqual(
            result["steps"],
            [
                (P.TRANSCRIPT, False, "transcript publishing is switched off on this DNA server"),
                (P.RECORDING, False, "This version has no clips"),
                (P.NOTE, True, "published"),
            ],
        )

    def test_note_counts(self):
        self.counts = {"published_count": 0, "failed_count": 1}
        self.assertFalse(P.note_published(self.run_it(transcript=False, recording=False)))
        self.counts = {"skipped_count": 1}
        self.assertEqual(
            self.run_it(transcript=False, recording=False)["steps"], [(P.NOTE, True, "unchanged")]
        )
        self.counts = {}
        self.assertFalse(P.note_published(self.run_it(transcript=False, recording=False)))

    def test_summarize(self):
        good = {"steps": [(P.NOTE, True, "published")]}
        bad = {"steps": [(P.TRANSCRIPT, False, "it failed"), (P.NOTE, True, "published")]}
        self.assertEqual(P.summarize([("a", good)]), (True, "a: Note published"))
        ok, text = P.summarize([("a", good), ("b", bad)])
        self.assertFalse(ok)
        self.assertIn("b: Transcript NOT published: it failed; Note published", text)


if __name__ == "__main__":
    unittest.main()
