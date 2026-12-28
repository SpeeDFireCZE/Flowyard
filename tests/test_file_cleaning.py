# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 90 (the owner, 27. 12. 2026): the files of runs are deleted by themselves, at a run's end or after a time its workflow
says, and by an admin. A file goes only when nobody needs it any more; its row stays and says that it went."""
from __future__ import annotations

import io
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select

from flowyard import workflow_versions, workflows
from flowyard.files import DiskFileStore
from flowyard.models import AuditEvent, Execution, ExecutionStep, PinnedStep, RunFile, Workflow, WorkflowVersion, utcnow
from flowyard.runs import file_cleaning, records, run_files, upkeep
from tests._engine import definition, edge, fields, node
from tests._world import API, add_user, sign_in
from tests.test_calls import called, run_now
from tests.test_run_records import DEFINITION
from tests.test_run_to_a_step import start

HOUR, DAY = timedelta(hours=1), timedelta(days=1)


@pytest.fixture
def store(tmp_path):
    return DiskFileStore(tmp_path / "files")


@pytest.fixture
def made(database, store):
    return Made(database, store)


class Made:
    """Workflows and their runs with a file each, made as a test needs them."""

    def __init__(self, database, store):
        self.database, self.store = database, store
        with database.session() as db:
            self.user = add_user(db, "Fiona", "admin")

    def workflow(self, kept_hours=None):
        with self.database.session() as db:
            found = workflows.create(db, self.user, name="Files")
            found.files_kept_hours = kept_hours
            return found.id

    def run(self, workflow_id, *, ended=HOUR, status="success", environment="production", size=5, **more):
        """(the run's id, its file's id)."""
        now = utcnow()
        with self.database.session() as db:
            run = records.create(db, workflow=db.get(Workflow, workflow_id), environment=environment, trigger_type="manualTrigger",
                                 start_node_id="a", definition=DEFINITION, version_number=None, triggered_by=None)
            run.status, run.finished_at = status, now - ended if status in ("success", "error", "canceled") else None
            for name, value in more.items():
                setattr(run, name, value)
            db.flush()
            ref = self.store.put(db, io.BytesIO(b"x" * size), execution_id=run.id, name=f"{run.id}.bin", mime="application/octet-stream",
                                 max_bytes=10**9, run_left=10**9)
            db.get(RunFile, ref.id).created_at = now - ended
            return run.id, ref.id

    def there(self, *files):
        """Which of (run, file) are on the disk; and what the rows say is the same."""
        found = []
        for run_id, file_id in files:
            on_disk = (self.store.root / str(run_id) / file_id).exists()
            with self.database.session() as db:
                assert (db.get(RunFile, file_id).deleted_at is None) == on_disk
            found.append(on_disk)
        return found


def test_each_workflow_deletes_after_its_own_time(database, store, made):
    at_once, in_two_days, never = made.workflow(0), made.workflow(48), made.workflow()
    files = [made.run(at_once, ended=timedelta(minutes=1)), made.run(in_two_days, ended=HOUR), made.run(in_two_days, ended=3 * DAY), made.run(never, ended=20 * DAY)]
    assert file_cleaning.delete_due(database, store, utcnow()) == (2, 10)
    assert made.there(*files) == [False, True, False, True]
    assert file_cleaning.delete_due(database, store, utcnow()) == (0, 0)


def test_a_run_of_the_editor_keeps_its_files_for_an_hour(database, store, made):
    """The editor tries the next step with the data of the last run."""
    workflow = made.workflow(0)
    files = [made.run(workflow, ended=timedelta(minutes=50), environment="uat"), made.run(workflow, ended=timedelta(minutes=70), environment="uat")]
    file_cleaning.delete_due(database, store, utcnow())
    assert made.there(*files) == [True, False]


@pytest.mark.parametrize("status", ["queued", "running", "waiting"])
def test_a_run_that_has_not_ended_keeps_them(database, store, made, status):
    workflow = made.workflow(0)
    file = made.run(workflow, status=status)
    file_cleaning.delete_due(database, store, utcnow())
    assert file_cleaning.delete_chosen(database, store, [file[1]], utcnow()) == (0, 0) and made.there(file) == [True]


def test_a_called_run_keeps_them_until_the_run_that_called_it_ends(database, store, made):
    """The run that called it takes the files it gave once it has ended."""
    called, calling = made.workflow(0), made.workflow()
    parent = made.run(calling, status="running")
    child = made.run(called, parent_execution_id=parent[0])
    file_cleaning.delete_due(database, store, utcnow())
    assert made.there(child) == [True]
    with database.session() as db:
        db.get(Execution, parent[0]).status = "success"
    file_cleaning.delete_due(database, store, utcnow())
    assert made.there(child, parent) == [False, True]


def test_at_the_end_of_a_run_its_files_go_and_those_of_the_runs_it_called(database, store, made):
    called, calling, other = made.workflow(0), made.workflow(0), made.workflow(0)
    parent = made.run(calling, ended=timedelta(0))
    children = [made.run(called, ended=timedelta(0), parent_execution_id=parent[0]) for _ in range(2)]
    elsewhere = made.run(other, ended=timedelta(0))
    assert file_cleaning.after_a_run(database, store, parent[0], utcnow()) == (3, 15)
    assert made.there(parent, *children, elsewhere) == [False, False, False, True]
    kept = made.run(made.workflow(1), ended=timedelta(0))
    assert file_cleaning.after_a_run(database, store, kept[0], utcnow()) == (0, 0) and made.there(kept) == [True]


def test_what_is_pinned_in_the_editor_stays(database, store, made):
    workflow = made.workflow(0)
    pinned, other = made.run(workflow, environment="uat", ended=2 * HOUR), made.run(workflow, environment="uat", ended=2 * HOUR)
    with database.session() as db:
        db.add(PinnedStep(workflow_id=workflow, node_id="a", outputs={"main": [{"json": {}, "binary": {"file": {"id": pinned[1]}}}]},
                          pinned_by=made.user.id, pinned_at=utcnow()))
    file_cleaning.delete_due(database, store, utcnow())
    assert made.there(pinned, other) == [True, False]


def test_a_run_that_ends_leaves_what_is_pinned(database, store, made):
    """The workflow deletes at the end of a run; the outputs pinned in its editor hold a file of the run it called."""
    parent, child = made.workflow(0), made.workflow(0)
    calling, plain = made.run(parent), None
    held, plain = made.run(child, parent_execution_id=calling[0]), made.run(child, parent_execution_id=calling[0])
    with database.session() as db:
        db.add(PinnedStep(workflow_id=child, node_id="a", outputs={"main": [{"json": {}, "binary": {"doc": {"id": held[1]}}}]}, pinned_by=made.user.id, pinned_at=utcnow()))
    assert file_cleaning.after_a_run(database, store, calling[0], utcnow())[0] == 2
    assert made.there(calling, held, plain) == [False, True, False]


def test_the_rest_of_the_upkeep_goes_on_without_the_files(database, store, made, monkeypatch, caplog):
    def broken(*_given):
        raise OSError("the disk is gone")

    done = []
    monkeypatch.setattr(file_cleaning, "delete_due", broken)
    monkeypatch.setattr(upkeep, "delete_old_versions", lambda _database: done.append("versions"))
    monkeypatch.setattr(upkeep.insights, "merge_old", lambda _database, _now: done.append("insights"))
    _gone, failed = upkeep.tidy(database, store, utcnow())
    assert failed == ["files"] and done == ["versions", "insights"] and "could not be deleted" in caplog.text


def test_an_admin_deletes_chosen_ones_and_those_nobody_worked_with(database, store, made):
    workflow = made.workflow()
    files = [made.run(workflow, ended=age, size=size) for age, size in ((40 * DAY, 100), (40 * DAY, 10), (2 * DAY, 1))]
    with database.session() as db:
        db.get(RunFile, files[1][1]).last_used_at = utcnow() - DAY  # old, but somebody took it yesterday
    now = utcnow()
    assert file_cleaning.unused(database, 30, now) == (1, 100)
    assert file_cleaning.delete_unused(database, store, 30, now) == (1, 100) and made.there(*files) == [False, True, True]
    assert file_cleaning.delete_chosen(database, store, [files[2][1], files[0][1], "no such file"], now) == (1, 1)
    assert made.there(*files) == [False, True, False]


def test_thousands_go_in_parts(database, store, made, monkeypatch):
    monkeypatch.setattr(file_cleaning, "BATCH", 4)
    workflow = made.workflow(0)
    files = [made.run(workflow) for _ in range(11)]
    assert file_cleaning.delete_due(database, store, utcnow()) == (11, 55) and not any(made.there(*files))


def test_one_that_stays_on_the_disk_is_not_said_to_be_gone(database, store, made, monkeypatch, caplog):
    workflow = made.workflow(0)
    stuck, other = sorted([made.run(workflow), made.run(workflow)], key=lambda one: one[1])
    take_off = store.take_off

    def refused(run_id, file_id):
        if file_id == stuck[1]:
            raise PermissionError(13, "Permission denied", str(store.root / str(run_id) / file_id))
        take_off(run_id, file_id)

    monkeypatch.setattr(store, "take_off", refused)
    assert file_cleaning.delete_due(database, store, utcnow()) == (1, 5) and made.there(stuck, other) == [True, False]
    assert "could not be deleted" in caplog.text


def test_a_file_somebody_took_off_the_disk_already_is_gone(database, store, made):
    file = made.run(made.workflow(0))
    (store.root / str(file[0]) / file[1]).unlink()
    assert file_cleaning.delete_due(database, store, utcnow()) == (1, 5) and made.there(file) == [False]


def test_deleted_files_take_no_room_and_no_other_run_gets_them(database, store, made):
    file = made.run(made.workflow(0))
    file_cleaning.delete_due(database, store, utcnow())
    with database.session() as db:
        assert store.used_bytes(db) == 0
        with pytest.raises(FileNotFoundError):
            run_files.given(db, store, {file[1]}, into=file[0], where=Execution.id == file[0], file_max=10**9, left=10**9)


def test_the_upkeep_looks_for_them(database, store, made):
    file = made.run(made.workflow(0))
    upkeep.tidy(database, store, utcnow())
    assert made.there(file) == [False]


# --- whole runs, as a worker runs them --------------------------------------------------------------------------------

WRITES = [node("s", "set", "List", fields(("n", "{{ 3 }}")), 200), node("t", "toFile", "File", {"format": "json", "file_name": "one.json"}, 400)]


def _in_production(client, people, workflow_id, content, kept_hours):
    """The workflow in production with this content, its files kept so long."""
    with client.app.state.database.session() as db:
        found = db.get(Workflow, workflow_id)
        found.files_kept_hours = kept_hours
        newest = db.scalar(select(func.max(WorkflowVersion.number)).where(WorkflowVersion.workflow_id == workflow_id))
        workflow_versions.save(db, people["mia"], workflow_id, target="production", base_version=newest, definition=content)
        found.production_active = True


def _ran(client, people, workflow_id, content, environment="production"):
    """(how the run ended, its steps, its files' rows by their run)."""
    run_id = start(client, people["mia"], workflow_id, content)
    with client.app.state.database.session() as db:
        db.get(Execution, run_id).environment = environment
    status, steps = run_now(client, run_id)
    with client.app.state.database.session() as db:
        return status, steps, list(db.scalars(select(RunFile).order_by(RunFile.execution_id, RunFile.created_at)))


def _on_disk(client, row):
    return (client.app.state.files.root / str(row.execution_id) / row.id).exists()


def test_the_files_go_as_soon_as_a_run_in_production_ends(world):
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES, node("r", "fromFile", "Read", {"format": "json"}, 600)],
                      [edge("m", "s"), edge("s", "t"), edge("t", "r")])
    _in_production(client, people, ids["Invoices"], flow, 0)
    status, steps, [row] = _ran(client, people, ids["Invoices"], flow)
    assert status == "success" and steps["r"].outputs["main"][0]["json"] == {"n": 3}  # read before it went
    assert row.deleted_at is not None and not _on_disk(client, row)
    assert row.last_used_at is not None and row.created_at <= row.last_used_at <= row.deleted_at
    status, _steps, rows = _ran(client, people, ids["Invoices"], flow, environment="uat")
    assert rows[-1].deleted_at is None and _on_disk(client, rows[-1])


