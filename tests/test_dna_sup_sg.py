#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_sg import (  # noqa: E402
    parse_sg_context,
    parse_tracking_info,
    shotgrid_user_email,
)


class ParseSgContextTests(unittest.TestCase):
    def test_playlist(self):
        context = parse_sg_context("771|Playlist|TEST_REVIEW_001|157|valid")
        self.assertTrue(context.is_playlist)
        self.assertEqual(
            (context.entity_id, context.name, context.project_id),
            ("771", "TEST_REVIEW_001", "157"),
        )

    def test_name_with_pipes(self):
        self.assertEqual(parse_sg_context("771|Playlist|A|B|157|valid").name, "A|B")

    def test_cleared_invalid_and_malformed(self):
        for contents in ("-1||||", "771|Playlist|X|157|invalid", "", "garbage", None):
            self.assertIsNone(parse_sg_context(contents))

    def test_other_entity_is_not_a_playlist(self):
        self.assertFalse(parse_sg_context("12|Shot|TST_010|157|valid").is_playlist)

    def test_display_name_falls_back_to_id(self):
        self.assertEqual(parse_sg_context("771|Playlist||157|valid").display_name, "771")


class ParseTrackingInfoTests(unittest.TestCase):
    def test_pairs_when_good(self):
        info = ["id", "6990", "name", "mk020_comp_v003", "dangling"]
        self.assertEqual(
            parse_tracking_info(info, " good"),
            {"id": "6990", "name": "mk020_comp_v003"},
        )

    def test_empty_unless_good(self):
        self.assertEqual(parse_tracking_info(["id", "6990"], "pending"), {})
        self.assertEqual(parse_tracking_info(["id", "6990"], None), {})
        self.assertEqual(parse_tracking_info(None, "good"), {})


class FakeUser:
    def __init__(self, login, person=None, error=None):
        self.login = login
        self._person = person
        self._error = error
        self.queries = []

    def create_sg_connection(self):
        return self

    def find_one(self, entity, filters, fields):
        self.queries.append((entity, filters, fields))
        if self._error:
            raise self._error
        return self._person


class ShotgridUserEmailTests(unittest.TestCase):
    def test_email_of_the_logged_in_user(self):
        user = FakeUser("sup", {"type": "HumanUser", "id": 1, "email": "sup@example.com"})
        self.assertEqual(shotgrid_user_email(lambda: user), "sup@example.com")
        self.assertEqual(
            user.queries, [("HumanUser", [["login", "is", "sup"]], ["email"])]
        )

    def test_login_that_is_an_email_when_no_email_is_set(self):
        for person in (None, {"email": None}):
            user = FakeUser("sup@example.com", person)
            self.assertEqual(shotgrid_user_email(lambda: user), "sup@example.com")

    def test_none_when_there_is_nothing_to_go_on(self):
        self.assertIsNone(shotgrid_user_email(lambda: None))
        self.assertIsNone(shotgrid_user_email(lambda: FakeUser("", None)))
        self.assertIsNone(shotgrid_user_email(lambda: FakeUser("sup", None)))

    def test_never_raises(self):
        def no_toolkit():
            raise ImportError("No module named 'sgtk'")

        self.assertIsNone(shotgrid_user_email(no_toolkit))
        broken = FakeUser("sup@example.com", error=RuntimeError("site down"))
        self.assertIsNone(shotgrid_user_email(lambda: broken))


if __name__ == "__main__":
    unittest.main()
