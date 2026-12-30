#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""The annotated frames of a review: a picture per frame drawn on, by version.

RV takes a picture of the viewer each time a drawing on a frame settles. The
latest picture of a frame replaces the one before. When notes are prepared
the pictures go to DNA as attachments of the version's draft note.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

import os
import re
import shutil
import tempfile
from typing import Dict, List, Optional, Tuple


def is_paint_change(property_name: str) -> bool:
    """Whether a changed RV property is a drawing being made or changed.

    Strokes and text live on paint nodes as ``<node>.pen:...`` and
    ``<node>.text:...``, listed per frame in ``<node>.frame:N.order``.
    """
    name = property_name or ""
    return "paint" in name and any(part in name for part in (".pen:", ".text:", ".frame:"))


def picture_name(version_name: str, frame: int) -> str:
    """The file name a frame's picture gets as a note attachment."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", version_name or "").strip("._") or "version"
    return f"{stem}_f{int(frame):04d}.png"


class Annotations:
    """Pictures of annotated frames, by version and frame."""

    def __init__(self, folder: Optional[str] = None) -> None:
        self._folder = folder  # made when the first picture is taken
        self._count = 0
        # version id -> {frame: {"path", "attachment_id"}}
        self._versions: Dict[str, Dict[int, dict]] = {}

    def clear(self) -> None:
        self._versions = {}
        if self._folder and os.path.isdir(self._folder):
            shutil.rmtree(self._folder, ignore_errors=True)
        self._folder = None

    def new_path(self, version_name: str, frame: int) -> str:
        """Where to write the next picture. Each gets a folder of its own, so
        a frame drawn on again is a new file under the same name."""
        if not self._folder:
            self._folder = tempfile.mkdtemp(prefix="dna_supervisor_")
        self._count += 1
        folder = os.path.join(self._folder, f"{self._count:06d}")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, picture_name(version_name, frame))

    def set(self, version_id, frame: int, path: str) -> Optional[str]:
        """Keep a frame's new picture. Returns the attachment id of the
        picture it replaces, if that one had been sent to DNA."""
        frames = self._versions.setdefault(str(version_id), {})
        old = frames.get(int(frame))
        frames[int(frame)] = {"path": path, "attachment_id": None}
        return self._discard(old)

    def remove(self, version_id, frame: int) -> Optional[str]:
        """Forget a frame (its drawing was undone). Returns its attachment id."""
        frames = self._versions.get(str(version_id), {})
        return self._discard(frames.pop(int(frame), None))

    @staticmethod
    def _discard(old: Optional[dict]) -> Optional[str]:
        if not old:
            return None
        try:
            os.remove(old["path"])
        except OSError:
            pass
        return old["attachment_id"]

    def pictures(self, version_id) -> List[Tuple[int, str]]:
        """A version's (frame, path), in frame order."""
        frames = self._versions.get(str(version_id), {})
        return [(frame, frames[frame]["path"]) for frame in sorted(frames)]

    def unsent(self, version_id) -> List[Tuple[int, str]]:
        """The pictures DNA does not have yet."""
        frames = self._versions.get(str(version_id), {})
        return [
            (frame, frames[frame]["path"])
            for frame in sorted(frames)
            if not frames[frame]["attachment_id"]
        ]

    def versions_with_unsent(self) -> List[str]:
        return [v for v in self._versions if self.unsent(v)]

    def sent(self, version_id, frame: int, path: str, attachment_id: str) -> bool:
        """DNA has a picture. False if the frame was drawn on again meanwhile,
        so what DNA has is no longer the frame's picture."""
        entry = self._versions.get(str(version_id), {}).get(int(frame))
        if not entry or entry["path"] != path:
            return False
        entry["attachment_id"] = attachment_id
        return True

    def attachment_ids(self, version_id) -> List[str]:
        frames = self._versions.get(str(version_id), {})
        return [
            frames[frame]["attachment_id"]
            for frame in sorted(frames)
            if frames[frame]["attachment_id"]
        ]
