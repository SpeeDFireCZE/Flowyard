# SPDX-License-Identifier: AGPL-3.0-or-later
"""/api/v1/workflows and /api/v1/tags: the overview's list (search, project, tag, order, page),
one workflow, and every change to it: create, change, duplicate, move and delete. A workflow is
visible when its project is or when it is granted to the viewer (flowyard.workflows); anything else
is 404. A change needs the role editor on the workflow, a copy an editor of its project, a move and
a delete its owner (403 below that). The reads take an API key with the scope
workflows:read too (a service key reads the team projects only, R12); no key changes anything."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import (authors, cron, cron_words, definitions, i18n, instance_settings, nodes, projects, workflow_drafts,
                 workflow_versions, workflows, variables)
from ...i18n_keys import N_
from ...models import ProjectVariable, User, Workflow, WorkflowVersion, utcnow
from ...models.workflows import MAX_VERSION_NOTE, MAX_VERSION_TITLE
from ...principals import Viewer
from ...nodes import code as code_step
from ...nodes.conditions import OPERATORS
from ...runs import failure_actions, form_logins, jira_hooks, mailboxes, preview, webhook_tests, webhook_tokens
from ...projects import FieldProblem, Invalid
from ..asking import CHECKS
from ..base import DB, client_ip, require_principal, require_user
from ..members import _choices
from . import Body, Names, Nothing, listing, routes, timestamp

MAX_SEARCH = 200  # the page's search and tag fields (maxlength)
TEXT_TOO_LONG = N_("At most {max} characters.")

router = routes()


class NewWorkflow(Body):
    name: str
    project_id: int | None = None  # None: the personal project (R1)


class WorkflowChanges(Body):
    """What a change sets; a key left out (or null) keeps its value. `tags` is the whole list. `files_kept_hours`: how long the
    files of its runs stay once a run ended, 0: they go at once, null: as long as the run (left out: as it was)."""

    name: str | None = None
    description: str | None = None
    tags: Names | None = None
    time_saved_minutes: int | None = None
    files_kept_hours: int | None = None


class MoveTarget(Body):
    project_id: int


def _person(user: User | None) -> dict[str, Any] | None:
    return None if user is None else {"id": user.id, "name": user.name}


def workflow_json(workflow: Workflow, viewer: Viewer) -> dict[str, Any]:
    """A workflow as the API shows it: its project as the viewer calls it, the names of its tags,
    the numbers of the versions in UAT and production (null: not deployed) and who created and last
    changed it (null: a deleted user)."""
    project = workflow.project
    return {
        "id": workflow.id, "name": workflow.name, "description": workflow.description,
        "time_saved_minutes": workflow.time_saved_minutes, "files_kept_hours": workflow.files_kept_hours,
        "project": {"id": project.id, "label": projects.label(project, viewer), "color": project.color},
        "tags": [tag.name for tag in workflow.tags],
        "uat_version": workflow.uat_version.number if workflow.uat_version else None,
        "production_version": workflow.production_version.number if workflow.production_version else None,
        "created_by": _person(workflow.created_by_user), "updated_by": _person(workflow.updated_by_user),
        "created_at": timestamp(workflow.created_at), "updated_at": timestamp(workflow.updated_at),
    }


@router.get("/workflows")
def list_workflows(project: int | None = None, tag: str = "", q: str = "",
                   sort: Literal["updated", "name", "created"] = "updated", page: int = Query(1, ge=1),
                   viewer: Viewer = Depends(require_principal("workflows:read")),
                   db: Session = DB) -> dict[str, Any]:
    """One page of the workflows the viewer's default lists hold, or of one project it sees; a
    page past the end shows the last one (`page` says which). q and tag as long as the page's fields
    allow (a longer one is 422 at its field)."""
    for field, text in (("q", q), ("tag", tag)):
        if len(text) > MAX_SEARCH:
            raise Invalid([FieldProblem(field, TEXT_TOO_LONG, {"max": MAX_SEARCH})])
    found = workflows.list_visible(db, viewer, workflows.Filters(q=q, project_id=project, tag=tag, sort=sort,
                                                                 page=page))
    return listing([workflow_json(workflow, viewer) for workflow in found.items], total=found.total,
                   page=found.page, pages=found.pages)


@router.post("/workflows", status_code=201)
def create_workflow(request: Request, body: NewWorkflow, user: User = Depends(require_user),
                    db: Session = DB) -> dict[str, Any]:
    workflow = workflows.create(db, user, name=body.name, project_id=body.project_id, ip=client_ip(request))
    db.commit()
    return workflow_json(workflow, user)


@router.get("/workflows/{workflow_id}")
def get_workflow(workflow_id: int, viewer: Viewer = Depends(require_principal("workflows:read")),
                 db: Session = DB) -> dict[str, Any]:
    workflow = workflows.get_visible(db, viewer, workflow_id)
    # the environments whose version's author is gone: the editor says to save it again (plan 82)
    return {**workflow_json(workflow, viewer), "author_gone": authors.needing_of(db, workflow)}


@router.patch("/workflows/{workflow_id}")
def change_workflow(request: Request, workflow_id: int, body: WorkflowChanges, user: User = Depends(require_user),
                    db: Session = DB) -> dict[str, Any]:
    current = workflows.get_visible(db, user, workflow_id)
    workflow = workflows.update(
        db, user, workflow_id, name=current.name if body.name is None else body.name,
        description=current.description if body.description is None else body.description,
        tags=[tag.name for tag in current.tags] if body.tags is None else body.tags,
        time_saved_minutes=body.time_saved_minutes,
        files_kept_hours=body.files_kept_hours if "files_kept_hours" in body.model_fields_set else workflows.KEEP, ip=client_ip(request))
    db.commit()
    return workflow_json(workflow, user)


@router.delete("/workflows/{workflow_id}", status_code=204)
def delete_workflow(request: Request, workflow_id: int, user: User = Depends(require_user),
                    db: Session = DB) -> Response:
    workflows.delete(db, user, workflow_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)


@router.post("/workflows/{workflow_id}/duplicate", status_code=201)
def duplicate_workflow(request: Request, workflow_id: int, _body: Nothing | None = None,
                       user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    """A copy in the same project, "{name} (copy)" in the instance's language."""
    workflow = workflows.duplicate(db, user, workflow_id, ip=client_ip(request))
    db.commit()
    return workflow_json(workflow, user)


