#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""The draft notes of a review, by version, for the DNA panel.

A draft note lives in DNA, one per person, playlist and version. This keeps
what the panel shows of them: the text, whether DNA has it, and what is
going on (being written, being saved, failed).

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

from typing import Dict, Iterable, List, Mapping, Optional

# States of a note.
WRITING = "writing"  # DNA is writing it from the transcript
ATTACHING = "attaching"  # its annotated frames are on their way to DNA
SAVING = "saving"  # an edit is on its way to DNA
SAVED = "saved"
PUBLISHING = "publishing"
PUBLISHED = "published"  # in production tracking, and not changed since
FAILED = "failed"  # see ``problem``


class Notes:
    """Draft notes by version, in the order the versions were reviewed."""

    def __init__(self) -> None:
        self._notes: Dict[str, dict] = {}

    def clear(self) -> None:
        self._notes = {}

    def _note(self, version_id) -> dict:
        return self._notes.setdefault(
            str(version_id),
            {
                "version_id": str(version_id),
                "name": None,
                "content": "",
                "state": "",
                "problem": "",
                "published": False,
                "reviewed": False,
                # (frame, path) of the annotated frames taken in RV.
                "pictures": [],
                # Attachments the draft already had in DNA, from elsewhere.
                "other_attachments": [],
            },
        )

    def get(self, version_id) -> Optional[dict]:
        return self._notes.get(str(version_id))

    def mark_reviewed(self, version_id, name: Optional[str]) -> None:
        """A version came into review here: it may get a note."""
        note = self._note(version_id)
        note["reviewed"] = True
        note["name"] = name or note["name"]

    def load_drafts(self, drafts: Iterable, email: str, names: Mapping[str, str]) -> None:
        """Take a playlist's drafts from DNA, keeping this person's own.

        A note being written or saved here is left alone: what is here is
        newer than what DNA sent.
        """
        for draft in drafts or []:
            if not isinstance(draft, Mapping):
                continue
            if str(draft.get("user_email") or "").lower() != email.lower():
                continue
            version_id = draft.get("version_id")
            if version_id in (None, "") or str(version_id).startswith("-"):
                continue  # the playlist's own scratch note
            note = self._note(version_id)
            note["name"] = note["name"] or names.get(str(version_id))
            note["published"] = bool(draft.get("published"))
            attachments = draft.get("attachment_ids")
            if isinstance(attachments, list):
                note["other_attachments"] = [str(a) for a in attachments]
            if note["state"] in (WRITING, ATTACHING, SAVING, PUBLISHING):
                continue
            note["content"] = str(draft.get("content") or "")
            note["state"] = SAVED if note["content"] else ""

    def set_state(self, version_id, state: str, problem: str = "") -> None:
        note = self._note(version_id)
        note["state"], note["problem"] = state, problem

    def set_content(self, version_id, content: str, state: str = SAVED) -> None:
        note = self._note(version_id)
        note["content"] = content or ""
        note["state"], note["problem"] = state, ""

    def set_pictures(self, version_id, pictures) -> None:
        self._note(version_id)["pictures"] = list(pictures)

    def to_write(self, has_transcript) -> List[dict]:
        """The notes DNA can write: reviewed here, with a transcript
        (``has_transcript(version_id)``), and with no text yet. A note that
        has text is never written over: empty it to have it written again."""
        return [
            note
            for note in self._notes.values()
            if note["reviewed"]
            and not note["published"]
            and not note["content"].strip()
            and note["state"] not in (WRITING, ATTACHING, PUBLISHING)
            and has_transcript(note["version_id"])
        ]

    def shown_or_reviewed(self) -> List[dict]:
        """Every note that is not published, in review order."""
        return [note for note in self._notes.values() if not note["published"]]

    def shown(self) -> List[dict]:
        """The notes the panel lists: with text, with annotated frames, or
        with something going on."""
        return [
            note
            for note in self._notes.values()
            if not note["published"]
            and (note["content"] or note["state"] or note["pictures"])
        ]

    def writing(self) -> int:
        """How many notes are being prepared."""
        return sum(
            1 for note in self._notes.values() if note["state"] in (WRITING, ATTACHING)
        )


def placeholder_text(note: Mapping, has_transcript: bool = False) -> str:
    """What an empty note box says, so it is never just blank."""
    state = note.get("state")
    if state == WRITING:
        return "Still generating: DNA is writing this note..."
    if state == ATTACHING:
        return "Adding the annotated frames to this note..."
    if state == PUBLISHING:
        return "Publishing..."
    if state == FAILED:
        return "DNA could not write this note. Type one here, or choose Generate Notes to try again."
    if has_transcript:
        return (
            "No note yet. DNA writes one when you move to another version or "
            "stop recording, or now with Generate Notes. You can also type "
            "one here."
        )
    return (
        "No note yet, and nothing said over this version to write one from. "
        "Type a note here."
    )


def status_text(note: Mapping) -> str:
    """The small line under a note in the panel."""
    state = note.get("state")
    if state == WRITING:
        return "DNA is writing this note..."
    if state == ATTACHING:
        return "Adding the annotated frames..."
    if state == SAVING:
        return "Saving..."
    if state == PUBLISHING:
        return "Publishing..."
    if state == PUBLISHED:
        return "Published. Edit it and publish again to update it."
    if state == SAVED:
        return "Saved in DNA as a draft"
    if state == FAILED:
        return note.get("problem") or "Something went wrong."
    return ""
