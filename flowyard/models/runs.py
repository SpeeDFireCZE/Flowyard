# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs of workflows (design of runs, B1, B12): a run with the copy of the definition it ran,
the record of each of its steps, and the files its items carried.

A run, its steps and its files go with their workflow (ON DELETE CASCADE); the files on disk go
with them through flowyard.files. Messages (a run's or a step's error) are translation keys with
their values, read in the reader's language."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (BigInteger, Boolean, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint,
                        false)
from sqlalchemy.orm import Mapped, mapped_column

from .base import JSON, Base, UTCDateTime, utcnow

MAX_NODE_ID = 64
MAX_FILE_NAME = 255


class Execution(Base):
    __tablename__ = "executions"
    # AUTOINCREMENT on SQLite: an id is never given again, so a new run never takes the folder of the
    # files of one deleted (review of plan 12, M8; PostgreSQL's sequence never does anyway).
    __table_args__ = (Index("ix_executions_workflow_id_queued_at", "workflow_id", "queued_at"),
                      Index("ix_executions_status_lease_until", "status", "lease_until"),
                      # deleting a run finds the runs of On error it started (review of plan 13, I4)
                      Index("ix_executions_error_of_execution_id", "error_of_execution_id"),
                      Index("ix_executions_parent_execution_id", "parent_execution_id"),
                      {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"))
    environment: Mapped[str] = mapped_column(String(12))  # uat | production
    trigger_type: Mapped[str] = mapped_column(String(64))  # the type of the step it started with
    start_node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    version_number: Mapped[int | None] = mapped_column(Integer, default=None)  # None: the editor's content
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)  # the copy it ran
    start_items: Mapped[list[Any]] = mapped_column(JSON)  # what the start step gives on (a webhook's call, ...)
    triggered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    # queued | running | waiting (for an answer; plan 35) | success | error | canceled
    status: Mapped[str] = mapped_column(String(12), default="queued")
    queued_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger, default=None)
    error_message: Mapped[str | None] = mapped_column(Text, default=None)  # a translation key
    error_values: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    error_node_id: Mapped[str | None] = mapped_column(String(MAX_NODE_ID), default=None)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    worker_id: Mapped[str | None] = mapped_column(String(64), default=None)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    # The failed run a run of a workflow On error was started for (plan 13).
    error_of_execution_id: Mapped[int | None] = mapped_column(ForeignKey("executions.id", ondelete="SET NULL"),
                                                              default=None)
    # The answer of its first Respond to webhook, for the call that waits for it (plan 18): {code,
    # headers: [[name, value]], kind: json | text | empty, body}.
    response: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None, deferred=True)
    # A run to a step (plan 19): the step it stops after, and the data of the steps taken from the last
    # run instead of running ({step: {input, outputs}}).
    stop_at: Mapped[str | None] = mapped_column(String(MAX_NODE_ID), default=None)
    reused: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None, deferred=True)
    # a run to a step (plan 26): one per workflow and person, listed and counted nowhere among the runs
    debug: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    stop_before: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # without stop_at
    # the run whose Run a workflow started this one (plan 20)
    parent_execution_id: Mapped[int | None] = mapped_column(ForeignKey("executions.id", ondelete="SET NULL"),
                                                            default=None)
    # how many runs called it, one after the other (kept here: the upkeep may delete its parents)
    call_depth: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # A run that waited (plan 35): the time it worked before its last wake, and when it was last taken.
    worked_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    resumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)