@router.post("/workflows/{workflow_id}/move")
def move_workflow(request: Request, workflow_id: int, body: MoveTarget, user: User = Depends(require_user),
                  db: Session = DB) -> dict[str, Any]:
    workflow = workflows.move(db, user, workflow_id, body.project_id, ip=client_ip(request))
    db.commit()
    return workflow_json(workflow, user)


@router.get("/tags")
def list_tags(project: int | None = None, viewer: Viewer = Depends(require_principal("workflows:read")),
              db: Session = DB) -> dict[str, Any]:
    """The names of the tags on the workflows of the viewer's default lists, or of one project it
    sees (the overview's tag filter offers these)."""
    return listing(workflows.visible_tags(db, viewer, project_id=project))


@router.get("/node-types")
def node_types(user: User = Depends(require_user)) -> dict[str, Any]:
    """The steps a workflow can have, as the editor shows them, in the reader's language (design of
    the editor, E3). For a signed-in session: the editor's, not a key's."""
    return listing(nodes.describe())


# --- the editor's definition (design of the editor, E4) ------------------------------------------

class PageBody(Body):
    """Which open page of the editor keeps its changes, saves them or drops them (workflow_drafts.Page)."""
    name: str = Field(min_length=1, max_length=36)
    revision: int = Field(ge=0, le=2 ** 30)  # the editor of 1.2.2 goes on counting from it (workflow_drafts.put)
    knows: str | None = Field(None, max_length=60)

    def page(self) -> workflow_drafts.Page:
        return workflow_drafts.Page(self.name, self.revision, self.knows)


