# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Files (plan 90, task 4): how much room the files of runs take, which are the largest, the oldest and the longest
unused, and deleting them; never opening one (the owner, 27. 12. 2026: only cleaning)."""
from __future__ import annotations

import io
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from flowyard.models import AuditEvent, RunFile, Workflow, utcnow
from flowyard.runs import records
from flowyard.web.settings import files as files_page
from tests._world import sign_in
from tests.test_run_records import DEFINITION
from tests.test_settings_users import build_settings_world, page_of, post, redirected, text_of

DAY = timedelta(days=1)


@pytest.fixture
def world(client):
    people, ids = build_settings_world(client.app.state.database)
    return people, ids


def file(client, workflow_id, name, size, *, came=DAY, used=None, status="success"):
    """A file of a run of its own; its row's id."""
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, workflow_id), environment="production", trigger_type="manualTrigger", start_node_id="a",
                             definition=DEFINITION, version_number=None, triggered_by=None)
        run.status, run.finished_at = status, utcnow() - came
        db.flush()
        ref = client.app.state.files.put(db, io.BytesIO(b"x" * size), execution_id=run.id, name=name, mime="application/pdf", max_bytes=10**9, run_left=10**9)
        row = db.get(RunFile, ref.id)
        row.created_at, row.last_used_at = utcnow() - came, None if used is None else utcnow() - used
        return ref.id


def send(client, path, **data):
    return post(client, f"/settings/files/{path}", data)


def there(client, *ids):
    with client.app.state.database.session() as db:
        return [db.get(RunFile, one).deleted_at is None for one in ids]


def rows(page):
    return [text_of(row) for row in page.find("tr") if "data-file-row" in row.attrs]


def test_the_largest_the_oldest_and_the_longest_unused_come_first(client, world):
    people, ids = world
    file(client, ids["Invoices"], "large.pdf", 3000, came=2 * DAY)
    file(client, ids["Notes"], "old.pdf", 10, came=90 * DAY, used=DAY)
    file(client, ids["Invoices"], "unused.pdf", 200, came=40 * DAY)
    sign_in(client, people["admin"])
    for order, first in (("", "large.pdf"), ("&order=oldest", "old.pdf"), ("&order=unused", "unused.pdf"), ("&order=odd", "large.pdf")):
        page = page_of(client, "/settings?section=files" + order)
        assert first in rows(page)[0] and len(rows(page)) == 3, order
    page = page_of(client, "/settings?section=files")
    assert "2.9 kB" in rows(page)[0] and "Invoices" in rows(page)[0] and "2 days ago" in rows(page)[0] and "Not yet" in rows(page)[0]
    assert "yesterday" in rows(page)[2] and "3.1 kB" in text_of(page.find("section", id="files")[0])


def test_nothing_there_opens_a_file_or_leads_to_its_run(client, world):
    people, ids = world
    one = file(client, ids["Invoices"], "contract.pdf", 10)
    sign_in(client, people["admin"])
    page = client.get("/settings?section=files").text
    card = page[page.index('id="files"'):]
    with client.app.state.database.session() as db:
        run_id = db.get(RunFile, one).execution_id
    assert "contract.pdf" in card and f"run {run_id}" in card and f"/files/{one}" not in page
    assert not re.findall(r'(?:href|src)="(/(?!settings)[^"]*)"', card[:card.index("</main>")]), "it leads out of the settings"


def test_chosen_ones_go_after_a_question(client, world):
    people, ids = world
    first, second, third = (file(client, ids["Invoices"], f"{name}.pdf", 1000) for name in ("a", "b", "c"))
    sign_in(client, people["admin"])
    asked = send(client, "delete", file=[first, third])
    assert asked.status_code == 200 and there(client, first, second, third) == [True] * 3
    assert "Delete 2 files (2 kB)?" in re.sub(r"<[^>]+>", "", asked.text) or "Delete 2 files (2.0 kB)?" in re.sub(r"<[^>]+>", "", asked.text)
    assert 'class="dialog dialog-narrow is-open"' in asked.text or "is-open" in asked.text
    assert redirected(send(client, "delete", file=[first, third], sure="1"), "/settings?section=files&saved=files_deleted")
    assert there(client, first, second, third) == [False, True, False] and len(rows(page_of(client, "/settings?section=files"))) == 1
    with client.app.state.database.session() as db:
        [told] = db.scalars(select(AuditEvent).where(AuditEvent.action == "files.deleted"))
        assert told.details == {"files": 2, "bytes": 2000} and told.actor_id == people["admin"].id


