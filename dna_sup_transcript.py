#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""The transcript of a review, kept by version, for the DNA panel.

Fed from two places: DNA's stored segments for a version, and the live
messages on DNA's event socket while people talk. Both carry segments with a
stable ``segment_id``, so the same line arriving twice replaces itself.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

from html import escape
from typing import Dict, Iterable, List, Mapping, Optional


def events_socket_url(api_base_url: str) -> str:
    """DNA's socket of live events (transcript lines among them)."""
    base = api_base_url.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return f"{base}/ws"


def _segment(raw, speaker=None) -> Optional[dict]:
    if not isinstance(raw, Mapping):
        return None
    segment_id = raw.get("segment_id") or raw.get("id")
    text = str(raw.get("text") or "").strip()
    if not segment_id or not text:
        return None
    return {
        "id": str(segment_id),
        "text": text,
        "speaker": str(raw.get("speaker") or speaker or "").strip(),
        "start": str(raw.get("absolute_start_time") or ""),
    }


class Transcript:
    """What was said, filed under the version it was said about."""

    def __init__(self) -> None:
        # version id -> {"name", "segments": {segment id: segment}, "pending"}
        # In the order the versions were first seen.
        self._versions: Dict[str, dict] = {}

    def clear(self) -> None:
        self._versions = {}

    def _version(self, version_id) -> dict:
        return self._versions.setdefault(
            str(version_id), {"name": None, "segments": {}, "pending": []}
        )

    def has(self, version_id) -> bool:
        return str(version_id) in self._versions

    def version_ids(self) -> List[str]:
        return list(self._versions)

    def set_name(self, version_id, name: Optional[str]) -> None:
        self._version(version_id)["name"] = name or None

    def load(self, version_id, segments: Iterable) -> None:
        """Take DNA's stored segments for a version."""
        version = self._version(version_id)
        for raw in segments or []:
            segment = _segment(raw)
            if segment:
                version["segments"][segment["id"]] = segment

    def apply(self, message, playlist_id: str) -> bool:
        """Take a message from DNA's event socket. True if anything changed.

        Messages about other playlists, and other kinds of message, are
        ignored.
        """
        if not isinstance(message, Mapping):
            return False
        kind = message.get("type")
        if kind == "segment.updated":
            payload = message.get("payload")
            if not isinstance(payload, Mapping):
                return False
            return self._take(payload, playlist_id, [payload.get("segment")], None)
        if kind != "transcript":
            return False
        confirmed = message.get("confirmed")
        changed = self._take(
            message,
            playlist_id,
            confirmed if isinstance(confirmed, list) else [],
            message.get("speaker"),
        )
        if not changed and not self._about(message, playlist_id):
            return False
        pending = message.get("pending")
        texts = []
        for raw in pending if isinstance(pending, list) else []:
            text = raw.get("text") if isinstance(raw, Mapping) else raw
            text = str(text or "").strip()
            if text:
                texts.append(text)
        version = self._version(message.get("version_id"))
        if texts != version["pending"]:
            version["pending"] = texts
            changed = True
        return changed

    @staticmethod
    def _about(message, playlist_id) -> bool:
        return (
            str(message.get("playlist_id")) == str(playlist_id)
            and message.get("version_id") not in (None, "")
        )

    def _take(self, message, playlist_id, raw_segments, speaker) -> bool:
        if not self._about(message, playlist_id):
            return False
        version = self._version(message.get("version_id"))
        changed = False
        for raw in raw_segments:
            segment = _segment(raw, speaker)
            if segment and version["segments"].get(segment["id"]) != segment:
                version["segments"][segment["id"]] = segment
                changed = True
        return changed

    def lines(self, version_id) -> List[dict]:
        """A version's segments in the order they were said."""
        version = self._versions.get(str(version_id))
        if not version:
            return []
        return sorted(version["segments"].values(), key=lambda s: s["start"])

    def to_html(self, version_id=None) -> str:
        """The transcript of one version, for the panel."""
        version = self._versions.get(str(version_id)) if version_id else None
        if version is None:
            return (
                "<p style='color:#888'>No version in review. What is said "
                "while recording appears here for the version on screen.</p>"
            )
        parts = []
        speaker = None
        for line in self.lines(version_id):
            who = ""
            if line["speaker"] and line["speaker"] != speaker:
                who = f"<b>{escape(line['speaker'])}:</b> "
            speaker = line["speaker"]
            parts.append(f"<p>{who}{escape(line['text'])}</p>")
        if version["pending"]:
            parts.append(
                f"<p style='color:#888'><i>{escape(' '.join(version['pending']))}</i></p>"
            )
        if not parts:
            return "<p style='color:#888'>Nothing said about this version yet.</p>"
        return "".join(parts)
