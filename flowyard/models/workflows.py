# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflows, their saved versions and their tags.

Every save of a workflow is a new WorkflowVersion; the workflow points at the version each
environment runs (UAT and production, design 0.1 section 6.3). Deleting a workflow deletes its
versions and tag links in the database (ON DELETE CASCADE); a project that still has workflows
cannot be deleted."""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import JSON, Base, UTCDateTime, code_point_string, utcnow

if TYPE_CHECKING:
    from .projects import Project
    from .users import User

# The definition of a workflow without nodes (design 0.1 section 6.4). Copy it before
# changing anything in it (copy.deepcopy): it is shared.
EMPTY_DEFINITION: dict[str, Any] = {"engine_version": 1, "nodes": [], "edges": [], "settings": {}}

MAX_WORKFLOW_NAME = 200
# Checked by flowyard.workflows (the column is Text): one member must not make the lists of a
# team project heavy for everybody else.
MAX_WORKFLOW_DESCRIPTION = 2000
MAX_TAG_NAME = 50
# fold() can make a name longer (ß is ss, ligatures come apart), so the keys get more room.
MAX_WORKFLOW_NAME_KEY = 4 * MAX_WORKFLOW_NAME
MAX_TAG_NAME_KEY = 4 * MAX_TAG_NAME


class Tag(Base):
    """A tag; shared by the whole instance."""
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(code_point_string(MAX_TAG_NAME))
    # text_keys.fold(name): unique, so "Slack" and "slack" are one tag.
    name_key: Mapped[str] = mapped_column(code_point_string(MAX_TAG_NAME_KEY), unique=True)


class WorkflowTag(Base):
    __tablename__ = "workflow_tags"

    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True)


class Workflow(Base):
    __tablename__ = "workflows"
    __table_args__ = {"sqlite_autoincrement": True}  # a step calls it by number: never given again

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # No cascade: a project with workflows cannot be deleted.
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(code_point_string(MAX_WORKFLOW_NAME))
    name_key: Mapped[str] = mapped_column(code_point_string(MAX_WORKFLOW_NAME_KEY))  # text_keys.fold(name)
    description: Mapped[str] = mapped_column(Text, default="")
    # The versions UAT and production run; None = not deployed. A version one of them points at
    # cannot be deleted on its own (only with its workflow). use_alter: the two tables refer to
    # each other, so the constraint comes after both tables.
    uat_version_id: Mapped[int | None] = mapped_column(ForeignKey("workflow_versions.id", use_alter=True),
                                                       default=None)
    production_version_id: Mapped[int | None] = mapped_column(ForeignKey("workflow_versions.id", use_alter=True),
                                                              default=None)
    uat_active: Mapped[bool] = mapped_column(Boolean, default=False)
    production_active: Mapped[bool] = mapped_column(Boolean, default=False)
    # A person turned it off, and nobody on again since: a save leaves it off (an incident; review of plan 61, I4)
    uat_stopped: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    production_stopped: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Minutes a successful production run saves somebody (design of runs, B8): insights count the
    # time saved with the value as it is now. 0-1440.
    time_saved_minutes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Hours the files of its runs stay once a run ended (plan 90; runs/file_cleaning.py); 0: they go at once; None: as
    # long as the run
    files_kept_hours: Mapped[int | None] = mapped_column(Integer, default=None)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Set by flowyard.workflows on every change the overview shows, tag changes included
    # (which do not touch this row), so no onupdate here.
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # In the trash since then (design of the trash, T1): nobody sees it until it is restored.
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None, index=True)
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)

    tags: Mapped[list[Tag]] = relationship(secondary="workflow_tags", order_by=Tag.name_key)
    # What the overview and the API show of a workflow; flowyard.workflows loads them with it.
    # Read only: the id columns above are what is written (and the versions refer back to the
    # workflow, so the ORM must not order inserts by these).
    project: Mapped[Project] = relationship(viewonly=True)
    uat_version: Mapped[WorkflowVersion | None] = relationship(foreign_keys=[uat_version_id], viewonly=True)
    production_version: Mapped[WorkflowVersion | None] = relationship(foreign_keys=[production_version_id],
                                                                      viewonly=True)
    created_by_user: Mapped[User | None] = relationship(foreign_keys=[created_by], viewonly=True)
    updated_by_user: Mapped[User | None] = relationship(foreign_keys=[updated_by], viewonly=True)


MAX_VERSION_TITLE, MAX_VERSION_NOTE = 120, 2000


class WorkflowVersion(Base):
    __tablename__ = "workflow_versions"
    __table_args__ = (UniqueConstraint("workflow_id", "number", name="uq_workflow_versions_workflow_id_number"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)  # 1, 2, ... within the workflow
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)
    saved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    saved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class WorkflowVersionNote(Base):
    """A version's name and notes, given at its save (the owner, 7. 12.): a row of its own beside the version, none
    when none was given."""
    __tablename__ = "workflow_version_notes"

    version_id: Mapped[int] = mapped_column(ForeignKey("workflow_versions.id", ondelete="CASCADE"), primary_key=True)
    title: Mapped[str | None] = mapped_column(String(MAX_VERSION_TITLE), default=None)
    note: Mapped[str | None] = mapped_column(Text, default=None)


class WorkflowVersionStanding(Base):
    """The role a version's author had in the workflow's project when the account was deleted (plan 82: authors.py): a
    run of the version acts for the project in it. A row of its own beside the version, as its note; none while there
    is an author, for one deleted before plan 82, for a workflow moved since, or an author with no role there."""
    __tablename__ = "workflow_version_standings"

    version_id: Mapped[int] = mapped_column(ForeignKey("workflow_versions.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(10))


class WorkflowDraft(Base):
    """A person's unsaved changes of a workflow, kept by the editor (the owner, 7. 12.: leave a workflow without
    saving it to UAT or production); one for each person and workflow, gone with either, and with a save."""
    __tablename__ = "workflow_drafts"
    __table_args__ = (UniqueConstraint("workflow_id", "user_id", name="uq_workflow_drafts_workflow_id_user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    base_version: Mapped[int] = mapped_column(Integer)  # the version the changes were made on
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # which open page of the editor wrote it last, and the number that page gave it (workflow_drafts.Page)
    page: Mapped[str] = mapped_column(String(36), default="")
    revision: Mapped[int] = mapped_column(Integer, default=0)


class WorkflowMember(Base):
    """A user or a group (exactly one of them) granted one workflow with a role, on top of the
    role in its project, never instead of it (design of roles and workflow permissions, W3). Goes
    with its workflow, user or group (ON DELETE CASCADE)."""
    __tablename__ = "workflow_members"
    __table_args__ = (
        CheckConstraint("(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
                        name="user_or_group"),
        UniqueConstraint("workflow_id", "user_id", name="uq_workflow_members_workflow_id_user_id"),
        UniqueConstraint("workflow_id", "group_id", name="uq_workflow_members_workflow_id_group_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), default=None, index=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), default=None,
                                                 index=True)
    role: Mapped[str] = mapped_column(String(20))  # one of roles.ROLES
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    added_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


MAX_WEBHOOK_PATH = 200
# The steps an address starts, and the kind of the address: a form's stands beside a webhook's (plan 29), and Jira calls a
# webhook's (plan 70)
PATH_KINDS = {"webhookTrigger": "webhook", "formTrigger": "form", "jiraTrigger": "webhook"}


class PinnedStep(Base):
    """A step's pinned output (plan 53): the workflow's, for the editor's runs of it, kept across reloads; on the
    server, never in a browser's storage (a run's data stay off a shared computer). One per step; it goes with its
    workflow."""
    __tablename__ = "pinned_steps"
    __table_args__ = (UniqueConstraint("workflow_id", "node_id", name="uq_pinned_steps_workflow_id_node_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str] = mapped_column(String(64))
    outputs: Mapped[dict[str, Any]] = mapped_column(JSON)  # {output: [items]}
    pinned_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    pinned_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class WebhookPath(Base):
    """The path of a webhook step held by one workflow in one environment (design of the editor,
    E4; review of plan 09, I3): unique per environment, so two workflows never answer one address.
    Written when a version is saved to the environment; it stays while the workflow is in the trash
    (a restore gets it back) and goes with the workflow (ON DELETE CASCADE)."""
    __tablename__ = "webhook_paths"
    # a form's path beside a webhook's (plan 29): other addresses, so unique per kind
    __table_args__ = (UniqueConstraint("environment", "kind", "path", name="uq_webhook_paths_environment_kind_path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), index=True)
    environment: Mapped[str] = mapped_column(String(12))  # uat | production
    path: Mapped[str] = mapped_column(String(MAX_WEBHOOK_PATH))  # folded: no "/" at the ends, lower case
    node_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(12), default="webhook", server_default="webhook")  # webhook | form
