#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""Calls to the DNA backend for the DNA Supervisor RV package.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Dict, List, Optional
from urllib.parse import quote

from dna_sup_auth import DnaEntityRef

TIMEOUT_S = 10.0
# Writing a note is a call to a language model, which takes its time.
WRITE_TIMEOUT_S = 180.0
# Publishing uploads files to production tracking before it answers.
PUBLISH_TIMEOUT_S = 1800.0


class ApiError(Exception):
    """A failed call. ``status`` is None when the backend was not reached."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


def send_json(
    method: str,
    api_base_url: str,
    path: str,
    email: str,
    body=None,
    opener=None,
    timeout: float = TIMEOUT_S,
):
    """Call ``path`` as ``email`` and return the decoded JSON answer."""
    url = api_base_url + path
    headers = {"Authorization": f"Bearer {email}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with (opener or urllib.request.urlopen)(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ApiError(_detail(e) or f"DNA answered {e.code}", e.code) from e
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ApiError(f"Could not reach DNA at {api_base_url} ({reason})") from e
    except ValueError as e:
        raise ApiError(f"{url} did not answer with JSON. Is this the DNA backend?") from e


def get_json(api_base_url: str, path: str, email: str, opener=None):
    return send_json("GET", api_base_url, path, email, opener=opener)


def _detail(error: urllib.error.HTTPError) -> str:
    try:
        detail = json.loads(error.read().decode("utf-8")).get("detail")
    except (ValueError, AttributeError, OSError):
        return ""
    return detail if isinstance(detail, str) else ""


def list_projects(api_base_url: str, email: str, opener=None) -> List[DnaEntityRef]:
    """The shows ``email`` can see. An email DNA does not know raises a 404."""
    path = f"/projects/user/{quote(email, safe='')}"
    return _refs(get_json(api_base_url, path, email, opener), "name")


def _refs(raw, name_key: str) -> List[DnaEntityRef]:
    if not isinstance(raw, list):
        raise _not_understood()
    refs = []
    for item in raw:
        if isinstance(item, dict) and item.get("id") not in (None, ""):
            name = item.get(name_key)
            refs.append(DnaEntityRef(id=str(item["id"]), name=str(name) if name else None))
    return refs


def _not_understood() -> ApiError:
    return ApiError("DNA sent an answer this package does not understand")


def ensure_session(
    api_base_url: str, email: str, project_id: str, playlist_id: str, opener=None
) -> str:
    """The id of the playlist's own DNA session, which DNA makes if need be.

    In-review, the transcript and recordings all hang off this session.
    """
    raw = send_json(
        "POST",
        api_base_url,
        "/sessions/ensure-for-playlist",
        email,
        {"project_id": str(project_id), "playlist_id": str(playlist_id)},
        opener,
    )
    session_id = raw.get("_id") or raw.get("id") if isinstance(raw, dict) else None
    if not session_id:
        raise _not_understood()
    return str(session_id)


def playlist_versions(
    api_base_url: str, email: str, playlist_id: str, opener=None
) -> Dict[str, str]:
    """The versions on a playlist: id -> name (the id again when unnamed)."""
    path = f"/playlists/{quote(str(playlist_id), safe='')}/versions"
    raw = get_json(api_base_url, path, email, opener)
    if not isinstance(raw, list):
        raise _not_understood()
    return {
        str(v["id"]): str(v.get("name") or v["id"])
        for v in raw
        if isinstance(v, dict) and v.get("id") not in (None, "")
    }


def set_in_review(
    api_base_url: str,
    email: str,
    session_id: str,
    playlist_id: str,
    version_id: str,
    occurred_at: Optional[str] = None,
    opener=None,
) -> None:
    """Tell DNA which version is on screen.

    DNA answers 409 while the in-review version is pinned. ``occurred_at`` is
    when the version came on screen (UTC ISO 8601), for DNA to place the
    change by RV's clock rather than by when the request arrived.
    """
    body = {
        "in_review_playlist_id": str(playlist_id),
        "in_review_version_id": str(version_id),
    }
    if occurred_at:
        body["occurred_at"] = occurred_at
    path = f"/sessions/{quote(str(session_id), safe='')}/in-review"
    send_json("PUT", api_base_url, path, email, body, opener)


def version_segments(
    api_base_url: str, email: str, playlist_id: str, version_id: str, opener=None
) -> list:
    """The transcript DNA has stored for a version on a playlist."""
    path = (
        f"/transcription/segments/{quote(str(playlist_id), safe='')}"
        f"/{quote(str(version_id), safe='')}"
    )
    raw = get_json(api_base_url, path, email, opener)
    if not isinstance(raw, list):
        raise _not_understood()
    return raw


def _draft_path(playlist_id, version_id, email) -> str:
    return (
        f"/playlists/{quote(str(playlist_id), safe='')}"
        f"/versions/{quote(str(version_id), safe='')}"
        f"/draft-notes/{quote(email, safe='')}"
    )


def playlist_drafts(api_base_url: str, email: str, playlist_id: str, opener=None) -> list:
    """Every person's draft notes on a playlist."""
    path = f"/playlists/{quote(str(playlist_id), safe='')}/draft-notes"
    raw = get_json(api_base_url, path, email, opener)
    if not isinstance(raw, list):
        raise _not_understood()
    return raw


