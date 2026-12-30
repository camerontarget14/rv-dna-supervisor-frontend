#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""What RV's production tracking integration says is open.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

from dataclasses import dataclass
from typing import Dict, Optional, Sequence

# Sent by Screening Room as the user opens and browses things.
SG_CONTEXT_EVENT = "sg-version-context-changed"


@dataclass(frozen=True)
class SgContext:
    """What Screening Room says the user is browsing."""

    entity_id: str
    entity_type: str
    name: str
    project_id: str

    @property
    def is_playlist(self) -> bool:
        return self.entity_type == "Playlist"

    @property
    def display_name(self) -> str:
        return self.name or self.entity_id


def parse_sg_context(contents: str) -> Optional[SgContext]:
    """Parse the contents of an ``sg-version-context-changed`` event.

    The format is ``id|type|name|project_id|valid``; a cleared context is
    ``-1||||``. Returns None for a cleared, invalid or malformed context.
    """
    parts = (contents or "").split("|")
    if len(parts) < 5:
        return None
    # The name may itself contain "|": id and type lead, project and flag trail.
    entity_id, entity_type = parts[0].strip(), parts[1].strip()
    project_id, valid = parts[-2].strip(), parts[-1].strip()
    name = "|".join(parts[2:-2])
    if not entity_id.isdigit() or not entity_type or valid != "valid":
        return None
    return SgContext(entity_id, entity_type, name, project_id)


def parse_tracking_info(info: Optional[Sequence[str]], status: Optional[str]) -> Dict[str, str]:
    """A source's production tracking fields, as a dict.

    The integration stores them on the source as ``tracking.info``, a flat
    list of key, value, key, value..., and says whether they are complete in
    ``tracking.infoStatus``. Empty unless the status is "good". The version's
    id is under ``id`` and its code under ``name``.
    """
    if (status or "").strip() != "good" or not info:
        return {}
    values = [str(v) for v in info]
    return dict(zip(values[0::2], values[1::2]))


def _toolkit_user():
    import sgtk  # only in an RV with the ShotGrid toolkit integration

    return sgtk.get_authenticated_user()


def shotgrid_user_email(get_user=_toolkit_user) -> Optional[str]:
    """The email of the person logged in to ShotGrid in this RV, or None.

    None when RV has no ShotGrid toolkit, nobody is logged in, or ShotGrid
    could not be asked. Never raises: the caller falls back to asking.
    """
    try:
        user = get_user()
        if user is None:
            return None
        login = str(getattr(user, "login", "") or "").strip()
        email = ""
        if login:
            person = user.create_sg_connection().find_one(
                "HumanUser", [["login", "is", login]], ["email"]
            )
            email = str((person or {}).get("email") or "").strip()
    except Exception as e:  # the toolkit raises its own types, and may be absent
        print(f"dna_supervisor: no ShotGrid user from RV: {e!r}", flush=True)
        return None
    # A site whose logins are email addresses, when the person has no email set.
    return email or (login if "@" in login else None)