class SaveBody(Body):
    target: Literal["uat", "production"]
    base_version: int
    definition: dict[str, Any]
    # the version's name and notes, asked at the save (the owner, 7. 12.)
    title: str | None = Field(None, max_length=MAX_VERSION_TITLE)
    note: str | None = Field(None, max_length=MAX_VERSION_NOTE)
    page: PageBody | None = None


class DraftBody(Body):
    base_version: int = Field(ge=1, le=2 ** 31 - 1)  # a version's number: the column is an integer (review of 7. 12.)
    definition: dict[str, Any]
    page: PageBody | None = None


def _problem_json(problem: definitions.Problem) -> dict[str, Any]:
    found = {"node_id": problem.node_id, "field": problem.field,
             "message": i18n.translate_with(problem.message, None, **problem.values) if problem.values
             else i18n.translate(problem.message)}
    if "line" in problem.values:  # where in the code (plan 81: the editor puts the caret there)
        found.update(line=problem.values["line"], column=problem.values.get("column", 0))
    if "credential" in problem.values:  # its name, null for who may not see it (plan 87)
        found["credential"] = problem.values["credential"]
    return found


def _version_json(db: Session, version: WorkflowVersion) -> dict[str, Any]:
    saver = db.get(User, version.saved_by) if version.saved_by is not None else None
    return {"version": version.number, "definition": version.definition, "saved_by": saver.name if saver else None,
            "saved_at": timestamp(version.saved_at)}


class Switches(Body):
    """The switches to change (design of runs, B4); a key left out keeps its value."""
    uat: bool | None = None
    production: bool | None = None


@router.patch("/workflows/{workflow_id}/switches")
def switch_workflow(request: Request, workflow_id: int, body: Switches, user: User = Depends(require_user),
                    db: Session = DB) -> dict[str, Any]:
    switched = workflows.switch(db, user, workflow_id, uat=body.uat, production=body.production, ip=client_ip(request))
    db.commit()
    return {"switches": {"uat": switched.uat_active, "production": switched.production_active}}


@router.get("/workflows/{workflow_id}/failure-workflows")
def failure_workflows(workflow_id: int, viewer: Viewer = Depends(require_principal("workflows:read")),
                      db: Session = DB) -> dict[str, Any]:
    """For the editor's Action on failure (spec 2026-11-28-flowyard-action-on-failure-design.md):
    `choices`, the workflows the viewer may choose; `chosen`, what the start steps of the newest
    version run, by step (a name and why it would not start only for one who sees it)."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    return {"choices": [{"id": other_id, "name": name}
                        for other_id, name in workflows.failure_workflow_choices(db, viewer, workflow)],
            "chosen": failure_actions.chosen(db, viewer, workflow)}


@router.get("/workflows/{workflow_id}/callable-workflows")
def callable_workflows(workflow_id: int, viewer: Viewer = Depends(require_principal("workflows:read")),
                       db: Session = DB) -> dict[str, Any]:
    """For the editor's Run a workflow (plan 20): the workflows the viewer sees that this one may run."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    return {"choices": [{"id": other_id, "name": name}
                        for other_id, name in workflows.callable_workflow_choices(db, viewer, workflow)]}


@router.get("/workflows/{workflow_id}/variables")
def project_variables(workflow_id: int, user: User = Depends(require_user), db: Session = DB) -> Any:
    """For the editor's Read variables and Write variable (plan 36): the names and types of the workflow's project's
    variables (no values: the dialog Variables shows those to its members); none for somebody given only the
    workflow (the owner, 13. 12.: they see nothing else of its project)."""
    workflow = workflows.get_visible(db, user, workflow_id)
    if not variables.open_to(db, user, workflow.project_id):
        return {"choices": []}
    found = db.execute(select(ProjectVariable.name, ProjectVariable.type).where(
        ProjectVariable.project_id == workflow.project_id).order_by(ProjectVariable.name_key)).all()
    return {"choices": [{"name": name, "type": kind} for name, kind in found]}