def test_they_go_too_when_the_run_fails(world):
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES, node("x", "stopAndError", "Stop", {"message": "no"}, 600)],
                      [edge("m", "s"), edge("s", "t"), edge("t", "x")])
    _in_production(client, people, ids["Invoices"], flow, 0)
    status, _steps, [row] = _ran(client, people, ids["Invoices"], flow)
    assert status == "error" and row.deleted_at is not None and not _on_disk(client, row)


def test_a_called_run_s_files_go_once_the_calling_run_took_them(world):
    client, people, ids = world
    inner = definition([node("c", "calledByWorkflow", "Called", {"callers": "project"}), WRITES[1]], [edge("c", "t")])
    target = called(client, people, ids, "Writes", inner["nodes"], inner["edges"])
    _in_production(client, people, target, inner, 0)
    outer = definition([node("m", "manualTrigger", "Start"), node("r", "runWorkflow", "Run", {"workflow": target, "send": "all", "wait": True}, 200),
                        node("f", "fromFile", "Read", {"format": "json"}, 400)], [edge("m", "r"), edge("r", "f")])
    status, steps, rows = _ran(client, people, ids["Invoices"], outer)
    assert status == "success" and steps["f"].outputs["main"][0]["json"] == {}
    [theirs] = [row for row in rows if row.deleted_at is not None]
    [ours] = [row for row in rows if row.deleted_at is None]
    assert not _on_disk(client, theirs) and _on_disk(client, ours) and theirs.last_used_at is not None  # the calling run took it


