# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 49, Task 4: a request of the kind form (Approval's request, link and waiting, with a form): it keeps its form,
takes one fill, wakes its run, and its wake gives the values."""
from __future__ import annotations

from sqlalchemy import select

from flowyard.models import Approval, Execution, utcnow
from flowyard.runs import approvals
from tests.test_run_upkeep import made, make_run  # noqa: F401 - a fixture

FORM = {"title": "Your address", "description": "", "send_label": "",
        "fields": [{"kind": "text", "label": "City", "name": "city", "required": True, "hint": "", "options": []}]}


def _open(database, run_id):
    with database.session() as db:
        return approvals.open(db, run_id, "f", mode="link", approvers=[], comment_on=False, valid_for=None,
                              remind_after=None, now=utcnow(), title="Fill it", kind="form", form=FORM)


def test_a_form_request_keeps_its_form_and_takes_one_fill(database, made):  # noqa: F811
    run_id = make_run(database, made[1], status="waiting")
    token = _open(database, run_id)
    with database.session() as db:
        request = approvals.by_token(db, token)
        assert request.kind == "form" and request.form == FORM
        assert approvals.fill(db, request.id, values={"city": "Brno"}, by="anyone with the link", now=utcnow())
        assert not approvals.fill(db, request.id, values={"city": "Praha"}, by="x", now=utcnow())
    with database.session() as db:
        found = db.scalar(select(Approval).where(Approval.execution_id == run_id))
        assert found.values == {"city": "Brno"} and found.answer == "filled" and found.state == "answered"
        assert db.get(Execution, run_id).status == "queued"


def test_its_wake_gives_the_values(database, made):  # noqa: F811
    run_id = make_run(database, made[1], status="waiting")
    token = _open(database, run_id)
    with database.session() as db:
        request = approvals.by_token(db, token)
        approvals.fill(db, request.id, values={"city": "Brno"}, by="Ada", now=utcnow())
    with database.session() as db:
        wake = approvals.wake_of(approvals.by_token(db, token))
        assert wake["reason"] == "answered" and wake["answer"] == "filled" and wake["values"] == {"city": "Brno"}
        assert wake["by"] == "Ada"


def test_an_approval_stays_an_approval(database, made):  # noqa: F811
    run_id = make_run(database, made[1], status="waiting")
    with database.session() as db:
        token = approvals.open(db, run_id, "a", mode="link", approvers=[], comment_on=False, valid_for=None,
                               remind_after=None, now=utcnow())
        request = approvals.by_token(db, token)
        assert request.kind == "approval" and request.form is None and approvals.wake_of(request)["values"] is None
