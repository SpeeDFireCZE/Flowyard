# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the forms of the pages share: a problem with the field it belongs to, and the message
of a save that the page after the redirect shows as a toast.

A route that refuses a form renders the page again with a list of Problem. The macros of
templates/_macros.html show each problem at its field (aria-invalid, aria-describedby), and
templates/_problems.html lists all of them at the top, linking to the fields. A problem without
a field (a wrong sign-in) is only in that list. A change the domain refuses (projects.Invalid)
becomes such a list through problems_of(), each problem with the values of its own placeholders.

A route that saved something redirects to `<page>?saved=<code>`; base.html shows the message of
a known code as a toast. An unknown code shows nothing, so a link cannot make a page say
anything."""
from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import Request

from .. import accounts, i18n
from ..i18n_keys import N_
from ..projects import Invalid
from ..whole_numbers import WHOLE_NUMBER


@dataclasses.dataclass(frozen=True)
class Problem:
    """A translation key explaining what is wrong, the name of the form field it belongs to (None:
    the form as a whole) and the values of its own placeholders ({max} is 100 for the name of a
    project, 200 for a workflow's)."""

    message: str
    field: str | None = None
    # The class attribute `field` above shadows dataclasses.field, hence the module name.
    values: Mapping[str, Any] = dataclasses.field(default_factory=dict)


# The values of the placeholders that problem texts use ({min}, {max}). Every problem text is
# filled with all of them, under the problem's own values; a text without a placeholder ignores them.
PROBLEM_VALUES = {"min": accounts.MIN_PASSWORD_LENGTH, "max": accounts.MAX_NAME_LENGTH}

# ?saved=<code> -> the message of the toast.
SAVED_MESSAGES: dict[str, str] = {
    "language": N_("Language saved."),
    "password": N_("Password changed."),
    "other_sessions_ended": N_("Signed out everywhere else."),
    "session_ended": N_("Signed out there."),
    "theme": N_("Theme saved."),
    "sidebar": N_("Side panel saved."),  # plan 51
    "motion": N_("Motion saved."),  # the owner, 7. 12.
    "backdrop": N_("Background saved."),
    "interface": N_("Interface settings saved."),
    "database_pool": N_("Connection pool saved. It applies at once."),  # plan 56
    "custom_step_installed": N_("Custom step installed."), "custom_step_deleted": N_("Custom step deleted."),  # plan 59
    "custom_step_draft_deleted": N_("Draft deleted."),  # plan 60
    "workflow_created": N_("Workflow created."),
    "workflow_saved": N_("Workflow saved."),
    "workflow_duplicated": N_("Workflow duplicated."),
    "workflow_moved": N_("Workflow moved."),
    "workflow_deleted": N_("Workflow moved to the trash."),
    "project_created": N_("Project created."),
    "project_saved": N_("Project saved."),
    "project_deleted": N_("Project moved to the trash."),
    "credential_created": N_("Credential created."),
    "credential_saved": N_("Credential saved."),
    "credential_saved_left_in_vault": N_("Credential saved. Its secrets in the old vault could not be deleted: delete them there."),
    "credential_deleted": N_("Credential deleted."),
    "credential_deleted_left_in_vault": N_("Credential deleted. Its secrets in the vault could not be: delete them there."),
    "credential_moved": N_("Its values moved."),  # the owner, 7. 12.
    "credential_moved_left_in_vault": N_("Its values moved. Its secrets in the old vault could not be deleted: delete them there."),
    "credential_place_saved": N_("Where new credentials keep their values is saved."),
    "credential_place_gone": N_("That connection is gone: choose again."),
    "credential_shared": N_("Credential shared."),
    "credential_unshared": N_("Sharing removed."),
    "project_member_added": N_("Member added to the project."),
    "variable_created": N_("Variable added."), "variable_saved": N_("Variable saved."),
    "variable_deleted": N_("Variable deleted."),
    "project_member_role_changed": N_("Role changed."),
    "project_member_removed": N_("Member removed from the project."),
    "workflow_member_added": N_("Added to the workflow."),
    "workflow_member_role_changed": N_("Role changed."),
    "workflow_member_removed": N_("Taken off the workflow."),
    # Who took themselves out of a project (or the group that let them in) no longer sees it.
    "project_left": N_("You're no longer a member of the project."),
    "user_created": N_("User added."),
    "user_role_changed": N_("Role changed. Their sessions ended."),
    "user_password_set": N_("Password set. Their sessions ended."),
    "user_disabled": N_("User disabled."),
    "user_disabled_left": N_("User disabled. Their team projects that nobody else owned have no owner now; add "
                             "one in the project's Permissions."),
    "user_enabled": N_("User enabled."),
    "user_deleted": N_("User deleted."),
    "user_deleted_left": N_("User deleted. Their team projects that nobody else owned have no owner now; add one "
                            "in the project's Permissions."),
    "user_api_keys_saved": N_("Exception for API keys saved."),
    "log_rotation_saved": N_("Log rotation saved."),
    "log_rotated": N_("The log was put aside, a new one began."),
    "log_rotation_started": N_("The log is being put aside; reload the page in a moment."),
    "log_not_rotated": N_("Nothing was put aside: there is nothing yet, or it still waits to be sent on."),
    "log_shipping_saved": N_("Sending the log on saved."),
    "log_shipping_tested": N_("One line went there, and it is saved."),
    "oauth_connected": N_("Connected."),
    "own_key_rights_saved": N_("Rights of the key saved."),
    "trash_restored": N_("Restored."),
    "trash_purged": N_("Deleted for good."),
    "files_deleted": N_("The files are deleted. Their runs stay."),
    "sign_in_saved": N_("Sign-in saved."),
    "email_saved": N_("Mail server saved."),
    "user_invited": N_("The invitation was sent."),
    "password_link_sent": N_("If an account here has this email, we sent it a message."),
    "password_set_from_link": N_("Your password is set. Sign in."),
    "email_tested": N_("The test email was sent."),
    "email_turned_off": N_("The mail server is off."),
    "secret_store_created": N_("Connection created."),
    "secret_store_saved": N_("Connection saved."),
    "secret_store_deleted": N_("Connection deleted."),
    "provider_saved": N_("Provider saved."),
    "provider_deleted": N_("Provider deleted."),
    # a change that left no way of signing in on turned local sign-in on (the owner, 8. 12.)
    "sign_in_saved_local_on": N_("Saved. Local sign-in is on again: no other way of signing in was left."),
    "provider_deleted_local_on": N_("Provider deleted. Local sign-in is on again: no other way of signing in was left."),
    "trash_retention_saved": N_("Days in the trash saved."),
    "update_checked": N_("Checked."),
    "update_repository_saved": N_("Repository saved."),
    "update_daily_saved": N_("Daily check saved."),
    # One's own role changed (Settings → Users): the session ended with it, the sign-in page says so.
    "own_role_changed": N_("Your role changed. Sign in again."),
    "group_created": N_("Group created."),
    "group_saved": N_("Group saved."),
    "group_deleted": N_("Group deleted."),
    "group_member_added": N_("Member added to the group."),
    "group_member_removed": N_("Member removed from the group."),
    "group_admin_saved": N_("Group admin saved."),
    "group_left": N_("You left the group."),
    "api_key_rights_saved": N_("Rights of the key saved."),
    "api_key_disabled": N_("Key disabled."),
    "api_key_enabled": N_("Key enabled."),
    "api_key_revoked": N_("Key revoked."),
    "api_limit_saved": N_("Limit of keys of their own saved."),
    "own_key_revoked": N_("Key revoked."),
    "run_started": N_("Run started."),
    "run_canceled": N_("Run stopped."),
    "run_stopping": N_("The run is stopping."),
    "run_ended": N_("The run had already ended."),
    "switches_saved": N_("Switches saved."),
    "time_zone_saved": N_("Time zone saved."),
    "runs_saved": N_("Settings of runs saved."),
    "backups_saved": N_("Backups saved."),
    "backups_place_saved": N_("Where the backups go is saved."),  # plan 77
    "backups_place_works": N_("The place takes backups (a small file was written there and deleted again): saved."),
    "task_started": N_("The task started. This page shows how it ends."),
    "task_busy": N_("The task runs already."),
    "task_saved": N_("Schedule saved."),
    "notification_channel_saved": N_("Channel saved."),
    "notification_test_sent": N_("The test went out and the channel is saved."),
    "notification_event_saved": N_("Event saved."),
    "notification_texts_reset": N_("The texts are the defaults again."),
    "nothing_changed": N_("Nothing changed."),
}
# The saves that change nothing (the same details, a move to the workflow's own project) say so.
NOTHING_CHANGED = "nothing_changed"
# ?saved=<code> -> the kind of its toast, where it is no success.
SAVED_LEVELS: dict[str, str] = {NOTHING_CHANGED: "info", "log_not_rotated": "info", "task_busy": "info",
                                "credential_saved_left_in_vault": "warning", "credential_deleted_left_in_vault": "warning",
                                "credential_moved_left_in_vault": "warning", "credential_place_gone": "warning"}


def problems_of(refused: Invalid, fields: Mapping[str | None, str] | None = None, *, prefix: str = "",
                suffix: str = "") -> list[Problem]:
    """The problems of a change the domain refused, for a form: each at its field, renamed through
    `fields` where the form calls it otherwise ({"user_id": "member"}; None: a problem of the whole), with what tells
    the fields of this form of the page apart before or after it (`key` in _macros.html), and with its own values."""
    found = []
    for problem in refused.problems:
        field = (fields or {}).get(problem.field, problem.field)
        found.append(Problem(problem.message, field and f"{prefix}{field}{suffix}", dict(problem.values)))
    return found


def no_whole_number(field: str, allowed: tuple[int, int]) -> Problem:
    """The problem of a field that takes a whole number, from `allowed`'s first to its last."""
    return Problem(WHOLE_NUMBER, field, {"low": allowed[0], "high": allowed[1]})


def cards(choices: Iterable[tuple[str, ...]]) -> list[tuple[str, ...]]:
    """The options of radio_cards, check_cards and select_field: (value, title, description), in the reader's language."""
    return [(value, *(i18n.translate(text) for text in texts)) for value, *texts in choices]


def opened_dialog(dialog: str | None, problems: Iterable[Problem]) -> str | None:
    """The dialog to draw open after a refusal: only when a problem belongs to one of its fields; a
    problem of the whole form (a limit reached, the last owner) stands in the summary at the top,
    with the dialog closed."""
    return dialog if dialog and any(problem.field for problem in problems) else None


def problems_by_field(problems: Iterable[Problem] | None) -> dict[str, list[Problem]]:
    """{field name: its problems, in order}; problems without a field are left out."""
    found: dict[str, list[Problem]] = {}
    for problem in problems or ():
        if problem.field is not None:
            found.setdefault(problem.field, []).append(problem)
    return found


def problem_text(message: str, values: Mapping[str, Any] | None = None) -> str:
    """A problem's message in the reader's language, its placeholders filled: with the problem's
    own values, the shared PROBLEM_VALUES for the rest."""
    return i18n.translate_with(message, None, **{**PROBLEM_VALUES, **(values or {})})


# What a template gives a sentence for a name it does not know yet (the workflow of a row, which
# app.js fills into the dialog): _("Delete the workflow “{name}”?", name=slot), cut by around().
SLOT = "\x00"


def around(text: str) -> tuple[str, str]:
    """The words before and after the slot of a translated sentence, for the name between them
    ([data-dialog-name]). A translation without the slot has the name at its end; a second slot
    is dropped."""
    before, _slot, after = text.partition(SLOT)
    return before, after.replace(SLOT, "")


def saved_message(request: Request) -> str | None:
    """The key of the toast for this request's ?saved= code; None for none or an unknown one."""
    return SAVED_MESSAGES.get(request.query_params.get("saved") or "")


def saved_level(request: Request) -> str:
    """The kind of that toast: "success", or "info" for a save that changed nothing."""
    return SAVED_LEVELS.get(request.query_params.get("saved") or "", "success")
