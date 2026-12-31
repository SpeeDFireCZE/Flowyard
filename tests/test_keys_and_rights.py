# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a key of the API reads, against what its owner may (the owner, 29. 12. 2026: "check that a token always has only the
rights it should: a user's reads only where the user does, and by a group only where the group does").

A world of people, groups, projects, workflows, credentials and runs is made at random, with roles and grants to people and to
groups alike. Who may see what is worked out here once more, from the rows alone (Rights), without a line of the code that
decides it in Flowyard. Then every address a key may read is asked for every object there is:

- by the owner signed in and by a key of their own: the same answer, word for word;
- by keys limited to areas, projects and workflows, and by service keys: what the rights and the choice allow, and nothing else;
- and in no answer stands the name or the number of anything its reader may not see.

The same keys are asked again after people left groups, lost roles and grants, and were turned off."""
from __future__ import annotations

import dataclasses
import random
import re
import secrets
from collections.abc import Iterator
from io import BytesIO

from sqlalchemy import delete, select, text

from flowyard import api_keys, workflows
from flowyard.models import (API_SCOPES, Credential, CredentialMember, Execution, ExecutionStep, Group, GroupMember,
                             InsightsRollup, Project, ProjectMember, User, Workflow, WorkflowMember, WorkflowVersion, utcnow)
from flowyard.runs import calls
from flowyard.text_keys import fold
from tests._world import add_user, sign_in
from tests.test_route_guards import KEY_ROUTES

EDITORS = ("editor", "owner")
FIRST = {"projects": 510_000, "workflows": 620_000, "executions": 730_000, "credentials": 840_000}  # a number says what it is
NUMBER = re.compile(r"(?<![\w.])(?:51|62|73|84)\d{4}(?![\w.])")


def _name(kind: str) -> str:
    return f"{kind}-{secrets.token_hex(5)}"


def _count_from(db, table: str, first: int) -> None:
    """The ids of the table go on from `first`; on SQLite by a row in the trash."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), {first})"))
    elif table == "projects":
        db.add(Project(id=first, kind="team", name=(name := _name("project")), name_key=fold(name), deleted_at=utcnow()))
    elif table == "workflows":
        home = db.scalar(select(Project).where(Project.id == FIRST["projects"]))
        db.add(Workflow(id=first, project_id=home.id, name=(name := _name("workflow")), name_key=fold(name), deleted_at=utcnow()))
    db.flush()


