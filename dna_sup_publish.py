#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""Publishing a review to production tracking: what there is to publish,
publishing one version, and saying how it went.

For a version, in this order: its transcript, its recording clips (DNA links
them from the transcript's row), then its note (DNA links it to that row
too). Each is optional and each can fail on its own.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

from typing import Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from dna_sup_api import (
    ApiError,
    publish_note,
    publish_recording,
    publish_transcript,
    save_draft,
    upload_attachment,
)

NOTE, TRANSCRIPT, RECORDING = "Note", "Transcript", "Recording"


def publish_rows(
    notes: Iterable[Mapping],
    names: Mapping[str, str],
    has_transcript: Callable[[str], bool],
    clips: Mapping[str, int],
    busy_states: Tuple[str, ...] = (),
    published_state: Optional[str] = None,
) -> List[dict]:
    """What can be published, a row per version, in review order.

    ``notes`` are the review's notes; ``clips`` is how many unpublished clips
    each version has. A row says whether the version has a note (text or
    annotated frames, not being prepared, changed since it was published), a
    transcript, and clips. Versions with nothing are left out.
    """
    rows = []
    seen = set()
    for note in notes:
        version_id = note["version_id"]
        seen.add(version_id)
        has_note = (
            bool(note["content"].strip() or note["pictures"])
            and note["state"] not in busy_states
            and note["state"] != published_state
            and not note["published"]
        )
        row = {
            "version_id": version_id,
            "name": note["name"] or names.get(version_id) or f"Version {version_id}",
            "note": has_note,
            "transcript": bool(note["reviewed"] and has_transcript(version_id)),
            "clips": int(clips.get(version_id, 0)),
        }
        if row["note"] or row["transcript"] or row["clips"]:
            rows.append(row)
    for version_id, count in clips.items():
        if version_id not in seen and count:
            rows.append(
                {
                    "version_id": version_id,
                    "name": names.get(version_id) or f"Version {version_id}",
                    "note": False,
                    "transcript": False,
                    "clips": int(count),
                }
            )
    return rows


def _problem(error: Exception, what: str) -> str:
    status = getattr(error, "status", None)
    if status == 404 and what == TRANSCRIPT:
        return "transcript publishing is switched off on this DNA server"
    if status == 404 and what == RECORDING:
        return "recording is not available on this DNA server"
    return str(error) or "it failed"


def publish_version(
    api_base_url: str,
    email: str,
    playlist_id: str,
    version_id: str,
    note: bool,
    transcript: bool,
    recording: bool,
    unsent_pictures: Iterable[Tuple[int, str]] = (),
    kept_attachments: Iterable[str] = (),
) -> dict:
    """Publish what was ticked for one version. Never raises.

    Returns ``{"steps": [(what, ok, text)], "sent": [(frame, path,
    attachment_id)]}``: how each part went, and the annotated frames that
    were handed to DNA on the way.
    """
    steps: List[Tuple[str, bool, str]] = []
    sent: List[Tuple[int, str, str]] = []

    if transcript:
        try:
            outcome = publish_transcript(api_base_url, email, playlist_id, version_id)
            unchanged = outcome.get("outcome") == "skipped"
            steps.append((TRANSCRIPT, True, "unchanged" if unchanged else "published"))
        except ApiError as e:
            steps.append((TRANSCRIPT, False, _problem(e, TRANSCRIPT)))

    if recording:
        try:
            outcome = publish_recording(api_base_url, email, playlist_id, version_id)
            count = int(outcome.get("published_count") or 0)
            text = "1 clip published" if count == 1 else f"{count} clips published"
            steps.append((RECORDING, True, text if count else "already published"))
        except ApiError as e:
            steps.append((RECORDING, False, _problem(e, RECORDING)))

    if note:
        try:
            for frame, path in unsent_pictures:
                sent.append((frame, path, upload_attachment(api_base_url, email, path)))
            if sent:
                save_draft(
                    api_base_url,
                    email,
                    playlist_id,
                    version_id,
                    attachment_ids=list(kept_attachments) + [a for _, _, a in sent],
                )
            counts = publish_note(api_base_url, email, playlist_id, version_id)
            if int(counts.get("failed_count") or 0):
                steps.append(
                    (NOTE, False, "DNA could not publish it (the DNA server's log says why)")
                )
            elif int(counts.get("published_count") or 0) or int(
                counts.get("republished_count") or 0
            ):
                steps.append((NOTE, True, "published"))
            elif int(counts.get("skipped_count") or 0):
                steps.append((NOTE, True, "unchanged"))
            else:
                steps.append((NOTE, False, "DNA found no draft note to publish"))
        except ApiError as e:
            steps.append((NOTE, False, _problem(e, NOTE)))

    return {"steps": steps, "sent": sent}


def note_published(result: Mapping) -> bool:
    return any(what == NOTE and ok for what, ok, _ in result.get("steps", []))


def summarize(results: Iterable[Tuple[str, Mapping]]) -> Tuple[bool, str]:
    """(all went well, a line per version) for (version name, result) pairs."""
    lines = []
    all_ok = True
    for name, result in results:
        parts = []
        for what, ok, text in result.get("steps", []):
            all_ok = all_ok and ok
            parts.append(f"{what} {text}" if ok else f"{what} NOT published: {text}")
        lines.append(f"{name}: " + "; ".join(parts) if parts else f"{name}: nothing to do")
    return all_ok, "\n".join(lines)