def test_a_download_is_work_with_a_file_and_a_picture_shown_is_not(world):
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES], [edge("m", "s"), edge("s", "t")])
    _status, _steps, [row] = _ran(client, people, ids["Invoices"], flow, environment="uat")
    sign_in(client, people["mia"])
    address = f"/workflows/{ids['Invoices']}/runs/{row.execution_id}/files/{row.id}"

    def used():
        with client.app.state.database.session() as db:
            return db.get(RunFile, row.id).last_used_at

    assert client.get(f"{address}?inline=1").status_code == 200 and used() is None
    assert client.get(address).status_code == 200
    first = used()
    assert first is not None and client.get(address).status_code == 200 and used() == first  # once a minute is enough
    with client.app.state.database.session() as db:
        db.get(RunFile, row.id).last_used_at = first - timedelta(minutes=2)
    client.get(f"/api/v1/runs/{row.execution_id}/files/{row.id}")
    assert used() > first - timedelta(minutes=1)
    file_cleaning.delete_chosen(client.app.state.database, client.app.state.files, [row.id], utcnow() + HOUR)
    assert client.get(address).status_code == 404


def test_who_took_a_file_out_of_a_run_is_in_the_audit_log(world):
    """The owner, 28. 12.: an admin of the instance opens any run, as somebody has to look after the flow of a person who left.
    It leaves a trace, as with everybody; a picture the page shows by itself is none, and who sees no such run takes nothing."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES], [edge("m", "s"), edge("s", "t")])
    _status, _steps, [row] = _ran(client, people, ids["Invoices"], flow, environment="uat")
    page, api = f"/workflows/{ids['Invoices']}/runs/{row.execution_id}/files/{row.id}", f"/api/v1/runs/{row.execution_id}/files/{row.id}"
    for person, addresses, answer in (("mia", (f"{page}?inline=1", page), 200), ("admin", (api,), 200), ("otto", (page, api), 404)):
        sign_in(client, people[person])
        assert [client.get(address).status_code for address in addresses] == [answer] * len(addresses), person
    with client.app.state.database.session() as db:
        told = db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.run_file_downloaded").order_by(AuditEvent.id)).all()
        assert [(one.actor_id, one.target_type, one.target_id, one.details) for one in told] == [
            (people[person].id, "workflow", str(ids["Invoices"]), {"run": row.execution_id, "file": row.id}) for person in ("mia", "admin")]
        assert all(one.ip for one in told)


def test_a_run_says_when_a_file_was_worked_with_and_that_it_is_deleted(world):
    """In the API, which the editor draws a step from, and on the run's page without JavaScript; the run keeps its name and size."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES, node("r", "fromFile", "Read", {"format": "json"}, 600)],
                      [edge("m", "s"), edge("s", "t"), edge("t", "r")])
    _status, _steps, [row] = _ran(client, people, ids["Invoices"], flow, environment="uat")
    sign_in(client, people["mia"])
    data, page = f"/api/v1/runs/{row.execution_id}/steps/t", f"/workflows/{ids['Invoices']}/runs/{row.execution_id}?step=t"

    def seen():
        [ref] = client.get(data).json()["outputs"]["main"][0]["binary"].values()
        return ref

    ref = seen()
    assert (ref["name"], ref["deleted_at"]) == ("one.json", None) and ref["last_used_at"] == row.last_used_at.isoformat()
    assert client.get(f"/api/v1/runs/{row.execution_id}/steps/r").json()["input"][0]["binary"]["data"]["last_used_at"] == ref["last_used_at"]
    shown = client.get(page).text
    assert f"/files/{row.id}" in shown and "last worked with just now" in shown
    file_cleaning.delete_chosen(client.app.state.database, client.app.state.files, [row.id], utcnow() + HOUR)
    ref = seen()
    assert ref["name"] == "one.json" and ref["size"] == row.size and ref["deleted_at"] is not None
    shown = client.get(page).text
    assert f"/files/{row.id}" not in shown and "one.json" in shown and "deleted just now" in shown


