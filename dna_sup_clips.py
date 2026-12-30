#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""The recording clips DNA holds for a playlist, by version.

DNA cuts each recording into a clip per visit to a version. The panel lists
the clips of the version on screen, so what Publish would send can be seen
first.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

from typing import Dict, List, Optional, Tuple

ClipKey = Tuple[str, str, int]  # recording id, version id, clip index


def duration_text(seconds) -> str:
    """A clip's length as m:ss, or h:mm:ss from an hour up."""
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return ""
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def clip_key(clip: dict) -> ClipKey:
    return (clip["recording_id"], clip["version_id"], clip["clip_index"])


def _count(number: int, noun: str = "clip") -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


class Clips:
    """What DNA last said it holds, and the thumbnails fetched so far."""

    def __init__(self) -> None:
        self._versions: Dict[str, List[dict]] = {}
        self._pictures: Dict[ClipKey, Optional[bytes]] = {}
        self.loaded = False
        self.problem = ""  # why the list could not be read, if it could not

    def clear(self) -> None:
        self.__init__()

    def set(self, versions: Dict[str, List[dict]]) -> None:
        self._versions = {str(v): list(clips) for v, clips in versions.items()}
        self.loaded = True
        self.problem = ""

    def failed(self, problem: str) -> None:
        self.problem = problem

    def of(self, version_id: Optional[str]) -> List[dict]:
        """A version's clips, oldest first."""
        return list(self._versions.get(str(version_id), [])) if version_id else []

    def waiting(self, version_id: Optional[str] = None) -> int:
        """How many clips are not published: of one version, or of them all."""
        versions = [str(version_id)] if version_id else list(self._versions)
        return sum(
            1
            for version in versions
            for clip in self._versions.get(version, [])
            if not clip["published"]
        )

    # Thumbnails. None marks one that was asked for and has not come, or
    # that DNA could not make, so it is not asked for again and again.

    def wants_picture(self, key: ClipKey) -> bool:
        return key not in self._pictures

    def asked_for_picture(self, key: ClipKey) -> None:
        self._pictures[key] = None

    def set_picture(self, key: ClipKey, data: Optional[bytes]) -> None:
        self._pictures[key] = data or None

    def picture(self, key: ClipKey) -> Optional[bytes]:
        return self._pictures.get(key)

    def summary(self, version_id: Optional[str]) -> str:
        """The line above the list: this version's clips, and what else waits."""
        if self.problem:
            return self.problem
        if not self.loaded:
            return "Asking DNA for the recordings..."
        elsewhere = self.waiting() - (self.waiting(version_id) if version_id else 0)
        more = (
            f" {_count(elsewhere, 'more clip')} to publish on other versions."
            if elsewhere
            else ""
        )
        if not version_id:
            if elsewhere:
                return (
                    f"{_count(elsewhere)} to publish in this review. Each shows "
                    "when its version is on screen."
                )
            return "No version in review. Clips show when their version is on screen."
        clips = self.of(version_id)
        if not clips:
            return "No recording of this version yet." + more
        waiting = self.waiting(version_id)
        published = len(clips) - waiting
        parts = []
        if waiting:
            parts.append(f"{waiting} to publish")
        if published:
            parts.append(f"{published} published")
        return f"{_count(len(clips))} of this version: {', '.join(parts)}." + more
