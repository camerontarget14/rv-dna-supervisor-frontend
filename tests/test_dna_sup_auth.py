#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dna_sup_auth import (  # noqa: E402
    DnaSession,
    SessionStore,
    normalize_email,
    normalize_url,
)


def make_session(**overrides):
    values = dict(
        email="sup@example.com",
        api_base_url="http://localhost:8000",
    )
    values.update(overrides)
    return DnaSession(**values)


def make_store(initial=None):
    settings = dict(initial or {})
    return SessionStore(settings.get, settings.__setitem__), settings


class NormalizeTests(unittest.TestCase):
    def test_url_scheme_defaults(self):
        self.assertEqual(normalize_url("localhost:8000/"), "http://localhost:8000")
        self.assertEqual(normalize_url("dna.example.com"), "https://dna.example.com")

    def test_url_drops_query_and_keeps_path(self):
        self.assertEqual(
            normalize_url("HTTPS://DNA.example.com/api/?x=1#y"),
            "https://dna.example.com/api",
        )

    def test_url_rejects_empty_and_other_schemes(self):
        for bad in ("", "  ", "ftp://dna.example.com"):
            with self.assertRaises(ValueError):
                normalize_url(bad)

    def test_email(self):
        self.assertEqual(normalize_email("  Sup@Example.com "), "sup@example.com")
        for bad in ("", "sup", "@example.com", "sup@", "a b@example.com"):
            with self.assertRaises(ValueError):
                normalize_email(bad)


class SessionTests(unittest.TestCase):
    def test_token_is_the_email(self):
        self.assertEqual(
            make_session().auth_headers(),
            {"Authorization": "Bearer sup@example.com"},
        )

    def test_json_round_trip(self):
        session = make_session()
        self.assertEqual(DnaSession.from_json(session.to_json()), session)


class StoreTests(unittest.TestCase):
    def test_save_and_load(self):
        store, _ = make_store()
        store.set_url("localhost:8000")
        store.save_session(make_session())
        self.assertEqual(store.load_session(), make_session())

    def test_changing_url_signs_out(self):
        store, _ = make_store()
        store.set_url("localhost:8000")
        store.save_session(make_session())
        store.set_url("localhost:9000")
        self.assertIsNone(store.load_session())

    def test_same_url_keeps_session(self):
        store, _ = make_store()
        store.set_url("localhost:8000")
        store.save_session(make_session())
        store.set_url("http://localhost:8000/")
        self.assertIsNotNone(store.load_session())

    def test_bad_saved_session_is_ignored(self):
        for bad in ("not json", "{}", '{"email": "x"}', "[]"):
            store, _ = make_store({"url": "http://localhost:8000", "session": bad})
            self.assertIsNone(store.load_session())


if __name__ == "__main__":
    unittest.main()
