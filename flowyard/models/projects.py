# SPDX-License-Identifier: AGPL-3.0-or-later
"""Projects - every user's personal one and the team projects - and their members.

Every workflow belongs to exactly one project; who sees a project sees its workflows
(flowyard.projects decides who that is)."""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, UTCDateTime, code_point_string, utcnow

if TYPE_CHECKING:
    from .users import User

PROJECT_KINDS = ("personal", "team")
# A project's colour is any #rrggbb (flowyard.project_colors); the personal projects have this grey.
PERSONAL_COLOR = "#a39fad"
# Roles within a project, highest first; flowyard.roles ranks them and decides what each allows.
PROJECT_ROLES = ("owner", "editor", "runner", "viewer")

MAX_PROJECT_NAME = 100
MAX_PROJECT_DESCRIPTION = 500
# fold() can make a name longer (ß is ss, ligatures come apart), so the key gets more room.
MAX_PROJECT_NAME_KEY = 4 * MAX_PROJECT_NAME


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        # The two unique indexes below depend on the kind; a misspelt one would escape both.
        CheckConstraint("kind IN ('personal', 'team')", name="kind"),
        # Team names are unique by their folded key, so "Marketing" and "marketing" are one name.
        # Personal projects have no name of their own (name and key are empty).
        # Among the live ones: a name in the trash is free (design of the trash, T1).
        Index("uq_projects_team_name_key", "name_key", unique=True,
              sqlite_where=text("kind = 'team' AND deleted_at IS NULL"),
              postgresql_where=text("kind = 'team' AND deleted_at IS NULL")),
        Index("uq_projects_personal_owner_user_id", "owner_user_id", unique=True,
              sqlite_where=text("kind = 'personal'"), postgresql_where=text("kind = 'personal'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    # Personal: whose it is. Team: who founded it. A deleted user leaves NULL here, so the
    # workflows stay, and an account that later gets the same id (SQLite reuses the highest
    # id) does not get the project.
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    name: Mapped[str] = mapped_column(code_point_string(MAX_PROJECT_NAME), default="")
    name_key: Mapped[str] = mapped_column(code_point_string(MAX_PROJECT_NAME_KEY), default="")  # text_keys.fold(name)
    color: Mapped[str] = mapped_column(String(20), default=PERSONAL_COLOR)  # #rrggbb
    description: Mapped[str] = mapped_column(String(MAX_PROJECT_DESCRIPTION), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # In the trash since then (design of the trash, T1): nobody sees it until it is restored.
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None, index=True)
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)

    # Whose name a personal project is labelled with ("Personal: {name}"). Read only: the
    # column is what is written. flowyard.projects loads it with the project.
    owner: Mapped[User | None] = relationship(foreign_keys=[owner_user_id], viewonly=True)


class ProjectMember(Base):
    """A user or a group (exactly one of them) in a project, with a role. Goes with its project,
    user or group (ON DELETE CASCADE)."""
    __tablename__ = "project_members"
    __table_args__ = (
        CheckConstraint("(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
                        name="user_or_group"),
        UniqueConstraint("project_id", "user_id", name="uq_project_members_project_id_user_id"),
        UniqueConstraint("project_id", "group_id", name="uq_project_members_project_id_group_id"),
    )

    # Rows are locked in the order (project_id, id) when the last owner is at stake (R14).
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), default=None, index=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), default=None,
                                                 index=True)
    role: Mapped[str] = mapped_column(String(20))  # one of PROJECT_ROLES
    added_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ProjectVariable(Base):
    """A value shared by the workflows of a project (plan 36; the owner, 4. 12.): its production value and, for UAT,
    the same or its own; never secret (credentials hold those). `comment`: its origin and purpose; who made it (a
    person, or the author of the workflow whose step made it, `created_by_workflow`) and who changed it last.
    `name_key`: its name in lower case, unique in the project."""
    __tablename__ = "project_variables"
    __table_args__ = (UniqueConstraint("project_id", "name_key", name="uq_project_variables_project_id_name_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    name_key: Mapped[str] = mapped_column(String(64))
    type: Mapped[str] = mapped_column(String(12))  # text | number | boolean | json
    production: Mapped[Any] = mapped_column(JSON, nullable=True)
    uat: Mapped[Any] = mapped_column(JSON, nullable=True, default=None)
    uat_same: Mapped[bool] = mapped_column(Boolean, default=True)
    comment: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    created_by_workflow: Mapped[int | None] = mapped_column(ForeignKey("workflows.id", ondelete="SET NULL"),
                                                            default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