class World:
    """People, groups and what they may see, by chance."""

    def __init__(self, client, seed: int, *, members: int = 4, teams: int = 3) -> None:
        self.client, self.database, self.chance = client, client.app.state.database, random.Random(seed)
        with self.database.session() as db:
            for table in ("projects", "workflows"):
                _count_from(db, table, FIRST[table])
            self.admins = [add_user(db, _name("admin"), "admin").id]
            self.members = [add_user(db, _name("member")).id for _ in range(members)]
            self.people = [*self.admins, *self.members]
            allowed = Group(name="Keys", name_key="keys", may_have_api_keys=True)  # everybody may have keys, and no more by it
            self.groups = [Group(name=(name := _name("group")), name_key=fold(name)) for _ in range(3)]
            db.add_all([allowed, *self.groups])
            db.flush()
            self.groups = [group.id for group in self.groups]
            db.add_all([GroupMember(group_id=allowed.id, user_id=user_id) for user_id in self.members])
            db.add_all([GroupMember(group_id=group_id, user_id=user_id) for group_id in self.groups for user_id in self.people
                        if self.chance.random() < 0.4])
            for number in range(teams + 1):
                name = _name("project")
                db.add(Project(kind="team", name=name, name_key=fold(name), deleted_at=utcnow() if number == teams else None))
            db.flush()
            projects = list(db.scalars(select(Project).where(Project.id > FIRST["projects"])))
            for project in projects:
                if project.kind == "team":
                    for column, some, odds in (("user_id", self.people, 0.25), ("group_id", self.groups, 0.35)):
                        db.add_all([ProjectMember(project_id=project.id, role=self.chance.choice(("viewer", "runner", *EDITORS)), **{column: one})
                                    for one in some if self.chance.random() < odds])
            made = [self._workflow(db, project) for project in projects for _ in range(2)]
            self._references(db, made)
            self._credentials(db, projects, made)
            self._runs(db, made)

    def _workflow(self, db, project: Project) -> Workflow:
        admin = db.get(User, self.admins[0])
        gone, project.deleted_at = project.deleted_at, None
        made = db.get(Workflow, workflows.create(db, admin, name=_name("workflow"), project_id=project.id).id) \
            if project.kind == "team" or project.owner_user_id == admin.id else self._others(db, project)
        workflows.update(db, db.get(User, project.owner_user_id or admin.id), made.id, name=made.name, description=_name("about"), tags=[_name("tag"), "common"])
        project.deleted_at = gone
        if gone or self.chance.random() < 0.12:
            made.deleted_at = utcnow()
        for column, some, odds in (("user_id", self.people, 0.1), ("group_id", self.groups, 0.15)):
            db.add_all([WorkflowMember(workflow_id=made.id, role=self.chance.choice(("viewer", "runner", *EDITORS)), **{column: one})
                        for one in some if self.chance.random() < odds])
        db.flush()
        return made

    @staticmethod
    def _others(db, project: Project) -> Workflow:
        return db.get(Workflow, workflows.create(db, db.get(User, project.owner_user_id), name=_name("workflow"), project_id=project.id).id)

    def _references(self, db, made: list[Workflow]) -> None:
        """Versions that call others, may be called and start others when they fail."""
        def step(id: str, type: str, params: dict | None = None, settings: dict | None = None) -> dict:
            return {"id": id, "name": id, "type": type, "type_version": 1, "position": [0, 0], "params": params or {}, "credentials": {},
                    "settings": settings or {}}
        for workflow in made:
            other = self.chance.choice(made).id
            nodes = [step("m", "manualTrigger", settings={"on_failure": {"run": "workflow", "workflow": other}}), step("e", "errorTrigger"),
                     step("c", "calledByWorkflow", {"callers": self.chance.choice(("any", "project"))}), step("r", "runWorkflow", {"workflow": other})]
            version = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow.id))
            version.definition = {"engine_version": 1, "settings": {}, "nodes": nodes, "edges": []}
            workflow.production_version_id = version.id
        db.flush()

    def _credentials(self, db, projects: list[Project], made: list[Workflow]) -> None:
        for number, project in enumerate([*projects, *projects]):
            own = [workflow.id for workflow in made if workflow.project_id == project.id]
            name = _name("credential")
            db.add(Credential(id=FIRST["credentials"] + number, project_id=project.id, name=name, name_key=fold(name), type="httpBasic",
                              created_by=self.chance.choice(self.people), workflow_id=self.chance.choice([None, *own])))
            db.flush()
            for column, some, odds in (("user_id", self.people, 0.12), ("group_id", self.groups, 0.15)):
                db.add_all([CredentialMember(credential_id=FIRST["credentials"] + number, role=self.chance.choice(("user", "owner")),
                                             added_by=self.chance.choice(self.people), **{column: one}) for one in some if self.chance.random() < odds])
        db.flush()

    def _runs(self, db, made: list[Workflow]) -> None:
        now = utcnow()
        for number, workflow in enumerate(made):
            other, run_id = self.chance.choice(made), FIRST["executions"] + number
            values = {"workflow": other.id, "name": other.name, "run": FIRST["executions"] + made.index(other)}
            db.add(Execution(id=run_id, workflow_id=workflow.id, environment="production", trigger_type="manualTrigger", start_node_id="m", version_number=1,
                             definition={"nodes": [], "edges": []}, start_items=[], status="error", error_message=calls.CALL_FAILED, error_values=values,
                             started_at=now, finished_at=now, duration_ms=5, triggered_by=self.chance.choice(self.people),
                             parent_execution_id=FIRST["executions"] + self.chance.randrange(number) if number else None))
            db.flush()
            data = [{"json": {"said": _name("data")}}]
            db.add(ExecutionStep(execution_id=run_id, position=0, node_id="m", node_name="m", node_type="manualTrigger", status="error", started_at=now,
                                 finished_at=now, input=data, outputs={"main": data}, output_counts={"main": 1}, outputs_shown={"main": 1},
                                 error={"message": calls.CALL_FAILED, "values": values, "item": 0, "attempt": 1},
                                 log=["plain", {"message": calls.MAY_NOT_RUN, "values": values}]))
            self.client.app.state.files.put(db, BytesIO(_name("content").encode()), execution_id=run_id, name=f"{_name('file')}.txt", mime="text/plain",
                                            max_bytes=1000, run_left=1000)
            hour = now.replace(minute=0, second=0, microsecond=0)
            db.add(InsightsRollup(workflow_id=workflow.id, span="hour", bucket_start=hour, succeeded=1, duration_ms=5))
        db.flush()

    def change(self) -> None:
        """People leave groups, lose roles and grants, get others, and one is turned off."""
        with self.database.session() as db:
            keys = db.scalar(select(Group.id).where(Group.name_key == "keys"))
            for table in (GroupMember, ProjectMember, WorkflowMember, CredentialMember):
                for row in db.scalars(select(table)):
                    if self.chance.random() < 0.4 and getattr(row, "group_id", None) != keys:
                        db.delete(row)
            db.flush()
            for user_id in self.members:
                if self.chance.random() < 0.3 and db.get(GroupMember, (self.groups[0], user_id)) is None:
                    db.add(GroupMember(group_id=self.groups[0], user_id=user_id))


