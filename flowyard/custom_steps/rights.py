# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may make and who may install custom steps (plan 60; the owner, 7. 12.: making may open to members, not only
admins, later). Every route of the section asks here, none checks a role itself: opening making to
members later is a change of `may_make` alone. Installing stays apart: an installed step appears to everybody."""
from __future__ import annotations

from typing import Any

from ..models import ADMIN_ROLES, User
from ..roles import is_active_admin


def may_make_role(role: str | None) -> bool:
    """Whether an instance role makes custom steps (the side panel's menu asks this): an admin, for now."""
    return role in ADMIN_ROLES


def may_make(user: Any) -> bool:
    """The section Custom steps, drafts and Try: an instance's admin, for now (may_make_role)."""
    return isinstance(user, User) and not user.disabled and may_make_role(user.instance_role)


def may_install(user: Any) -> bool:
    """Import, Install and Delete of an installed step (it appears to everybody): an instance's admin."""
    return is_active_admin(user)


def sees_all_drafts(user: Any) -> bool:
    """An admin sees every draft; anybody else their own."""
    return is_active_admin(user)
