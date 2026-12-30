#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""DNA sign-in state for the DNA Supervisor RV package.

SPIKE: sign-in is an email address and nothing else. It works against a DNA
backend running with ``AUTH_PROVIDER=none``, which takes the bearer token to
be the caller's email. Anyone who can reach that backend can sign in as
anyone, so this is to be replaced once DNA's authentication is settled.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

import json
from dataclasses import asdict, dataclass
from typing import Callable, Optional
from urllib.parse import urlsplit

URL_SETTING = "url"
SESSION_SETTING = "session"

_LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")


def normalize_url(url: str) -> str:
    """Return a canonical DNA backend URL, or raise ValueError.

    A missing scheme defaults to http for local hosts and https otherwise.
    Query strings, fragments and trailing slashes are dropped.
    """
    url = (url or "").strip()
    if not url:
        raise ValueError(
            "Enter the DNA backend URL, for example http://localhost:8000"
        )

    if "://" not in url:
        host = url.split("/", 1)[0].rsplit(":", 1)[0].lower()
        url = ("http://" if host in _LOCAL_HOSTS else "https://") + url

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"Not a valid http(s) URL: {url}")

    return f"{scheme}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


def normalize_email(email: str) -> str:
    """Return the email trimmed and lower-cased, or raise ValueError."""
    email = (email or "").strip().lower()
    name, at, domain = email.partition("@")
    if not name or not at or not domain or " " in email:
        raise ValueError("Enter the email address you use in DNA")
    return email


@dataclass(frozen=True)
class DnaEntityRef:
    id: str
    name: Optional[str] = None

    @property
    def display_name(self) -> str:
        return self.name or self.id


@dataclass(frozen=True)
class DnaSession:
    """Who is signed in, and to which backend."""

    email: str
    api_base_url: str

    @property
    def token(self) -> str:
        # SPIKE: with AUTH_PROVIDER=none the backend reads the token as the email.
        return self.email

    def auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, data: str) -> "DnaSession":
        raw = json.loads(data)
        return cls(
            email=normalize_email(raw["email"]),
            api_base_url=normalize_url(raw["api_base_url"]),
        )


class SessionStore:
    """Persists the backend URL and session through injected settings callables.

    ``read(name, default)`` and ``write(name, value)`` are bound to a
    settings group by the caller (RV's readSettings / writeSettings).
    """

    def __init__(
        self,
        read: Callable[[str, str], str],
        write: Callable[[str, str], None],
    ) -> None:
        self._read = read
        self._write = write

    @property
    def url(self) -> Optional[str]:
        value = self._read(URL_SETTING, "")
        try:
            return normalize_url(value) if value else None
        except ValueError:
            return None

    def set_url(self, url: str) -> str:
        """Save a new backend URL. Signs out when the URL changes."""
        normalized = normalize_url(url)
        if normalized != self.url:
            self.clear_session()
        self._write(URL_SETTING, normalized)
        return normalized

    def load_session(self) -> Optional[DnaSession]:
        data = self._read(SESSION_SETTING, "")
        if not data:
            return None
        try:
            session = DnaSession.from_json(data)
        except (TypeError, ValueError, KeyError, AttributeError):
            return None
        if session.api_base_url != self.url:
            return None
        return session

    def save_session(self, session: DnaSession) -> None:
        self._write(SESSION_SETTING, session.to_json())

    def clear_session(self) -> None:
        self._write(SESSION_SETTING, "")