@dataclasses.dataclass
class Rights:
    """What somebody may read, from the rows alone. `wide`: by an object's own address, where an admin sees the personal projects
    of others too, which the lists leave out."""

    projects: set[int]
    workflows: set[int]
    credentials: set[int]
    listed_projects: set[int]
    listed_workflows: set[int]


def rights_of(world: World, user_id: int | None, limit: tuple[set[int], set[int]] | None = None) -> Rights:
    """Of a person, or of a service key (None), within a key's choice of projects and workflows."""
    with world.database.session() as db:
        projects = {row.id: row for row in db.scalars(select(Project)) if row.deleted_at is None}
        flows = {row.id: row for row in db.scalars(select(Workflow)) if row.deleted_at is None and row.project_id in projects}
        credentials = [row for row in db.scalars(select(Credential)) if row.project_id in projects]
        groups = {row.group_id for row in db.scalars(select(GroupMember)) if row.user_id == user_id}
        admin = user_id in world.admins

        def mine(row) -> bool:
            return user_id is not None and (row.user_id == user_id or row.group_id in groups)

        roles = {}
        for row in db.scalars(select(ProjectMember)):
            if mine(row):
                roles.setdefault(row.project_id, set()).add(row.role)
        granted = {row.workflow_id for row in db.scalars(select(WorkflowMember)) if mine(row)}
        own = {row.id for row in projects.values() if row.kind == "personal" and row.owner_user_id == user_id and user_id is not None}
        team = {row.id for row in projects.values() if row.kind == "team"}
        listed = team if user_id is None else own | (team if admin else team & set(roles))
        seen = set(projects) if admin else listed
        shared = set()
        for row in db.scalars(select(CredentialMember)):
            one = next((found for found in credentials if found.id == row.credential_id), None)
            if one is None or not mine(row):
                continue
            edits = one.project_id in own or not roles.get(one.project_id, set()).isdisjoint(EDITORS)
            if not (one.created_by == user_id == row.added_by) or admin or edits:  # what a maker gave themself goes with their role
                shared.add(one.id)
        by_project = {row.id for row in credentials if row.project_id in seen}
        found = Rights(set(seen), {number for number, row in flows.items() if row.project_id in seen or number in granted},
                       by_project | shared, set(listed), {number for number, row in flows.items() if row.project_id in listed or number in granted})
        if limit is None:
            return found
        chosen, few = limit
        homes = {flows[number].project_id for number in few if number in flows}
        within = {number for number, row in flows.items() if row.project_id in chosen or number in few}
        found.projects &= chosen | homes
        found.listed_projects &= chosen | homes
        found.workflows &= within
        found.listed_workflows &= within
        found.credentials = {row.id for row in credentials if row.project_id in found.projects and (
            not few or row.project_id in chosen or row.workflow_id in few)}
        return found