def test_the_question_and_the_answer_stay_at_the_same_place_of_the_list(client, world, monkeypatch):
    """The ticks and the page of the list are there after Cancel, and the list's order after it is done."""
    people, ids = world
    monkeypatch.setattr(files_page, "PAGE", 2)
    made = [file(client, ids["Invoices"], f"{number}.pdf", 10, came=(9 - number) * DAY) for number in range(5)]
    sign_in(client, people["admin"])
    asked = post(client, "/settings/files/delete?order=oldest&page=2", {"file": [made[2]]}).text
    assert "2.pdf" in asked and "3.pdf" in asked and "0.pdf" not in asked and "Page 2 of 3" in asked
    assert "checked" in re.search(rf'<input[^>]*value="{re.escape(made[2])}"[^>]*aria-label[^>]*>', asked).group(0)
    assert "checked" not in re.search(rf'<input[^>]*value="{re.escape(made[3])}"[^>]*aria-label[^>]*>', asked).group(0)
    assert 'action="/settings/files/delete?order=oldest&amp;page=2"' in asked
    done = post(client, "/settings/files/delete?order=oldest&page=2", {"file": [made[2]], "sure": "1"})
    assert redirected(done, "/settings?section=files&order=oldest&page=2&saved=files_deleted")


def test_nothing_chosen_and_what_is_gone_already_say_so(client, world):
    people, ids = world
    one = file(client, ids["Invoices"], "a.pdf", 10)
    sign_in(client, people["admin"])
    assert "Choose the files first." in send(client, "delete").text
    assert redirected(send(client, "delete", file=[one], sure="1"), "/settings?section=files&saved=files_deleted")
    assert "There is nothing to delete." in send(client, "delete", file=[one, "' OR 1=1", "\x00"]).text
    assert redirected(send(client, "delete", file=[one], sure="1"), "/settings?section=files&saved=nothing_changed")


def test_those_nobody_worked_with_go_after_a_question_that_counts_them(client, world):
    people, ids = world
    old, used, young = file(client, ids["Invoices"], "old.pdf", 5000, came=40 * DAY), file(client, ids["Invoices"], "used.pdf", 10, came=40 * DAY, used=DAY), \
        file(client, ids["Invoices"], "young.pdf", 10)
    sign_in(client, people["admin"])
    for wrong in ("", "0", "3651", "x"):
        refused = send(client, "delete-unused", days=wrong)
        assert refused.status_code == 422 and 'aria-invalid="true"' in re.search(r'<input[^>]*id="field-days"[^>]*>', refused.text).group(0)
    asked = send(client, "delete-unused", days="30").text
    assert "Delete 1 file (4.9 kB) nobody has worked with for 30 days?" in re.sub(r"<[^>]+>", "", asked) and all(there(client, old, used, young))
    assert "There is nothing to delete." in send(client, "delete-unused", days="60").text
    assert redirected(send(client, "delete-unused", days="30", sure="1"), "/settings?section=files&saved=files_deleted")
    assert there(client, old, used, young) == [False, True, True]
    with client.app.state.database.session() as db:
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "files.deleted")).details == {"files": 1, "bytes": 5000, "unused_days": 30}


def test_a_file_of_a_run_that_goes_on_is_shown_and_not_offered(client, world):
    people, ids = world
    one = file(client, ids["Invoices"], "a.pdf", 10, status="waiting")
    sign_in(client, people["admin"])
    page = client.get("/settings?section=files").text
    tick = re.search(rf'<input[^>]*value="{re.escape(one)}"[^>]*>', page).group(0)
    assert "disabled" in tick and "Its run has not ended." in page
    send(client, "delete", file=[one], sure="1")
    assert there(client, one) == [True]


def test_many_have_pages(client, world, monkeypatch):
    people, ids = world
    monkeypatch.setattr(files_page, "PAGE", 2)
    for number in range(5):
        file(client, ids["Invoices"], f"{number}.pdf", 100 - number)
    sign_in(client, people["admin"])
    assert ["0.pdf" in rows(page_of(client, "/settings?section=files"))[0], len(rows(page_of(client, "/settings?section=files&page=3")))] == [True, 1]
    page = client.get("/settings?section=files&order=oldest&page=2").text
    assert "order=oldest&amp;page=1" in page and "order=oldest&amp;page=3" in page and "Page 2 of 3" in page


def test_only_an_admin_of_the_instance_sees_or_deletes_them(client, world):
    people, ids = world
    one = file(client, ids["Invoices"], "a.pdf", 10)
    sign_in(client, people["mia"])
    assert client.get("/settings?section=files").status_code == 403
    for path, more in (("delete", {"file": [one]}), ("delete-unused", {"days": "1"})):
        assert send(client, path, sure="1", **more).status_code == 403
    assert there(client, one) == [True]


def test_no_file_no_table(client, world):
    people, _ids = world
    sign_in(client, people["admin"])
    page = page_of(client, "/settings?section=files")
    assert "No run has a file." in text_of(page.find("main")[0]) and not rows(page)
