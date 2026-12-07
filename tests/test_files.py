# SPDX-License-Identifier: AGPL-3.0-or-later
"""The store of the files runs carry (design of runs, B12; plan 12, Task 2)."""
from __future__ import annotations

import hashlib
import io
import os
import time

import pytest
from sqlalchemy import func, select

from flowyard import trash, workflows
from flowyard.files import DiskFileStore, FileRef, FileTooLarge, RunFilesFull
from flowyard.models import RunFile, Workflow, utcnow
from flowyard.runs import records
from tests._world import add_user
from tests.test_run_records import DEFINITION


@pytest.fixture
def run(database):
    with database.session() as db:
        user = add_user(db, "Fiona", "admin")
        workflow = workflows.create(db, user, name="Files")
        execution = records.create(db, workflow=workflow, environment="uat", trigger_type="manualTrigger",
                                   start_node_id="a", definition=DEFINITION, version_number=None,
                                   triggered_by=user.id)
        return user, workflow.id, execution.id


def _age(folder, hours=2):
    """Make a run's folder older, as the sweep takes only folders older than an hour."""
    then = time.time() - hours * 3600
    os.utime(folder, (then, then))


@pytest.fixture
def store(tmp_path):
    return DiskFileStore(tmp_path / "files")


def test_a_stream_is_stored_with_its_size_and_sum_and_read_back(database, run, store):
    _user, _workflow_id, run_id = run
    content = os.urandom(3 * 2**20)
    with database.session() as db:
        ref = store.put(db, io.BytesIO(content), execution_id=run_id, name="photo.png", mime="image/png",
                        max_bytes=10 * 2**20, run_left=10 * 2**20)
    assert (ref.name, ref.mime, ref.size, ref.sha256) == ("photo.png", "image/png", len(content),
                                                          hashlib.sha256(content).hexdigest())
    assert FileRef.from_json(ref.to_json()) == ref
    with store.open(run_id, ref.id) as handle:
        assert handle.read() == content
    with database.session() as db:
        assert db.get(RunFile, ref.id).size == len(content)
        assert store.used_bytes(db) == len(content)


@pytest.mark.parametrize(("max_bytes", "run_left", "error"), [(1000, 10**9, FileTooLarge), (10**9, 1000, RunFilesFull)])
def test_a_file_over_a_cap_leaves_nothing_behind(database, run, store, max_bytes, run_left, error):
    _user, _workflow_id, run_id = run
    with database.session() as db, pytest.raises(error):
        store.put(db, io.BytesIO(b"x" * 5000), execution_id=run_id, name="big.bin", mime="application/octet-stream",
                  max_bytes=max_bytes, run_left=run_left)
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(RunFile)) == 0
    assert not any(path.is_file() for path in store.root.rglob("*"))


@pytest.mark.parametrize("name", ["../../etc/passwd", 'a"b\r\nc.html', "‮gnp.exe", "", "x" * 400])
def test_a_name_is_only_a_name_never_a_path(database, run, store, name):
    _user, _workflow_id, run_id = run
    with database.session() as db:
        ref = store.put(db, io.BytesIO(b"data"), execution_id=run_id, name=name, mime="text/plain",
                        max_bytes=100, run_left=100)
    files = [path for path in store.root.rglob("*") if path.is_file()]
    assert files == [store.root / str(run_id) / ref.id]
    assert ref.name and len(ref.name) <= 255 and "\r" not in ref.name and "\n" not in ref.name


def test_a_purged_workflow_takes_its_files_off_the_disk(database, run, store):
    user, workflow_id, run_id = run
    with database.session() as db:
        ref = store.put(db, io.BytesIO(b"data"), execution_id=run_id, name="a.txt", mime="text/plain",
                        max_bytes=100, run_left=100)
    with database.session() as db:
        db.get(Workflow, workflow_id).deleted_at = utcnow()
    with database.session() as db:
        trash.purge(db, user, "workflow", workflow_id)
    _age(store.root / str(run_id))
    with database.session() as db:
        assert store.sweep(db) == 1
    assert not (store.root / str(run_id) / ref.id).exists() and not (store.root / str(run_id)).exists()


def test_the_trash_cleaner_sweeps_the_files_of_runs_that_are_gone(database, run, tmp_path):
    _user, workflow_id, run_id = run
    store = DiskFileStore(tmp_path / "files")
    with database.session() as db:
        store.put(db, io.BytesIO(b"data"), execution_id=run_id, name="a.txt", mime="text/plain", max_bytes=100,
                  run_left=100)
    with database.session() as db:
        db.delete(db.get(Workflow, workflow_id))
    _age(store.root / str(run_id))
    trash.TrashCleaner(database, store)._round()
    assert not (store.root / str(run_id)).exists()


def test_the_sweep_leaves_a_young_folder_whose_run_is_not_there_yet(database, store):
    """Review of plan 12, M8: a webhook (plan 13) stores the files of its call while it makes the run."""
    young = store.root / "999"
    young.mkdir(parents=True)
    (young / "f").write_bytes(b"x")
    with database.session() as db:
        assert store.sweep(db) == 0
    _age(young)
    with database.session() as db:
        assert store.sweep(db) == 1


def test_a_missing_file_never_tells_where_the_data_live(store, tmp_path):
    """Review of plan 19: the error went to the run's page as "broke unexpectedly: … /…/data/files/2/…"."""
    with pytest.raises(FileNotFoundError) as missing:
        store.open(7, "abcdef")
    assert str(tmp_path) not in str(missing.value)