GONE = "The file “{name}” of the item is gone."


def _read_it(client, people, ids, flow, **how):
    """(how a run of the editor ended, why, its steps)."""
    run_id = start(client, people["mia"], ids["Invoices"], flow, **how)
    status, steps = run_now(client, run_id)
    with client.app.state.database.session() as db:
        return status, db.get(Execution, run_id).error_message, steps


def test_run_this_step_takes_the_last_run_s_data_though_their_file_is_deleted(world):
    """Nothing before the step runs again, no call goes out twice and what the form sent stays; only a step that reads the file
    says that it is gone (review of plan 90)."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES, node("say", "set", "Say", fields(("said", "{{ json.items }}")), 600), node("r", "fromFile", "Read", {"format": "json"}, 600, 200)],
                      [edge("m", "s"), edge("s", "t"), edge("t", "say"), edge("t", "r")])
    _status, _steps, [row] = _ran(client, people, ids["Invoices"], flow, environment="uat")
    file_cleaning.delete_chosen(client.app.state.database, client.app.state.files, [row.id], utcnow() + HOUR)
    status, _why, steps = _read_it(client, people, ids, flow, stop_at="say", reuse_run=row.execution_id)
    assert status == "success" and steps["say"].outputs["main"][0]["json"]["said"] == 1 and all(steps[name].reused for name in ("m", "s", "t"))
    status, why, steps = _read_it(client, people, ids, flow, stop_at="r", reuse_run=row.execution_id)
    assert (status, why) == ("error", GONE) and all(steps[name].reused for name in ("m", "s", "t"))


def test_a_pinned_output_whose_file_is_deleted_works_until_somebody_reads_it(world):
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES, node("say", "set", "Say", fields(("said", "{{ json.items }}")), 600), node("r", "fromFile", "Read", {"format": "json"}, 600, 200)],
                      [edge("m", "s"), edge("s", "t"), edge("t", "say"), edge("t", "r")])
    _status, steps, [row] = _ran(client, people, ids["Invoices"], flow, environment="uat")
    file_cleaning.delete_chosen(client.app.state.database, client.app.state.files, [row.id], utcnow() + HOUR)
    pinned = {"t": steps["t"].outputs}
    assert _read_it(client, people, ids, flow, stop_at="say", pinned=pinned)[0] == "success"
    assert _read_it(client, people, ids, flow, pinned=pinned)[:2] == ("error", GONE)


def test_a_pinned_file_outlives_the_run_to_a_step_that_made_it(world):
    """A newer run to a step takes the place of the older one, whose pinned file went with it: pinned, it worked once."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES, node("r", "fromFile", "Read", {"format": "json"}, 600)],
                      [edge("m", "s"), edge("s", "t"), edge("t", "r")])
    _status, _why, steps = _read_it(client, people, ids, flow, stop_at="t")
    with client.app.state.database.session() as db:
        db.add(PinnedStep(workflow_id=ids["Invoices"], node_id="t", outputs=steps["t"].outputs, pinned_by=people["mia"].id, pinned_at=utcnow()))
    for _again in range(3):
        assert _read_it(client, people, ids, flow, stop_at="r", pinned={"t": steps["t"].outputs})[0] == "success"
        upkeep.tidy(client.app.state.database, client.app.state.files, utcnow())
    with client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).select_from(Execution).where(Execution.debug.is_(True))) == 2  # the one it is of, and the newest
        db.execute(delete(PinnedStep))
    upkeep.tidy(client.app.state.database, client.app.state.files, utcnow())
    with client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).select_from(Execution).where(Execution.debug.is_(True))) == 1