class ExecutionStep(Base):
    """One step of a run as it ran: what came in and what went out (the items that fit the store's
    cap, with the exact counts), how long it took, and its error."""
    __tablename__ = "execution_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    execution_id: Mapped[int] = mapped_column(ForeignKey("executions.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)  # 0, 1, ... in the order the steps ran
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    node_name: Mapped[str] = mapped_column(Text)
    node_type: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12))  # success | error | skipped
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime] = mapped_column(UTCDateTime)
    duration_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    input: Mapped[list[Any]] = mapped_column(JSON)
    input_count: Mapped[int] = mapped_column(BigInteger, default=0)
    input_shown: Mapped[int] = mapped_column(BigInteger, default=0)
    outputs: Mapped[dict[str, Any]] = mapped_column(JSON)  # {output: items}
    output_counts: Mapped[dict[str, Any]] = mapped_column(JSON)
    outputs_shown: Mapped[dict[str, Any]] = mapped_column(JSON)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # {message, values, item, attempt}
    # Its data were taken from the last run, it did not run (plan 19).
    reused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    times: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # the batches of a loop it ran (plan 20)
    log: Mapped[list[Any] | None] = mapped_column(JSON, default=None)  # its console (plan 39; nodes/base.StepContext.log)
    made_of: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # which items of its input (engine/links.numbers)


