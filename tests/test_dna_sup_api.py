#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import io
import json
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_api import (  # noqa: E402
    ApiError,
    ensure_session,
    list_projects,
    playlist_drafts,
    playlist_versions,
    publish_note,
    publish_recording,
    publish_transcript,
    save_draft,
    set_in_review,
    unpublished_clips,
    playlist_clips,
    clip_thumbnail,
    upload_attachment,
    version_segments,
    write_note,
)
from dna_sup_auth import DnaEntityRef  # noqa: E402

BASE = "http://localhost:8000"


class FakeOpener:
    def __init__(self, body=None, error=None):
        self.body = body
        self.error = error
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.error:
            raise self.error
        body = self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()
        return io.BytesIO(body)


def http_error(code, body):
    return urllib.error.HTTPError(BASE, code, "x", {}, io.BytesIO(json.dumps(body).encode()))


class ApiTests(unittest.TestCase):
    def test_list_projects_sends_email_as_token(self):
        opener = FakeOpener([{"id": 124, "name": "Market"}, {"id": "7"}, {"name": "no id"}])
        projects = list_projects(BASE, "sup+a@example.com", opener)
        self.assertEqual(projects, [DnaEntityRef("124", "Market"), DnaEntityRef("7")])
        request = opener.requests[0]
        self.assertEqual(request.full_url, BASE + "/projects/user/sup%2Ba%40example.com")
        self.assertEqual(request.get_header("Authorization"), "Bearer sup+a@example.com")

    def test_http_error_carries_status_and_detail(self):
        opener = FakeOpener(error=http_error(404, {"detail": "User not found"}))
        with self.assertRaises(ApiError) as caught:
            list_projects(BASE, "sup@example.com", opener)
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(str(caught.exception), "User not found")

    def test_unreachable(self):
        opener = FakeOpener(error=urllib.error.URLError("refused"))
        with self.assertRaises(ApiError) as caught:
            list_projects(BASE, "sup@example.com", opener)
        self.assertIsNone(caught.exception.status)
        self.assertIn("Could not reach DNA", str(caught.exception))

    def test_not_json_and_wrong_shape(self):
        for body in (b"<html>", {"not": "a list"}):
            with self.assertRaises(ApiError):
                list_projects(BASE, "sup@example.com", FakeOpener(body))
    def test_ensure_session(self):
        opener = FakeOpener({"_id": "abc", "playlist_ids": ["45"]})
        self.assertEqual(ensure_session(BASE, "sup@example.com", 124, 45, opener), "abc")
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, BASE + "/sessions/ensure-for-playlist")
        self.assertEqual(
            json.loads(request.data), {"project_id": "124", "playlist_id": "45"}
        )
        with self.assertRaises(ApiError):
            ensure_session(BASE, "sup@example.com", "124", "45", FakeOpener({}))

    def test_playlist_versions(self):
        opener = FakeOpener([{"id": 6990, "name": "mk020_comp_v003"}, {"id": "6991"}, {}])
        self.assertEqual(
            playlist_versions(BASE, "sup@example.com", "45", opener),
            {"6990": "mk020_comp_v003", "6991": "6991"},
        )
        self.assertEqual(opener.requests[0].full_url, BASE + "/playlists/45/versions")

    def test_set_in_review(self):
        opener = FakeOpener({"_id": "abc"})
        set_in_review(BASE, "sup@example.com", "abc", "45", "6990", opener=opener)
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.full_url, BASE + "/sessions/abc/in-review")
        self.assertEqual(
            json.loads(request.data),
            {"in_review_playlist_id": "45", "in_review_version_id": "6990"},
        )

    def test_set_in_review_with_time_and_pinned(self):
        opener = FakeOpener({})
        set_in_review(
            BASE, "s@example.com", "abc", "45", "6990", "2026-12-29T10:00:00Z", opener
        )
        self.assertEqual(
            json.loads(opener.requests[0].data)["occurred_at"], "2026-12-29T10:00:00Z"
        )
        pinned = FakeOpener(error=http_error(409, {"detail": "In review is pinned"}))
        with self.assertRaises(ApiError) as caught:
            set_in_review(BASE, "s@example.com", "abc", "45", "6990", opener=pinned)
        self.assertEqual(caught.exception.status, 409)


    def test_version_segments(self):
        opener = FakeOpener([{"segment_id": "a", "text": "hello"}])
        segments = version_segments(BASE, "s@example.com", "45", "6990", opener)
        self.assertEqual(segments[0]["text"], "hello")
        self.assertEqual(
            opener.requests[0].full_url, BASE + "/transcription/segments/45/6990"
        )
        with self.assertRaises(ApiError):
            version_segments(BASE, "s@example.com", "45", "6990", FakeOpener({}))


    def test_write_note(self):
        opener = FakeOpener({"suggestion": " Soften the key. ", "prompt": "p", "context": "c"})
        self.assertEqual(write_note(BASE, "s@example.com", 45, 6990, opener), "Soften the key.")
        request = opener.requests[0]
        self.assertEqual(request.full_url, BASE + "/generate-note")
        self.assertEqual(
            json.loads(request.data),
            {"playlist_id": "45", "version_id": "6990", "user_email": "s@example.com"},
        )
        with self.assertRaises(ApiError):
            write_note(BASE, "s@example.com", 45, 6990, FakeOpener({"suggestion": None}))

    def test_save_draft(self):
        opener = FakeOpener({"_id": "d1"})
        save_draft(BASE, "s+x@example.com", "45", "6990", "Soften the key.", True, opener=opener)
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(
            request.full_url,
            BASE + "/playlists/45/versions/6990/draft-notes/s%2Bx%40example.com",
        )
        self.assertEqual(
            json.loads(request.data), {"content": "Soften the key.", "edited": True}
        )

    def test_save_draft_changes_only_what_is_given(self):
        opener = FakeOpener({"_id": "d1"})
        save_draft(BASE, "s@example.com", "45", "6990", attachment_ids=["a1"], opener=opener)
        self.assertEqual(json.loads(opener.requests[0].data), {"attachment_ids": ["a1"]})

    def test_upload_attachment(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "mk020_v003_f0012.png")
            with open(path, "wb") as handle:
                handle.write(b"\x89PNG-bytes")
            opener = FakeOpener({"id": "att-1", "filename": "mk020_v003_f0012.png"})
            self.assertEqual(upload_attachment(BASE, "s@example.com", path, opener), "att-1")
            request = opener.requests[0]
            self.assertEqual(request.full_url, BASE + "/api/attachments")
            self.assertIn("multipart/form-data; boundary=", request.get_header("Content-type"))
            self.assertIn(b'name="file"; filename="mk020_v003_f0012.png"', request.data)
            self.assertIn(b"\x89PNG-bytes", request.data)
            with self.assertRaises(ApiError):
                upload_attachment(BASE, "s@example.com", path, FakeOpener({}))

    def test_playlist_drafts(self):
        opener = FakeOpener([{"version_id": "6990", "content": "x"}])
        self.assertEqual(len(playlist_drafts(BASE, "s@example.com", "45", opener)), 1)
        self.assertEqual(opener.requests[0].full_url, BASE + "/playlists/45/draft-notes")


    def test_publish_note_targets_one_version_and_no_statuses(self):
        opener = FakeOpener({"published_count": 1, "failed_count": 0})
        counts = publish_note(BASE, "s@example.com", 45, 6990, opener)
        self.assertEqual(counts["published_count"], 1)
        request = opener.requests[0]
        self.assertEqual(request.full_url, BASE + "/playlists/45/publish-notes")
        self.assertEqual(
            json.loads(request.data),
            {
                "user_email": "s@example.com",
                "targets": [{"user_email": "s@example.com", "version_id": "6990"}],
                "status_version_ids": [],
            },
        )

    def test_publish_transcript_and_recording(self):
        opener = FakeOpener({"outcome": "created"})
        self.assertEqual(
            publish_transcript(BASE, "s@example.com", "45", 6990, opener)["outcome"],
            "created",
        )
        self.assertEqual(opener.requests[0].full_url, BASE + "/playlists/45/publish-transcript")
        self.assertEqual(json.loads(opener.requests[0].data), {"version_id": "6990"})
        opener = FakeOpener({"published_count": 2})
        publish_recording(BASE, "s@example.com", "45", "6990", opener)
        self.assertEqual(opener.requests[0].full_url, BASE + "/playlists/45/publish-recording")
        off = FakeOpener(error=http_error(404, {"detail": "Not Found"}))
        with self.assertRaises(ApiError) as caught:
            publish_transcript(BASE, "s@example.com", "45", "6990", off)
        self.assertEqual(caught.exception.status, 404)

    def test_unpublished_clips(self):
        opener = FakeOpener(
            [
                {"version_id": 6990, "clips": [{"published": False}, {"published": True}, {}]},
                {"version_id": "6991", "clips": [{"published": True}]},
                {"version_id": "6992", "clips": None},
                "junk",
            ]
        )
        self.assertEqual(unpublished_clips(BASE, "s@example.com", "45", opener), {"6990": 2})
        self.assertEqual(opener.requests[0].full_url, BASE + "/playlists/45/recordings")

    def test_playlist_clips(self):
        opener = FakeOpener(
            [
                {
                    "version_id": 7454,
                    "clips": [
                        {
                            "recording_id": "abc",
                            "version_id": "7454",
                            "name": "v025_clip01",
                            "clip_index": 1,
                            "duration": 36.8,
                            "published": True,
                            "published_version_id": "7537",
                        },
                        {"recording_id": "def", "clip_index": "2"},
                        "junk",
                    ],
                },
                {"version_id": None, "clips": [{}]},
            ]
        )
        clips = playlist_clips(BASE, "s@example.com", "45", opener)
        self.assertEqual(list(clips), ["7454"])
        self.assertEqual(
            clips["7454"][0],
            {
                "recording_id": "abc",
                "version_id": "7454",
                "clip_index": 1,
                "name": "v025_clip01",
                "duration": 36.8,
                "published": True,
            },
        )
        self.assertEqual(clips["7454"][1]["clip_index"], 2)
        self.assertFalse(clips["7454"][1]["published"])

    def test_clip_thumbnail(self):
        opener = FakeOpener(b"\xff\xd8jpeg")
        data = clip_thumbnail(BASE, "s@example.com", "abc", "7454", 2, opener)
        self.assertEqual(data, b"\xff\xd8jpeg")
        request = opener.requests[0]
        self.assertEqual(
            request.full_url, BASE + "/recordings/abc/clips/7454/2/thumbnail"
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer s@example.com")


if __name__ == "__main__":
    unittest.main()