def test_a_pin_keeps_of_a_file_only_what_it_is(world):
    """The editor pins what it was given: when a file was worked with is no part of it."""
    client, people, ids = world
    sign_in(client, people["mia"])
    ref = {"id": "a" * 22, "name": "one.json", "mime": "application/json", "size": 3, "sha256": "0" * 64}
    sent = {"main": [{"json": {}, "binary": {"data": {**ref, "last_used_at": "2026-12-27T10:00:00+00:00", "deleted_at": None}}}]}
    assert client.put(f"/api/v1/workflows/{ids['Invoices']}/pins/a", json={"outputs": sent}, headers=API).status_code < 300
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins").json()["pins"]["a"] == {"main": [{"json": {}, "binary": {"data": ref}}]}
    for odd in ({"id": ["x"]}, {"id": 5}, {}, None, "x"):  # what is no file is no pin
        sent = {"main": [{"json": {}, "binary": {"a": odd, "b": ref}}]}
        assert client.put(f"/api/v1/workflows/{ids['Invoices']}/pins/a", json={"outputs": sent}, headers=API).status_code == 422, odd


def test_a_run_s_page_stands_a_reference_that_is_none(world):
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), *WRITES], [edge("m", "s"), edge("s", "t")])
    _status, _steps, [row] = _ran(client, people, ids["Invoices"], flow, environment="uat")
    with client.app.state.database.session() as db:
        step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == row.execution_id, ExecutionStep.node_id == "t"))
        step.outputs = {"main": [{"json": {}, "binary": {"a": {"id": ["x"]}, "b": "x", "c": {}}}]}
    sign_in(client, people["mia"])
    assert client.get(f"/workflows/{ids['Invoices']}/runs/{row.execution_id}?step=t").status_code == 200
    assert client.get(f"/api/v1/runs/{row.execution_id}/steps/t").status_code == 200