class ScheduleState(Base):
    """When a step Schedule of a workflow runs next in an environment (design of runs, B3): the
    scheduler takes a slot with UPDATE ... WHERE next_run_at = the time it saw, so two schedulers
    never run one slot twice. `signature` is the schedule as it was counted: a change starts
    counting again ("" since migration 0056: taken over as it is)."""
    __tablename__ = "schedule_states"
    __table_args__ = (UniqueConstraint("workflow_id", "node_id", "environment",
                                       name="uq_schedule_states_workflow_id_node_id_environment"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    environment: Mapped[str] = mapped_column(String(12))
    signature: Mapped[str] = mapped_column(String(128))
    next_run_at: Mapped[datetime] = mapped_column(UTCDateTime)


class MailState(Base):
    """Where the step Email received of a workflow looks next in an environment, and how far it read (plan
    23): a look is claimed as a schedule's slot (UPDATE ... WHERE next_look_at = the time it saw); each mail's
    run moves `last_uid` on in its own transaction (UPDATE ... WHERE last_uid = the one it read), so two
    servers never run a mail twice. `signature`: the step, its credential, version and environment as they
    were; `place`: the credential and folder, `account`: the server and user behind the credential (a new place
    or account starts again from its end); `mailbox`: that account and the folder, by which the looks at one folder know
    each other; `to_move`: the UIDs of mails that ran and move away once every other look had them; `last_problem`: the
    failure said last (said once), `failing_since`: when its looks began to fail."""
    __tablename__ = "mail_states"
    __table_args__ = (UniqueConstraint("workflow_id", "node_id", "environment",
                                       name="uq_mail_states_workflow_id_node_id_environment"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    environment: Mapped[str] = mapped_column(String(12))
    signature: Mapped[str] = mapped_column(String(128))
    place: Mapped[str] = mapped_column(String(128))
    account: Mapped[str | None] = mapped_column(String(128), default=None)
    mailbox: Mapped[str | None] = mapped_column(String(64), default=None)
    to_move: Mapped[list[int] | None] = mapped_column(JSON(none_as_null=True), default=None)
    next_look_at: Mapped[datetime] = mapped_column(UTCDateTime)
    uid_validity: Mapped[int | None] = mapped_column(BigInteger, default=None)
    last_uid: Mapped[int | None] = mapped_column(BigInteger, default=None)
    last_problem: Mapped[str | None] = mapped_column(String(255), default=None)
    failing_since: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    # When it was last claimed to look (TODO, 3. 12.: the step's window shows it with last_problem)
    last_look_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)


class RunFile(Base):
    """A file an item of a run carried (B12); its content lives in the file store under its id. Deleted before its run
    (plan 90), it says when; `last_used_at`: a step read it, another run took it or somebody downloaded it."""
    __tablename__ = "run_files"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    execution_id: Mapped[int] = mapped_column(ForeignKey("executions.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(MAX_FILE_NAME))
    mime: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)


class WebhookToken(Base):
    """The token a call of a Webhook step's address must carry when the step requires one (plan 28; the owner,
    30. 11.): one a step and environment, "production" for the production address, "uat" for the UAT and the
    test address; made by Flowyard, encrypted with the instance's key, never in the workflow's definition (its
    versions, an export or a copy). It goes with the workflow."""
    __tablename__ = "webhook_tokens"
    __table_args__ = (UniqueConstraint("workflow_id", "node_id", "environment",
                                       name="uq_webhook_tokens_workflow_id_node_id_environment"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"))
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    environment: Mapped[str] = mapped_column(String(16))
    token_encrypted: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class WebhookTest(Base):
    """One who listens for a call of a webhook's test address (spec 2026-11-29-flowyard-webhook-
    addresses-design.md; plan 18): the next call of /webhook-test/{path} with `method` runs
    `definition` (the editor's content, saved or not) from the step `node_id`, once, until
    `expires_at`; `execution_id` is that run. One row per workflow; it goes with the workflow."""
    __tablename__ = "webhook_tests"
    __table_args__ = (UniqueConstraint("kind", "path", name="uq_webhook_tests_kind_path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), unique=True)
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    # folded as the others'; one row a path of a kind (M4; plan 29: a form's test address beside a webhook's)
    path: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(12), default="webhook", server_default="webhook")  # webhook | form
    method: Mapped[str] = mapped_column(String(10))
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    execution_id: Mapped[int | None] = mapped_column(ForeignKey("executions.id", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    stop_at: Mapped[str | None] = mapped_column(String(MAX_NODE_ID), default=None)  # the call runs to this step
    stop_before: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # without it (plan 26)
    # the version it runs: one who may not edit listens with the UAT version (plan 21); None: the editor's
    version_number: Mapped[int | None] = mapped_column(Integer, default=None)
    # what the call's run takes from the listener's pins, as executions.reused (plan 99); None: nothing is pinned there
    reused: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), default=None)


class FormSend(Base):
    """A form sent (plan 29, approach A): its random id is the address of its waiting page, which only the browser
    that sent it opens (`browser`: the SHA-256 of that browser's secret). It keeps its workflow and run, so its page
    follows the run though the form changed meanwhile; the upkeep deletes it after 24 hours."""
    __tablename__ = "form_sends"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), index=True)
    environment: Mapped[str] = mapped_column(String(12))  # production | uat | test
    path: Mapped[str] = mapped_column(String(200))  # the form's, for Start again
    execution_id: Mapped[int | None] = mapped_column(ForeignKey("executions.id", ondelete="SET NULL"), default=None,
                                                     index=True)
    browser: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class FormLogin(Base):
    """The name and password a form asks for (plan 29): one a Form start step, outside the definition (never in a
    version, an export or a copy); the password hashed as Flowyard's own. It goes with the workflow."""
    __tablename__ = "form_logins"
    __table_args__ = (UniqueConstraint("workflow_id", "node_id", name="uq_form_logins_workflow_id_node_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"))
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    username: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)


class ChatPlace(Base):
    """A place the chat poller reads (plan 36): a Telegram bot (`place`: the SHA-256 of its token; Telegram gives
    each update to one reader only, so a bot is read once and its messages handed to every step that uses it) or a
    Discord channel (`<credential id>:<channel id>`). `cursor`: Telegram's next update_id, Discord's last message
    id; moved in the transaction that queues the runs (UPDATE ... WHERE cursor = the one read). `last_item`: the
    newest message, for a run by hand; `last_problem`: the failure said last (said once)."""
    __tablename__ = "chat_places"
    __table_args__ = (UniqueConstraint("kind", "place", name="uq_chat_places_kind_place"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))  # telegram | discord
    place: Mapped[str] = mapped_column(String(128))
    cursor: Mapped[str | None] = mapped_column(Text, default=None)
    next_look_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_problem: Mapped[str | None] = mapped_column(String(255), default=None)
    last_item: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    # the credential it was made for: a place whose credential cannot be read for a while is kept by it (review I3)
    credential_id: Mapped[int | None] = mapped_column(Integer, default=None)


class Approval(Base):
    """A request of the step Approval (plan 35; spec 2026-12-04-flowyard-approval-design.md): its token only as a
    SHA-256 hash, who may answer, when it expires and reminds, the answer, why its run is to wake, and the snapshot
    of the paused walk (JSON encrypted by the instance's key; engine/pause.py), kept until the run ends."""
    __tablename__ = "approvals"
    __table_args__ = (Index("ix_approvals_state_valid_until", "state", "valid_until"),
                      Index("ix_approvals_state_remind_at", "state", "remind_at"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    execution_id: Mapped[int] = mapped_column(ForeignKey("executions.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    mode: Mapped[str] = mapped_column(String(12))  # link | signed_in
    title: Mapped[str] = mapped_column(Text, default="")  # as the step sent them (its {{ }} filled), for the page
    text: Mapped[str] = mapped_column(Text, default="")
    approvers: Mapped[list[str]] = mapped_column(JSON)  # "user-<id>", "group-<id>" (signed_in)
    comment_on: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    valid_until: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    remind_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    reminded: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String(12), default="open")  # open | answered | expired | closed
    answer: Mapped[str | None] = mapped_column(String(12), default=None)  # approved | rejected | filled (a form)
    # A form a run waits for (plan 49): its kind, the form it shows and the values it was sent
    kind: Mapped[str] = mapped_column(String(12), default="approval", server_default="approval")  # approval | form
    form: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # title, description, fields, send_label
    values: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    answered_by: Mapped[str | None] = mapped_column(Text, default=None)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    comment: Mapped[str | None] = mapped_column(Text, default=None)
    wake_reason: Mapped[str | None] = mapped_column(String(12), default=None)  # answered | expired | remind
    snapshot: Mapped[bytes | None] = mapped_column(LargeBinary, default=None, deferred=True)


class JiraWebhook(Base):
    """A webhook Flowyard registered in Jira, or means to, for a Jira: event step of a workflow in an environment
    (plan 70; runs/jira_hooks.py). Kept until Jira has removed it. `state`: registered; manual (set up by hand: no
    credential, no public address, or Jira refused the rights); pending (Jira did not answer: tried again); removing
    (its step changed or went and Jira did not take the removal yet). `fingerprint`: what was registered, hashed;
    `problem`: Jira's last refusal,
    as a message key and its values; `user_id`: who saved the version, whose rights read the credential; `site` and
    `address`: the Jira it was registered in and the address it calls, without its token (audit of 24. 12.). One row a
    step and environment, claimed by the server that calls Jira for it until `claimed_until`; `signing_secret`: Jira
    Cloud's signing secret of this registration, encrypted; `signature_seen`: a signed call came, so an unsigned one is
    refused (review of plans 69-73). `state` may also be refused (Jira refused it as wrong: waits for the step to
    change)."""
    __tablename__ = "jira_webhooks"
    __table_args__ = (UniqueConstraint("workflow_id", "node_id", "environment",
                                       name="uq_jira_webhooks_workflow_id_node_id_environment"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int | None] = mapped_column(ForeignKey("workflows.id", ondelete="SET NULL"), index=True,
                                                    default=None)
    node_id: Mapped[str] = mapped_column(String(MAX_NODE_ID))
    environment: Mapped[str] = mapped_column(String(12))
    credential_id: Mapped[int | None] = mapped_column(ForeignKey("credentials.id", ondelete="SET NULL"), default=None)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    jira_id: Mapped[str | None] = mapped_column(String(64), default=None)
    site: Mapped[str | None] = mapped_column(Text, default=None)
    address: Mapped[str | None] = mapped_column(Text, default=None)
    fingerprint: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(12))
    problem: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), default=None)
    claimed_until: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    signing_secret: Mapped[str | None] = mapped_column(Text, default=None)
    signature_seen: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
