# SPDX-License-Identifier: AGPL-3.0-or-later
"""Groups of users. A group can be a member of a project (models.projects.ProjectMember), so its
users get the group's role there, and a group decides whether its users may have API keys of
their own (design of users and API keys, R4 and R8)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, UTCDateTime, code_point_string, utcnow

MAX_GROUP_NAME = 100
MAX_GROUP_DESCRIPTION = 500
# fold() can make a name longer (ß is ss, ligatures come apart), so the key gets more room.
MAX_GROUP_NAME_KEY = 4 * MAX_GROUP_NAME
MAX_MEMBERSHIP_SOURCE = 40
MANUAL_MEMBERSHIP = "manual"


class Group(Base):
    __tablename__ = "groups"
    __table_args__ = {"sqlite_autoincrement": True}  # a step names it by number: never given again

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(code_point_string(MAX_GROUP_NAME))
    # text_keys.fold(name): unique, so "Support" and "support" are one group.
    name_key: Mapped[str] = mapped_column(code_point_string(MAX_GROUP_NAME_KEY), unique=True)
    description: Mapped[str] = mapped_column(String(MAX_GROUP_DESCRIPTION), default="")
    may_have_api_keys: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class GroupMember(Base):
    """A user in a group; goes with either of them (ON DELETE CASCADE)."""
    __tablename__ = "group_members"

    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    # Who made the membership: MANUAL_MEMBERSHIP (somebody who manages the group), "ldap" or "oidc:<provider id>"
    # (the sync at sign-in, which takes away again only what a source gave).
    source: Mapped[str] = mapped_column(String(MAX_MEMBERSHIP_SOURCE), default=MANUAL_MEMBERSHIP,
                                        server_default=MANUAL_MEMBERSHIP)
    # A group admin (plan 28d; the owner, 3. 12.): adds and removes people in this group; marked by an instance admin,
    # never by the directory's sync.
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