def asked(world: World) -> Iterator[tuple[str, str, str, int | None]]:
    """(the route, its address, the kind of what it is of, that one's id) of all there is to ask."""
    with world.database.session() as db:
        projects = list(db.scalars(select(Project.id)))
        flows = list(db.scalars(select(Workflow.id)))
        credentials = list(db.scalars(select(Credential.id)))
        runs = [(run.id, run.workflow_id) for run in db.scalars(select(Execution))]
        files = {run_id: file_id for file_id, run_id in db.execute(text("SELECT id, execution_id FROM run_files"))}
    api = "/api/v1"
    for path in ("/projects", "/workflows", "/tags", "/insights", "/credentials", "/users", "/groups", "/openapi.json"):
        yield f"GET {api}{path}", api + path, "", None
    yield f"GET {api}/projects", f"{api}/projects?all=1", "all", None
    for number in projects:
        yield f"GET {api}/projects/{{project_id}}", f"{api}/projects/{number}", "projects", number
        for path in ("workflows", "tags"):
            yield f"GET {api}/{path}", f"{api}/{path}?project={number}", "projects", number
        yield f"GET {api}/insights", f"{api}/insights?project={number}", "numbers", None
    for number in flows:
        for path in ("", "/definition", "/versions", "/failure-workflows", "/callable-workflows", "/test-webhook", "/runs"):
            yield f"GET {api}/workflows/{{workflow_id}}{path}", f"{api}/workflows/{number}{path}", "workflows", number
        yield f"GET {api}/workflows/{{workflow_id}}/versions/{{number}}", f"{api}/workflows/{number}/versions/1", "workflows", number
        yield f"GET {api}/insights", f"{api}/insights?workflow={number}", "numbers", None
    for run_id, workflow_id in runs:
        yield f"GET {api}/runs/{{run_id}}", f"{api}/runs/{run_id}", "workflows", workflow_id
        yield f"GET {api}/runs/{{run_id}}/steps/{{node_id}}", f"{api}/runs/{run_id}/steps/m", "workflows", workflow_id
        yield f"GET {api}/runs/{{run_id}}/files/{{file_id}}", f"{api}/runs/{run_id}/files/{files[run_id]}", "workflows", workflow_id
    for number in credentials:
        yield f"GET {api}/credentials/{{credential_id}}", f"{api}/credentials/{number}", "credentials", number
    for number in world.groups:
        yield f"GET {api}/groups/{{group_id}}", f"{api}/groups/{number}", "", None