@router.get("/workflows/{workflow_id}/approvers")
def approvers(workflow_id: int, user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    """For the editor's Approval (plan 35): the people and groups a request for signed-in people may name, as the
    dialog Members offers them."""
    workflows.get_visible(db, user, workflow_id)
    people, teams = _choices(db, user, set())
    return {"choices": [{"value": value, "name": name} for value, name in [*people, *teams]]}


class TestWebhookBody(Body):
    """Listen for a call of a webhook's test address (plan 18): the step and the editor's content."""
    node_id: str
    definition: dict[str, Any]
    stop_at: str | None = None  # the call runs to this step only (plan 19)
    stop_before: bool = False  # up to it, without it (plan 26)
    pinned: dict[str, Any] | None = None  # the editor's pins, as a run takes them (plan 30)


@router.post("/workflows/{workflow_id}/test-webhook")
def listen_for_a_test_call(request: Request, workflow_id: int, body: TestWebhookBody, user: User = Depends(require_user),
                           db: Session = DB) -> dict[str, Any]:
    """The next call of /webhook-test/{path} runs the editor's content (a runner and up; spec
    2026-11-29-flowyard-webhook-addresses-design.md): until when it listens."""
    row = webhook_tests.listen(db, user, workflow_id, node_id=body.node_id, definition=body.definition,
                               stop_at=body.stop_at, stop_before=body.stop_before, pinned=body.pinned)
    expires_at = row.expires_at.isoformat()
    db.commit()
    return {"expires_at": expires_at}


@router.get("/workflows/{workflow_id}/test-webhook")
def test_call_state(workflow_id: int, viewer: Viewer = Depends(require_principal("workflows:read")),
                    db: Session = DB) -> dict[str, Any]:
    """Whether the workflow listens, until when, and the run a call started."""
    return webhook_tests.state(db, viewer, workflow_id)


@router.delete("/workflows/{workflow_id}/test-webhook", status_code=204)
def stop_listening(workflow_id: int, user: User = Depends(require_user), db: Session = DB) -> Response:
    webhook_tests.stop(db, user, workflow_id)
    db.commit()
    return Response(status_code=204)


class TokenRenewal(Body):
    environment: Literal["production", "uat"]


class FormLoginBody(Body):
    username: str = ""
    password: str = ""


# The name and password a Form start asks for (plan 29): an editor reads whether one is set and sets it, in a
# session only; the password never comes back.
@router.get("/workflows/{workflow_id}/form-login/{node_id}")
def form_login_of(workflow_id: int, node_id: str, user: User = Depends(require_user),
                  db: Session = DB) -> dict[str, Any]:
    return form_logins.get(db, user, workflow_id, node_id)


@router.put("/workflows/{workflow_id}/form-login/{node_id}")
def set_form_login(request: Request, workflow_id: int, node_id: str, body: FormLoginBody,
                   user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    found = form_logins.put(db, user, workflow_id, node_id, body.username, body.password, ip=client_ip(request))
    db.commit()
    return found


# The looks of an Email received step (TODO, 3. 12.): its last look and failure in each environment, for its
# window; in a session (a GET of require_user, as the tokens below).
@router.get("/workflows/{workflow_id}/mail-looks/{node_id}")
def mail_looks_of(workflow_id: int, node_id: str, user: User = Depends(require_user),
                  db: Session = DB) -> dict[str, Any]:
    return {"looks": mailboxes.looks(db, user, workflow_id, node_id)}


# The tokens of a Webhook step that requires one (plan 28): for an editor of the workflow, in a session only
# (no API key reads them: a GET of require_user).
@router.get("/workflows/{workflow_id}/webhook-tokens/{node_id}")
def webhook_tokens_of(request: Request, workflow_id: int, node_id: str, user: User = Depends(require_user),
                      db: Session = DB) -> dict[str, Any]:
    return {"tokens": webhook_tokens.tokens(db, request.app.state.secret_box, user, workflow_id, node_id)}


@router.get("/workflows/{workflow_id}/jira-hooks/{node_id}")
def jira_webhook_states(workflow_id: int, node_id: str, user: User = Depends(require_user),
                        db: Session = DB) -> dict[str, Any]:
    """A Jira: event step's webhook in each environment (plan 70): registered by Flowyard, set up by hand, or why."""
    return jira_hooks.states(db, user, workflow_id, node_id)


@router.post("/workflows/{workflow_id}/jira-hooks/{node_id}/forget")
def forget_jira_webhook(request: Request, workflow_id: int, node_id: str, body: TokenRenewal,
                        user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    """Drop a webhook Flowyard could not remove from Jira, once an editor removed it there by hand (review of plans
    69-73)."""
    forgotten = jira_hooks.forget(db, user, workflow_id, node_id, body.environment, ip=client_ip(request))
    db.commit()
    return {"forgotten": forgotten}


@router.put("/workflows/{workflow_id}/webhook-tokens/{node_id}")
def make_missing_webhook_tokens(request: Request, workflow_id: int, node_id: str, user: User = Depends(require_user),
                                db: Session = DB) -> dict[str, Any]:
    """The step's tokens, those missing made (the window of a step whose switch is on); the same pair for
    every window asking at once."""
    found = webhook_tokens.ensure(db, request.app.state.secret_box, user, workflow_id, node_id, ip=client_ip(request))
    db.commit()
    return {"tokens": found}


@router.post("/workflows/{workflow_id}/webhook-tokens/{node_id}")
def renew_webhook_token(request: Request, workflow_id: int, node_id: str, body: TokenRenewal,
                        user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    """A new token for the environment (made, or in place of the old one, which stops working at once)."""
    token = webhook_tokens.renew(db, request.app.state.secret_box, user, workflow_id, node_id, body.environment,
                                 ip=client_ip(request))
    db.commit()
    return {"environment": body.environment, "token": token}


class NowBody(Body):
    """The workflow in the editor as the step reads it (runs/preview.Now)."""
    into: list[Annotated[list[str], Field(min_length=2, max_length=2)]] = Field(max_length=definitions.MAX_EDGES)
    names: dict[str, str] = Field(max_length=definitions.MAX_STEPS)


class ConditionBody(Body):
    """A row of IF and Filter."""
    left: Any = ""
    operator: Literal[*OPERATORS] = "equals"
    right: Any = ""
    group: int = Field(default=1, ge=1, le=definitions.MAX_ROWS)


class CaseBody(Body):
    """A row of Switch."""
    id: str = Field(max_length=10)
    operator: Literal[*OPERATORS] = "equals"
    value: Any = ""


class SwitchBody(Body):
    """What Switch sorts its items by."""
    value: Any = ""
    cases: list[CaseBody] = Field(default=[], max_length=25)
    other: bool = True


class NumberBody(Body):
    type: str  # of the step
    name: str  # of its parameter
    unit: str | None = None  # as the step has it beside


class PreviewBody(Body):
    value: Any = None  # a field's: a text, or JSON with texts in it
    number: NumberBody | None = None  # of a field that takes one (plan 96): `value` gives it, or it is said why not
    values: list[Any] | None = Field(default=None, max_length=preview.MOST_VALUES)  # several at once, each with its own answer
    conditions: list[ConditionBody] | None = Field(default=None, max_length=preview.MOST_VALUES)  # beside `values` (plan 92)
    combine: Literal["all", "any"] = "all"  # of the conditions, as the step has them
    switch: SwitchBody | None = None  # beside `values` too (plan 93)
    item: Annotated[int, Field(ge=0, le=10**6)] = 0  # of the input, for `values`
    expression: str | None = None  # its name in the editor of 1.2.2 (web/editor.of_another_version)
    run: int | None
    node: str
    now: NowBody | None = None


@router.post("/workflows/{workflow_id}/expression-preview")
def expression_preview(workflow_id: int, body: PreviewBody, user: User = Depends(require_user),
                       db: Session = DB) -> dict[str, Any]:
    """What a field's value gives for the first item of a step's input in a run of the workflow (the
    editor's preview under a field; plan 18): for an editor of the workflow (review of plan 18, I2),
    a POST so that a long value fits (its address would not)."""
    now = body.now and preview.Now(body.now.into, body.now.names)
    if body.values is not None:
        asked = body.model_dump(include={"values", "item", "conditions", "combine", "switch"})
        return preview.preview_each(db, user, workflow_id, run_id=body.run, node_id=body.node, now=now, **asked)
    value = body.value if body.expression is None else body.expression
    return preview.preview(db, user, workflow_id, value=value, run_id=body.run, node_id=body.node, now=now,
                           param=body.number and nodes.param_of(body.number.type, body.number.name), unit=body.number and body.number.unit)


@router.get("/workflows/{workflow_id}/definition")
def workflow_definition(workflow_id: int, viewer: Viewer = Depends(require_principal("workflows:read")),
                        db: Session = DB) -> dict[str, Any]:
    """The newest saved version, which the editor opens, and the versions in UAT and production."""
    version, workflow = workflow_versions.latest(db, viewer, workflow_id)
    return {**_version_json(db, version),
            "uat_version": workflow.uat_version.number if workflow.uat_version else None,
            "production_version": workflow.production_version.number if workflow.production_version else None,
            "uat_on": workflow.uat_active, "production_on": workflow.production_active,
            # the environments whose version's author is gone: the editor says to save it again (plan 82)
            "author_gone": authors.needing_of(db, workflow)}


@router.get("/workflows/{workflow_id}/versions")
def versions_of(workflow_id: int, viewer: Viewer = Depends(require_principal("workflows:read")),
                db: Session = DB) -> dict[str, Any]:
    """The saved versions, the newest first: number, who, when, and the ones in UAT and production (plan 30)."""
    return {"versions": workflow_versions.history(db, viewer, workflow_id)}


@router.get("/workflows/{workflow_id}/versions/{number}")
def workflow_version(workflow_id: int, number: int, viewer: Viewer = Depends(require_principal("workflows:read")),
                     db: Session = DB) -> dict[str, Any]:
    return _version_json(db, workflow_versions.version(db, viewer, workflow_id, number))


class CheckBody(Body):
    definition: Any


class NextRunsBody(Body):
    cron: str = Field(max_length=1000)  # cron.py says more than 200 characters in words


@router.post("/schedule/next-runs")
def schedule_next_runs(body: NextRunsBody, user: User = Depends(require_user), db: Session = DB) -> Any:
    """A cron of the step Schedule in words and its next five runs in the instance's time zone (plan 63: the builder
    in the step's window); nothing is written. 422 with the reason in words when it does not read or never runs."""
    zone = instance_settings.time_zone(db)
    try:
        runs = cron.next_runs(body.cron, utcnow(), zone)
    except cron.CronError as error:
        return JSONResponse({"error": i18n.translate_with(error.message, None, **error.values)}, status_code=422)
    return {"zone": str(zone), "says": cron_words.describe(cron.parse(body.cron)),
            "runs": [run.astimezone(zone).isoformat() for run in runs]}


class CodeCheckBody(Body):
    code: str = Field(max_length=code_step.MAX_CODE)
    mode: str = "all"


@router.post("/code/check")
def check_code(body: CodeCheckBody, _user: User = Depends(require_user), _checks: None = CHECKS) -> dict[str, Any]:
    """The Code step's syntax as it is written (plan 81): compiled only, by the same QuickJS as runs; nothing is
    written."""
    found = code_step.syntax(body.code, body.mode) if body.code.strip() else None
    if found is None:
        return {"problem": None}
    message, values = code_step.syntax_said(found)
    return {"problem": {"line": found[0], "column": found[1], "message": i18n.translate_with(message, None, **values)}}


@router.post("/workflows/{workflow_id}/check")
def check_definition(workflow_id: int, body: CheckBody, user: User = Depends(require_user), _checks: None = CHECKS,
                     db: Session = DB) -> dict[str, Any]:
    """What the editor's content still misses, by step (plan 57: marked as it is built), and what in it is odd though a
    save takes it: the check of a save to production, for whoever sees the workflow; nothing is written."""
    workflows.get_visible(db, user, workflow_id)
    db.commit()  # nothing of the database is held while the code is compiled
    problems, warnings = definitions.check(body.definition, full=True)
    return {"problems": [_problem_json(problem) for problem in problems],
            "warnings": [_problem_json(warning) for warning in warnings]}


@router.get("/workflows/{workflow_id}/draft")
def read_draft(workflow_id: int, user: User = Depends(require_user), db: Session = DB) -> Any:
    """The person's unsaved changes of the workflow, kept by the editor (the owner, 7. 12.), or null."""
    draft = workflow_drafts.get(db, user, workflow_id)
    return {"draft": None if draft is None else {"base_version": draft.base_version, "definition": draft.definition,
                                                 "updated_at": timestamp(draft.updated_at),
                                                 "revision": workflow_drafts.revision_of(draft.page, draft.revision)}}


@router.put("/workflows/{workflow_id}/draft")
def keep_draft(workflow_id: int, body: DraftBody, user: User = Depends(require_user),
               db: Session = DB) -> Any:
    """What names it now; 409 with what names the one another open page of the person's keeps, which this one has not
    seen."""
    page = body.page and body.page.page()
    try:
        workflow_drafts.put(db, user, workflow_id, base_version=body.base_version, definition=body.definition, page=page)
    except workflow_drafts.ChangedElsewhere as changed:
        db.rollback()
        return JSONResponse({"error": "changed_elsewhere", "revision": changed.revision}, status_code=409)
    db.commit()
    return {"kept": True, **({"revision": workflow_drafts.revision_of(page.name, page.revision)} if page else {})}


@router.delete("/workflows/{workflow_id}/draft", status_code=204)
def discard_draft(workflow_id: int, page: str = Query("", max_length=36), revision: int = Query(0, ge=0, le=2 ** 31 - 1),
                  knows: str | None = Query(None, max_length=60), user: User = Depends(require_user),
                  db: Session = DB) -> Response:
    """The person's draft goes; with a `page` only one that page has seen."""
    workflow_drafts.discard(db, user, workflow_id, workflow_drafts.Page(page, revision, knows) if page else None)
    db.commit()
    return Response(status_code=204)


@router.post("/workflows/{workflow_id}/save")
def save_workflow_definition(request: Request, workflow_id: int, body: SaveBody, user: User = Depends(require_user),
                             _checks: None = CHECKS, db: Session = DB) -> Any:
    """Save the editor's content to UAT or production: 200 with the version, the warnings and which environments are
    on, 409 when a newer version was saved meanwhile, 422 with the problems by step."""
    try:
        saved = workflow_versions.save(db, user, workflow_id, target=body.target, base_version=body.base_version,
                                       definition=body.definition, ip=client_ip(request), title=body.title, note=body.note,
                                       page=body.page and body.page.page())
        # Saved from the editor, the environment stands on (the owner, 7. 12.: on, not off, after a save), unless a
        # person turned it off (review of plan 61, I4: an incident's off stays off). An import never turns on.
        workflow = workflows.get_visible(db, user, workflow_id)
        if not getattr(workflow, f"{body.target}_stopped"):
            workflows.switch(db, user, workflow_id, **{body.target: True}, ip=client_ip(request))
    except workflow_versions.Conflict as conflict:
        db.rollback()
        return JSONResponse({"error": "conflict", "newer": conflict.newer, "saved_by": conflict.saved_by,
                             "saved_at": timestamp(conflict.saved_at)}, status_code=409)
    except workflow_versions.DefinitionRefused as refused:
        db.rollback()
        # "credentials": the editor asks whether to save it without them (plan 87)
        error = "credentials" if isinstance(refused, workflow_versions.CredentialsRefused) else "invalid"
        return JSONResponse({"error": error, "problems": [_problem_json(p) for p in refused.problems]}, status_code=422)
    db.commit()
    return {"version": saved.number, "warnings": [_problem_json(p) for p in saved.warnings],
            "uat_on": workflow.uat_active, "production_on": workflow.production_active}  # production may stay off