def write_note(
    api_base_url: str, email: str, playlist_id: str, version_id: str, opener=None
) -> str:
    """Have DNA write a note for a version from its transcript.

    DNA starts from the person's current draft, if there is one. Nothing is
    saved: the text comes back to be reviewed.
    """
    raw = send_json(
        "POST",
        api_base_url,
        "/generate-note",
        email,
        {"playlist_id": str(playlist_id), "version_id": str(version_id), "user_email": email},
        opener,
        timeout=WRITE_TIMEOUT_S,
    )
    suggestion = raw.get("suggestion") if isinstance(raw, dict) else None
    if not isinstance(suggestion, str):
        raise _not_understood()
    return suggestion.strip()


def save_draft(
    api_base_url: str,
    email: str,
    playlist_id: str,
    version_id: str,
    content: Optional[str] = None,
    edited: Optional[bool] = None,
    attachment_ids: Optional[List[str]] = None,
    opener=None,
) -> None:
    """Save the person's draft note for a version; only what is given changes.

    ``edited`` says a person, not DNA, last changed the text.
    ``attachment_ids`` replaces the note's list of attachments.
    """
    body = {}
    if content is not None:
        body["content"] = content
    if edited is not None:
        body["edited"] = edited
    if attachment_ids is not None:
        body["attachment_ids"] = list(attachment_ids)
    send_json(
        "PUT",
        api_base_url,
        _draft_path(playlist_id, version_id, email),
        email,
        body,
        opener,
    )


