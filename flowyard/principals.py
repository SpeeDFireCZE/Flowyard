# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who asks: a signed-in user (or a user's own API key, which has exactly its owner's rights, R7)
or a service key, which belongs to the instance rather than to a person (R12).

flowyard.projects, flowyard.workflows and flowyard.roles take either of them wherever something is
read; every change is made by a User (keys only read, R11)."""
from __future__ import annotations

import dataclasses

from .models import User


@dataclasses.dataclass(frozen=True)
class KeyLimit:
    """What a key limited to a selection reads (design of the key selection, K2): the workflows of
    `projects` and the `workflows` themselves, and of the projects those and the workflows' homes.
    Always within the key's own rights. Both empty: nothing."""

    projects: frozenset[int]
    workflows: frozenset[int]


@dataclasses.dataclass(frozen=True)
class ServiceKeyViewer:
    """A service key asking: its id, its name (for the log), its scopes (API_SCOPES, or
    ALL_SCOPES for all of them) and its selection (None: not limited)."""

    key_id: int
    name: str
    scopes: frozenset[str]
    key_limit: KeyLimit | None = None


Viewer = User | ServiceKeyViewer


def user_id_of(viewer: Viewer) -> int | None:
    """The id of the user who asks; None for a service key, which is nobody's."""
    return viewer.id if isinstance(viewer, User) else None


def key_limit_of(viewer: object) -> KeyLimit | None:
    """The selection of the key a viewer asks with: a service key's own, or the one the request put
    on the owner of a personal key (web.base.PrincipalRequirement, on the User of the request's
    session only); None for a session and an unlimited key."""
    limit = getattr(viewer, "key_limit", None)
    return limit if isinstance(limit, KeyLimit) else None