class Told:
    """The names and the numbers that say something of each object, and whose an answer may hold."""

    def __init__(self, world: World) -> None:
        with world.database.session() as db:
            self.project = {row.id: [row.name] if row.kind == "team" else [] for row in db.scalars(select(Project))}
            self.workflow = {row.id: [row.name, row.description, *(tag.name for tag in row.tags if tag.name != "common")]
                             for row in db.scalars(select(Workflow))}
            self.home = {row.id: row.project_id for row in db.scalars(select(Workflow))}
            self.credential = {row.id: [row.name] for row in db.scalars(select(Credential))}
            self.kept_in = {row.id: {str(row.project_id), str(row.workflow_id)} for row in db.scalars(select(Credential))}
            self.runs = {row.id: row.workflow_id for row in db.scalars(select(Execution))}
            for step in db.scalars(select(ExecutionStep)):
                self.workflow[self.runs[step.execution_id]].append(step.input[0]["json"]["said"])
            for run_id, name in db.execute(text("SELECT execution_id, name FROM run_files")):
                self.workflow[self.runs[run_id]].append(name)

    def hidden(self, rights: Rights) -> tuple[set[str], set[str]]:
        """(the names, the numbers) of what somebody with these rights may not see."""
        homes = {self.home[number] for number in rights.workflows}
        names, numbers = set(), set()
        for number, words in self.project.items():
            if number not in rights.projects | homes:  # a workflow given alone says whose project it is of
                names.update(words)
                numbers.add(str(number))
        for number, words in self.workflow.items():
            if number not in rights.workflows:
                names.update(words)
                numbers.add(str(number))
        numbers.update(str(run_id) for run_id, workflow_id in self.runs.items() if workflow_id not in rights.workflows)
        for number, words in self.credential.items():
            if number not in rights.credentials:
                names.update(words)
                numbers.add(str(number))
        # a credential given alone says the numbers of its project and workflow, not their names
        return {name for name in names if name}, numbers.difference(*(self.kept_in[number] for number in rights.credentials))


# where a number of something else stands as the data of a workflow somebody may read: which one it calls
OWN_CONTENT = ("/definition", "/versions/{number}", "/failure-workflows", "/runs/{run_id}")


def leaks(told: tuple[set[str], set[str]], route: str, body: str) -> set[str]:
    names, numbers = told
    found = {name for name in names if name in body}
    body = re.sub(r"\(its run \d+\)", "", body)  # the error of a call says which run failed, for its owner to look at
    return found if route.endswith(OWN_CONTENT) else found | (set(NUMBER.findall(body)) & numbers)


def _get(client, path: str, token: str | None = None):
    return client.get(path, headers={"Authorization": f"Bearer {token}"} if token else {})


def _ids(answer) -> set[int]:
    return {item["id"] for item in answer.json()["items"]}


def check_a_key(world: World, token: str, rights: Rights, scopes: frozenset[str], *, session_user: int | None = None) -> list[str]:
    """What is wrong with what the key reads; compared with the owner's own session when `session_user` is given."""
    wrong, told, client = [], Told(world).hidden(rights), world.client
    answers = {}
    if session_user is not None:
        with world.database.session() as db:
            sign_in(client, db.get(User, session_user))
        answers = {path: _get(client, path) for _route, path, _kind, _number in asked(world)}
        client.cookies.clear()
    routes = set()
    for route, path, kind, number in asked(world):
        routes.add(route)
        answer = _get(client, path, token)
        needed = KEY_ROUTES[route]
        if needed != "any" and "*" not in scopes and needed not in scopes:
            if answer.status_code != 403 or answer.json() != {"error": "forbidden", "missing_scope": needed}:
                wrong.append(f"{path}: {answer.status_code} without {needed}")
            continue
        may = {"projects": rights.projects, "workflows": rights.workflows, "credentials": rights.credentials}
        expected = 200 if kind not in may or number in may[kind] else 404
        if answer.status_code != expected:
            wrong.append(f"{path}: {answer.status_code}, not {expected}")
            continue
        if found := leaks(told, route, answer.text):
            wrong.append(f"{path} tells of {sorted(found)}: {answer.text[:300]}")
        if expected == 200 and path in ("/api/v1/projects", "/api/v1/workflows", "/api/v1/credentials", "/api/v1/projects?all=1"):
            whole = {"/api/v1/projects": rights.listed_projects, "/api/v1/workflows": rights.listed_workflows,
                     "/api/v1/credentials": rights.credentials, "/api/v1/projects?all=1": rights.projects}[path]
            if _ids(answer) != whole:
                wrong.append(f"{path} lists {sorted(_ids(answer))}, not {sorted(whole)}")
        if session_user is not None:
            before = answers[path]
            same = before.status_code == answer.status_code and _still(before) == _still(answer)
            if route.split("/")[3] in ("users", "groups"):  # names only
                same = before.status_code == answer.status_code and _names(before.json()) == answer.json()
            if not same:
                wrong.append(f"{path}: the owner gets {before.status_code} {before.text[:200]}, the key {answer.status_code} {answer.text[:200]}")
    assert routes == set(KEY_ROUTES), "a route of the keys is not asked here"
    return wrong


