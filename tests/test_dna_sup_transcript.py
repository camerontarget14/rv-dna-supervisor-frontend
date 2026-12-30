#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_transcript import Transcript, events_socket_url  # noqa: E402


def seg(segment_id, text, start="2026-12-29T10:00:00Z", **extra):
    return {"segment_id": segment_id, "text": text, "absolute_start_time": start, **extra}


def tick(version_id, confirmed=(), pending=(), playlist_id=45, speaker="Sam"):
    return {
        "type": "transcript",
        "speaker": speaker,
        "confirmed": list(confirmed),
        "pending": list(pending),
        "playlist_id": playlist_id,
        "version_id": version_id,
    }


class TranscriptTests(unittest.TestCase):
    def test_socket_url(self):
        self.assertEqual(events_socket_url("http://localhost:8000/"), "ws://localhost:8000/ws")
        self.assertEqual(events_socket_url("https://dna.example.com"), "wss://dna.example.com/ws")

    def test_live_lines_are_filed_by_version_in_spoken_order(self):
        t = Transcript()
        self.assertTrue(t.apply(tick(6990, [seg("b", "second", "2026-12-29T10:00:05Z")]), "45"))
        self.assertTrue(t.apply(tick("6990", [seg("a", "first", "2026-12-29T10:00:01Z")]), "45"))
        self.assertTrue(t.apply(tick(6991, [seg("c", "other")]), "45"))
        self.assertEqual([s["text"] for s in t.lines("6990")], ["first", "second"])
        self.assertEqual(t.lines(6990)[0]["speaker"], "Sam")
        self.assertEqual(t.version_ids(), ["6990", "6991"])

    def test_same_segment_replaces_itself(self):
        t = Transcript()
        t.apply(tick(6990, [seg("a", "helo")]), "45")
        self.assertTrue(t.apply(tick(6990, [seg("a", "hello")]), "45"))
        self.assertFalse(t.apply(tick(6990, [seg("a", "hello")]), "45"))
        self.assertEqual([s["text"] for s in t.lines(6990)], ["hello"])

    def test_other_playlists_and_other_messages_are_ignored(self):
        t = Transcript()
        self.assertFalse(t.apply(tick(6990, [seg("a", "x")], playlist_id=99), "45"))
        self.assertFalse(t.apply({"type": "bot.status_changed", "payload": {}}, "45"))
        self.assertFalse(t.apply(tick(None, [seg("a", "x")]), "45"))
        self.assertFalse(t.apply("junk", "45"))
        self.assertEqual(t.version_ids(), [])

    def test_pending_text(self):
        t = Transcript()
        self.assertTrue(t.apply(tick(6990, pending=[{"text": "and th"}]), "45"))
        self.assertIn("and th", t.to_html("6990"))
        self.assertNotIn("and th", t.to_html("6991"))  # only for what is in review
        self.assertTrue(t.apply(tick(6990, [seg("a", "and then")], pending=[]), "45"))
        self.assertNotIn("and th</i>", t.to_html("6990"))

    def test_stored_segments_and_edits(self):
        t = Transcript()
        t.load(6990, [seg("a", "stored", speaker="Alex"), {"text": "no id"}, None])
        self.assertEqual(t.lines(6990)[0]["speaker"], "Alex")
        edit = {
            "type": "segment.updated",
            "payload": {"playlist_id": "45", "version_id": "6990", "segment": seg("a", "edited")},
        }
        self.assertTrue(t.apply(edit, "45"))
        self.assertEqual(t.lines(6990)[0]["text"], "edited")

    def test_html_is_one_version(self):
        t = Transcript()
        self.assertIn("No version in review", t.to_html())
        self.assertIn("No version in review", t.to_html("6990"))
        t.apply(tick(6990, [seg("a", "a < b"), seg("b", "more", "2026-12-29T10:00:09Z")]), "45")
        t.apply(tick(6991, [seg("c", "about the other one")]), "45")
        t.set_name(6992, "mk040_v001")
        html = t.to_html("6990")
        self.assertIn("<b>Sam:</b> a &lt; b", html)
        self.assertEqual(html.count("<b>Sam:</b>"), 1)  # not repeated on each line
        self.assertNotIn("about the other one", html)
        self.assertIn("about the other one", t.to_html(6991))
        self.assertIn("Nothing said about this version yet", t.to_html("6992"))

    def test_clear(self):
        t = Transcript()
        t.load(6990, [seg("a", "x")])
        t.clear()
        self.assertFalse(t.has(6990))


if __name__ == "__main__":
    unittest.main()