def upload_attachment(api_base_url: str, email: str, path: str, opener=None) -> str:
    """Hand DNA a file to attach to a note. Returns the attachment's id.

    DNA holds the file until a note that lists the id is published.
    """
    boundary = uuid.uuid4().hex
    filename = os.path.basename(path).replace('"', "")
    with open(path, "rb") as handle:
        data = handle.read()
    body = (
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode("utf-8")
        + data
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    request = urllib.request.Request(
        api_base_url + "/api/attachments",
        data=body,
        headers={
            "Authorization": f"Bearer {email}",
            "Accept": "application/json",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with (opener or urllib.request.urlopen)(request, timeout=WRITE_TIMEOUT_S) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ApiError(_detail(e) or f"DNA answered {e.code}", e.code) from e
    except (urllib.error.URLError, OSError) as e:
        raise ApiError(f"Could not reach DNA at {api_base_url} ({getattr(e, 'reason', e)})") from e
    except ValueError as e:
        raise _not_understood() from e
    attachment_id = raw.get("id") if isinstance(raw, dict) else None
    if not attachment_id:
        raise _not_understood()
    return str(attachment_id)


def delete_attachment(api_base_url: str, email: str, attachment_id: str, opener=None) -> None:
    """Have DNA drop a file it was holding for a note."""
    path = f"/api/attachments/{quote(str(attachment_id), safe='')}"
    send_json("DELETE", api_base_url, path, email, opener=opener)


def _playlist_post(api_base_url, email, playlist_id, what, body, opener):
    path = f"/playlists/{quote(str(playlist_id), safe='')}/{what}"
    raw = send_json(
        "POST", api_base_url, path, email, body, opener, timeout=PUBLISH_TIMEOUT_S
    )
    if not isinstance(raw, dict):
        raise _not_understood()
    return raw


def publish_note(
    api_base_url: str, email: str, playlist_id: str, version_id: str, opener=None
) -> dict:
    """Publish the person's draft note for a version to production tracking.

    Returns DNA's counts (``published_count``, ``republished_count``,
    ``skipped_count``, ``failed_count``): a note DNA could not publish is
    counted in ``failed_count``, not raised. No version status is changed.
    """
    return _playlist_post(
        api_base_url,
        email,
        playlist_id,
        "publish-notes",
        {
            "user_email": email,
            "targets": [{"user_email": email, "version_id": str(version_id)}],
            "status_version_ids": [],
        },
        opener,
    )


def publish_transcript(
    api_base_url: str, email: str, playlist_id: str, version_id: str, opener=None
) -> dict:
    """Publish a version's transcript. ``outcome`` is created, updated or
    skipped. DNA answers 404 when transcript publishing is switched off and
    422 when there is nothing to publish."""
    return _playlist_post(
        api_base_url, email, playlist_id, "publish-transcript",
        {"version_id": str(version_id)}, opener,
    )


def publish_recording(
    api_base_url: str, email: str, playlist_id: str, version_id: str, opener=None
) -> dict:
    """Publish a version's recording clips. ``published_count`` clips were
    sent. DNA answers 422 when the version has no clips."""
    return _playlist_post(
        api_base_url, email, playlist_id, "publish-recording",
        {"version_id": str(version_id)}, opener,
    )


def playlist_clips(
    api_base_url: str, email: str, playlist_id: str, opener=None
) -> Dict[str, List[dict]]:
    """The recording clips DNA holds for a playlist, by version, oldest first.

    Each clip is ``recording_id``, ``version_id``, ``clip_index``, ``name``,
    ``duration`` in seconds and ``published``.
    """
    path = f"/playlists/{quote(str(playlist_id), safe='')}/recordings"
    raw = get_json(api_base_url, path, email, opener)
    if not isinstance(raw, list):
        raise _not_understood()
    versions: Dict[str, List[dict]] = {}
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("version_id") in (None, ""):
            continue
        version_id = str(entry["version_id"])
        clips = entry.get("clips")
        for clip in clips if isinstance(clips, list) else []:
            if not isinstance(clip, dict):
                continue
            try:
                index = int(clip.get("clip_index") or 0)
            except (TypeError, ValueError):
                index = 0
            versions.setdefault(version_id, []).append(
                {
                    "recording_id": str(clip.get("recording_id") or ""),
                    "version_id": version_id,
                    "clip_index": index,
                    "name": str(clip.get("name") or ""),
                    "duration": clip.get("duration"),
                    "published": bool(clip.get("published")),
                }
            )
    return versions


def unpublished_clips(
    api_base_url: str, email: str, playlist_id: str, opener=None
) -> Dict[str, int]:
    """How many recording clips of each version are not published yet."""
    counts: Dict[str, int] = {}
    for version_id, clips in playlist_clips(
        api_base_url, email, playlist_id, opener
    ).items():
        waiting = sum(1 for clip in clips if not clip["published"])
        if waiting:
            counts[version_id] = waiting
    return counts


def clip_thumbnail(
    api_base_url: str,
    email: str,
    recording_id: str,
    version_id: str,
    clip_index: int,
    opener=None,
) -> bytes:
    """A JPEG of the middle frame of a clip, as DNA makes it."""
    url = (
        f"{api_base_url}/recordings/{quote(str(recording_id), safe='')}/clips/"
        f"{quote(str(version_id), safe='')}/{int(clip_index)}/thumbnail"
    )
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {email}"}, method="GET"
    )
    try:
        with (opener or urllib.request.urlopen)(request, timeout=TIMEOUT_S) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        raise ApiError(_detail(e) or f"DNA answered {e.code}", e.code) from e
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ApiError(f"Could not reach DNA at {api_base_url} ({reason})") from e