def _still(answer):
    """What was answered, without the moment it was asked (Insights ends now)."""
    if "/insights" not in str(answer.url) or answer.status_code != 200:
        return answer.content
    return {**answer.json(), "period": None}


def _names(found: dict) -> dict:
    if "items" in found:
        return {**found, "items": [{"id": one["id"], "name": one["name"]} for one in found["items"]]}
    return {"id": found["id"], "name": found["name"]}


def _own_key(world: World, user_id: int, *, scopes=None, limit=((), ())) -> str:
    with world.database.session() as db:
        return api_keys.create_personal(db, db.get(User, user_id), name=_name("key"), scopes=scopes, project_ids=limit[0], workflow_ids=limit[1])[1]


def _choice(world: World, rights: Rights) -> tuple[list[int], list[int]]:
    """Some of the projects and workflows a key may be limited to."""
    projects, flows = sorted(rights.listed_projects), sorted(rights.listed_workflows)
    return (world.chance.sample(projects, min(len(projects), world.chance.randrange(3))),
            world.chance.sample(flows, min(len(flows), world.chance.randrange(1, 4))))


def everything_wrong(client, seed: int, *, rounds: int = 2, **sizes) -> list[str]:
    world = World(client, seed, **sizes)
    everything, wrong, keys = frozenset({"*"}), [], []
    for user_id in world.people:
        keys.append((user_id, _own_key(world, user_id), everything, None))
        areas = world.chance.sample(API_SCOPES, world.chance.randrange(1, len(API_SCOPES)))
        limit = _choice(world, rights_of(world, user_id))
        if limit[0] or limit[1]:
            keys.append((user_id, _own_key(world, user_id, scopes=areas, limit=limit), frozenset(areas), (set(limit[0]), set(limit[1]))))
            keys.append((user_id, _own_key(world, user_id, limit=limit), everything, (set(limit[0]), set(limit[1]))))
    with world.database.session() as db:
        admin, whole = db.get(User, world.admins[0]), rights_of(world, None)
        limit = _choice(world, whole)
        areas = world.chance.sample(API_SCOPES, 3)
        for scopes, chosen in ((["*"], ((), ())), (areas, ((), ())), (["*"], limit)):
            token = api_keys.create_service(db, admin, name=_name("key"), scopes=list(scopes), project_ids=chosen[0], workflow_ids=chosen[1])[1]
            keys.append((None, token, frozenset(scopes), (set(chosen[0]), set(chosen[1])) if chosen[0] or chosen[1] else None))
    for number in range(rounds):
        if number:
            world.change()
        for user_id, token, scopes, limit in keys:
            unlimited = user_id if limit is None and user_id is not None and scopes == everything else None
            wrong += [f"seed {seed}, round {number}, {'service' if user_id is None else user_id} {sorted(scopes)} {limit}: {one}"
                      for one in check_a_key(world, token, rights_of(world, user_id, limit), scopes, session_user=unlimited)]
    with world.database.session() as db:  # turned off, and out of the group that allows keys
        db.get(User, world.members[0]).disabled = True
        db.execute(delete(GroupMember).where(GroupMember.user_id == world.members[1]))
    for user_id, token, _scopes, _limit in keys:
        if user_id in world.members[:2]:
            refused = 401 if user_id == world.members[0] else 403
            wrong += [f"seed {seed}: {path} answers {status} to a key that lost its owner's right" for path in ("/api/v1/projects", "/api/v1/openapi.json")
                      if (status := _get(client, path, token).status_code) != refused]
    return wrong


def test_a_key_reads_what_its_owner_may_and_nothing_else(client):
    assert everything_wrong(client, 7, members=2, teams=1) == []
