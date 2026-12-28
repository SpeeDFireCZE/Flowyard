# SPDX-License-Identifier: AGPL-3.0-or-later
"""The looks of the step Email received (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 4):
the first look remembers where the mailbox is, each new mail runs once (two servers, a changed UIDVALIDITY),
the switches, what happens to a mail after its run, failures said once, the caps of a look."""
from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from flowyard import instance_settings, workflow_versions, workflows
from flowyard.credentials import service
from flowyard.files import DiskFileStore
from flowyard.models import Execution, MailState, RunFile, Workflow
from flowyard.runs import mailboxes
from flowyard.secret_box import SecretBox
from tests._engine import definition, edge, node
from tests._looks import one_round
from tests._speed import slower
from tests._world import add_user
from tests.fakes import imap

BOX = SecretBox(Fernet.generate_key().decode())
START = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)


def mail(subject: str, attachment: bytes | None = None) -> bytes:
    message = EmailMessage()
    message["From"] = "shop@example.com"
    message["To"] = "orders@example.com"
    message["Subject"] = subject
    message.set_content(f"Body of {subject}")
    if attachment is not None:
        message.add_attachment(attachment, maintype="application", subtype="pdf", filename="invoice.pdf")
    return message.as_bytes()


@pytest.fixture
def server():
    box = imap.Mailbox()
    running, port = imap.start(box)
    yield box, port
    running.shutdown()
    running.server_close()


@pytest.fixture
def made(database, server, tmp_path):
    box, port = server
    with database.session() as db:
        user = add_user(db, "Sam", "member")
        workflow = workflows.create(db, user, name="Orders by mail")
        instance_settings.set(db, "runs.http_allowed_hosts", "127.0.0.1")
        credential = service.create(db, user, BOX, project_id=workflow.project_id, name="Orders", type="imap",
                                    production={"host": "127.0.0.1", "port": str(port), "security": "none",
                                                "user": imap.USER, "password": imap.PASSWORD}, uat_uses_production=True)
        return user, workflow.id, credential.id, DiskFileStore(tmp_path / "files")


def flow(credential_id, **params):
    trigger = node("t", "emailTrigger", "Mail", {"folder": "INBOX", "every": 5, **params})
    trigger["credentials"] = {"mailbox": credential_id}
    return definition([trigger, node("n", "noOp", "Next", {}, 200)], [edge("t", "n")])


def deploy(database, user, workflow_id, definition_, *, production=True, uat=False):
    with database.session() as db:
        newest = workflow_versions.latest(db, user, workflow_id)[0].number
        workflow_versions.save(db, user, workflow_id, target="production", base_version=newest, definition=definition_)
        workflow_versions.save(db, user, workflow_id, target="uat", base_version=newest + 1, definition=definition_)
    with database.session() as db:
        workflows.switch(db, user, workflow_id, production=production, uat=uat)


def look(database, files, now):
    return one_round(mailboxes.poller(database, files, BOX), now)


def runs(database):
    with database.session() as db:
        return [(run.environment, run.trigger_type, run.start_items[0]) for run in
                db.scalars(select(Execution).order_by(Execution.id))]


def test_the_first_look_remembers_then_each_new_mail_runs_once(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    inbox = box.folders["INBOX"]
    inbox.add(mail("old one"))
    inbox.add(mail("old two"))
    deploy(database, user, workflow_id, flow(credential_id))
    assert look(database, files, START) == []  # where the mailbox is: no flood of old mail
    with database.session() as db:
        state = db.scalar(select(MailState))
        assert (state.environment, state.uid_validity, state.last_uid) == ("production", 7, 2)
    inbox.add(mail("Order 7", attachment=b"%PDF-1.4 invoice"))
    inbox.add(mail("Order 8"))
    assert look(database, files, START + timedelta(minutes=4)) == []  # not yet its time
    assert len(look(database, files, START + timedelta(minutes=5))) == 2
    found = runs(database)
    assert [(environment, trigger, item["json"]["subject"]) for environment, trigger, item in found] == [
        ("production", "emailTrigger", "Order 7"), ("production", "emailTrigger", "Order 8")]
    first = found[0][2]
    assert first["json"]["from"] == {"name": "", "address": "shop@example.com"}
    assert first["json"]["attachments"] == [{"name": "invoice.pdf", "mime": "application/pdf", "size": 16,
                                             "file": "attachment_1"}]
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(RunFile)) == 1
    assert [sorted(one[1]) for one in inbox.mails] == [[], [], ["\\Seen"], ["\\Seen"]]
    assert look(database, files, START + timedelta(minutes=10)) == []  # each once


def test_moved_or_left_and_a_folder_named_in_any_language(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    box.folders["Hotov&AOk-"] = imap.Folder(validity=3)  # a name with an accent, as IMAP writes it
    deploy(database, user, workflow_id, flow(credential_id, after="move", move_to="Hotové"))
    look(database, files, START)
    box.folders["INBOX"].add(mail("Moved"))
    assert len(look(database, files, START + timedelta(minutes=5))) == 1
    assert box.folders["INBOX"].mails == [] and len(box.folders["Hotov&AOk-"].mails) == 1
    deploy(database, user, workflow_id, flow(credential_id, after="leave", attachments=False))
    look(database, files, START + timedelta(minutes=10))
    box.folders["INBOX"].add(mail("Left", attachment=b"x"))
    assert len(look(database, files, START + timedelta(minutes=15))) == 1
    assert box.folders["INBOX"].mails[0][1] == set()
    assert runs(database)[-1][2]["json"]["attachments"] == [{"name": "invoice.pdf", "mime": "application/pdf", "size": 1}]


def test_a_changed_uidvalidity_starts_again_from_its_end(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    box.folders["INBOX"] = imap.Folder(validity=8)
    box.folders["INBOX"].add(mail("renumbered"))
    assert look(database, files, START + timedelta(minutes=5)) == []
    box.folders["INBOX"].add(mail("new after"))
    assert len(look(database, files, START + timedelta(minutes=10))) == 1


def test_the_switches_say_which_environments_look(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id), production=False, uat=True)
    look(database, files, START)
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(MailState)) == 0  # UAT without Run in UAT too
    deploy(database, user, workflow_id, flow(credential_id, uat_too=True), production=False, uat=True)  # plan 28b
    look(database, files, START)
    box.folders["INBOX"].add(mail("for UAT"))
    assert len(look(database, files, START + timedelta(minutes=5))) == 1 and runs(database)[0][0] == "uat"
    with database.session() as db:
        workflows.switch(db, user, workflow_id, uat=False)
    look(database, files, START + timedelta(minutes=6))
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(MailState)) == 0


def test_two_servers_run_each_mail_once(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    for number in range(3):
        box.folders["INBOX"].add(mail(f"Order {number}"))
    barrier = threading.Barrier(2)

    def one():
        barrier.wait()
        look(database, files, START + timedelta(minutes=5))

    threads = [threading.Thread(target=one) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(item["json"]["subject"] for _environment, _trigger, item in runs(database)) == ["Order 0", "Order 1", "Order 2"]


def test_a_failure_runs_nothing_and_is_said_once(database, server, made, caplog):
    box, port = server
    user, workflow_id, credential_id, files = made
    with database.session() as db:
        service.update(db, user, BOX, credential_id, production={"password": "s3cr3t-guess"})
    deploy(database, user, workflow_id, flow(credential_id))
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        look(database, files, START)
        look(database, files, START + timedelta(minutes=5))
    said = [record.getMessage() for record in caplog.records if "mailbox" in record.getMessage()]
    assert len(said) == 1 and "s3cr3t-guess" not in said[0] and runs(database) == []
    with database.session() as db:
        service.update(db, user, BOX, credential_id, production={"password": imap.PASSWORD})
    look(database, files, START + timedelta(minutes=10))  # where the mailbox is
    box.folders["INBOX"].add(mail("after the fix"))
    assert len(look(database, files, START + timedelta(minutes=15))) == 1


def test_a_look_takes_twenty_and_passes_over_a_mail_too_large(database, server, made, monkeypatch):
    box, _port = server
    user, workflow_id, credential_id, files = made
    monkeypatch.setattr(mailboxes, "MAX_MAIL", 2000)
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    box.folders["INBOX"].add(mail("huge", attachment=b"x" * 5000))
    for number in range(22):
        box.folders["INBOX"].add(mail(f"Order {number}"))
    assert len(look(database, files, START + timedelta(minutes=5))) == 19  # 20 looked at, one too large
    assert len(look(database, files, START + timedelta(minutes=10))) == 3
    assert "huge" not in [item["json"]["subject"] for _e, _t, item in runs(database)]


def test_one_who_may_no_longer_use_the_credential_stops_the_looks(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    other = None
    with database.session() as db:
        other = add_user(db, "Ola", "member")
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    with database.session() as db:  # the version saved by one who may not use it
        workflow = db.get(Workflow, workflow_id)
        workflow.production_version.saved_by = other.id
    box.folders["INBOX"].add(mail("not for Ola"))
    assert look(database, files, START + timedelta(minutes=5)) == [] and runs(database) == []


def test_a_mail_the_parser_cannot_read_runs_with_its_headers_and_the_next_one_too(database, server, made):
    """Review of plan 23, C1: one such mail stopped the mailbox for good."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    deep = b"Subject: Deep\r\nMIME-Version: 1.0\r\n" + b"".join(
        b'Content-Type: multipart/mixed; boundary="b%d"\r\n\r\n--b%d\r\n' % (n, n) for n in range(1000))
    box.folders["INBOX"].add(deep)
    box.folders["INBOX"].add(mail("After it"))
    assert len(look(database, files, START + timedelta(minutes=5))) == 2
    assert [(item["json"]["subject"], item["json"].get("unreadable")) for _e, _t, item in runs(database)] == [
        ("Deep", True), ("After it", None)]


def test_a_server_that_answers_no_runs_nothing_and_loses_nothing(database, server, made):
    """Review of plan 23, C2: NO to FETCH passed every mail over, NO to SEARCH made UIDs of its words."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    box.folders["INBOX"].add(mail("old"))
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)  # where the mailbox is: UIDNEXT, no search
    box.folders["INBOX"].add(mail("new"))
    box.refuse["UID SEARCH"] = "Server Unavailable. 15"
    assert look(database, files, START + timedelta(minutes=5)) == []
    with database.session() as db:
        assert db.scalar(select(MailState)).last_uid == 1  # the words of the NO were no UIDs
    box.refuse.clear()
    assert len(look(database, files, START + timedelta(minutes=10))) == 1
    box.folders["INBOX"].add(mail("one"))
    box.folders["INBOX"].add(mail("two"))
    box.refuse["UID FETCH"] = "Some messages could not be FETCHed"
    assert look(database, files, START + timedelta(minutes=15)) == []
    box.refuse.clear()
    assert len(look(database, files, START + timedelta(minutes=20))) == 2


def test_move_moves_only_its_mail(database, server, made):
    """Review of plan 23, I1: without MOVE, COPY and UID EXPUNGE of that mail only (a plain EXPUNGE took the
    person's other deleted mail); without UIDPLUS it is only marked deleted."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    box.move = False
    kept = box.folders["INBOX"].add(mail("the person's, deleted, not yet expunged"), {"\\Deleted"})
    deploy(database, user, workflow_id, flow(credential_id, after="move", move_to="Done"))
    look(database, files, START)
    box.folders["INBOX"].add(mail("Moved"))
    assert len(look(database, files, START + timedelta(minutes=5))) == 1
    assert [one[0] for one in box.folders["INBOX"].mails] == [kept] and len(box.folders["Done"].mails) == 1
    assert "EXPUNGE" not in box.log
    box.uidplus = False
    box.folders["INBOX"].add(mail("Copied"))
    assert len(look(database, files, START + timedelta(minutes=10))) == 1
    assert sorted(box.folders["INBOX"].mails[-1][1]) == ["\\Deleted"] and len(box.folders["Done"].mails) == 2


def test_a_large_folder_starts_from_uidnext_and_reads_in_parts(database, server, made, monkeypatch):
    """Review of plan 23, I3: SEARCH ALL of a large folder passed imaplib's line limit on every look."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    box.folders["INBOX"].next_uid = 160_001  # 160 000 mails before, as far as UIDs go
    monkeypatch.setattr(mailboxes, "SEARCH_PART", 1000)
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    with database.session() as db:
        assert db.scalar(select(MailState)).last_uid == 160_000
    assert not any(line.startswith("UID SEARCH ALL") for line in box.log)
    box.folders["INBOX"].next_uid = 162_500  # a gap of UIDs larger than a part
    box.folders["INBOX"].add(mail("after a gap"))
    assert len(look(database, files, START + timedelta(minutes=5))) == 1


def test_a_server_that_drips_or_sends_too_much_ends_the_look(database, server, made, monkeypatch, caplog):
    """Review of plan 23, I4: a look has a time and a size of its own, whatever the server says."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    box.folders["INBOX"].add(mail("lied about"))
    box.bigger = 5000
    monkeypatch.setattr(mailboxes, "MAX_MAIL", 3000)
    assert look(database, files, START + timedelta(minutes=5)) == []
    box.bigger = 0
    box.drip = 0.3
    monkeypatch.setattr(mailboxes, "LOOK_SECONDS", 1.5)
    import time

    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        assert look(database, files, START + timedelta(minutes=10)) == []
    assert time.monotonic() - started < 6 * slower() and any("in time" in record.getMessage() for record in caplog.records)


def test_a_credential_of_another_kind_or_another_mailbox(database, server, made):
    """Review of plan 23, M2 and M4: a credential of another kind is said once (no KeyError a look); another
    mailbox behind the same credential starts again from its end."""
    box, port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    other = imap.Mailbox()
    other.folders["INBOX"].add(mail("someone else's old one"))
    running, other_port = imap.start(other)
    try:
        with database.session() as db:
            service.update(db, user, BOX, credential_id, production={"port": str(other_port)})
        assert look(database, files, START + timedelta(minutes=5)) == []  # where this mailbox is: nothing run
        other.folders["INBOX"].add(mail("new in the other"))
        assert len(look(database, files, START + timedelta(minutes=10))) == 1
    finally:
        running.shutdown()
        running.server_close()
    with database.session() as db:
        smtp = service.create(db, user, BOX, project_id=db.get(Workflow, workflow_id).project_id, name="Mail out",
                              type="smtp", production={"host": "127.0.0.1", "from": "a@example.com"})
    deploy(database, user, workflow_id, flow(smtp.id))
    assert look(database, files, START + timedelta(minutes=15)) == []
    with database.session() as db:
        assert db.scalar(select(MailState)).last_problem == "The credential is no mailbox (IMAP)."


def test_an_unexpected_failure_is_said_once_without_its_details(database, server, made, monkeypatch, caplog):
    """Review of plan 23, M7: a traceback of the database can carry a mail's content."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))

    def broken(*_args):
        raise RuntimeError("[parameters: the mail's content]")

    monkeypatch.setattr(mailboxes, "_read", broken)
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        look(database, files, START)
        look(database, files, START + timedelta(minutes=5))
    said = [record for record in caplog.records if "mailbox" in record.getMessage()]
    assert len(said) == 1 and "content" not in said[0].getMessage() and said[0].exc_info is None


def test_a_full_queue_is_said_once_and_a_mail_passed_over_is_said(database, server, made, monkeypatch, caplog):
    """Review of plan 23, M5."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    box.folders["INBOX"].add(mail("waits"))

    def full(*_args, **_kwargs):
        raise mailboxes.QueueFull()

    monkeypatch.setattr(mailboxes, "queue_start", full)
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        look(database, files, START + timedelta(minutes=5))
        look(database, files, START + timedelta(minutes=10))
    assert len([one for one in caplog.records if "Too many runs" in one.getMessage()]) == 1
    monkeypatch.undo()
    monkeypatch.setattr(mailboxes, "_body", lambda client, uid: None)  # the server gave it empty
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="flowyard.runs"):
        assert look(database, files, START + timedelta(minutes=15)) == []
    assert any("passed over: gone or empty" in one.getMessage() for one in caplog.records)


def test_where_a_mailbox_is_is_written_only_over_what_was_read(database, server, made):
    """Review of plan 23, M3: a slow first look never moves another server's last_uid back."""
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    with database.session() as db:
        state = db.scalar(select(MailState))
        state.last_uid, read = 9, (state.uid_validity, None, state.account)  # moved on since it was read
        state_id = state.id
    mailboxes._remember(database, {"id": state_id, "mailbox": "m"}, read, 7, 0, "another")
    with database.session() as db:
        assert db.get(MailState, state_id).last_uid == 9


# --- a run by hand takes the newest mail; the step shows its last look (TODO, 3. 12.) ---------------------------

def test_a_run_by_hand_takes_the_newest_mail_and_leaves_it_unread(database, server, made):
    from flowyard.runs import service as runs_service

    box, _port = server
    user, workflow_id, credential_id, files = made
    box.folders["INBOX"].add(mail("older"))
    box.folders["INBOX"].add(mail("newest", attachment=b"%PDF-1.4 bill"))
    with database.session() as db:
        execution = runs_service.start_by_hand(db, user, workflow_id, definition=flow(credential_id), box=BOX,
                                               files=files)
        run_id = execution.id
    with database.session() as db:
        item = db.get(Execution, run_id).start_items[0]
        assert item["json"]["subject"] == "newest"
        assert [one["name"] for one in item["binary"].values()] == ["invoice.pdf"]
        assert db.scalar(select(func.count()).select_from(RunFile).where(RunFile.execution_id == run_id)) == 1
    assert all("\\Seen" not in flags for _uid, flags, _raw in box.folders["INBOX"].mails)


def test_without_a_mailbox_or_a_mail_a_run_by_hand_takes_the_sample(database, server, made):
    from flowyard.runs import service as runs_service

    user, workflow_id, credential_id, files = made
    without = flow(credential_id)
    without["nodes"][0]["credentials"] = {}
    for definition_ in (without, flow(credential_id)):  # no mailbox chosen; an empty folder
        with database.session() as db:
            execution = runs_service.start_by_hand(db, user, workflow_id, definition=definition_, box=BOX, files=files)
            assert execution.start_items[0]["json"]["subject"] == ""


def test_a_mailbox_that_cannot_be_read_refuses_the_run_by_hand_in_words(database, server, made):
    from flowyard.projects import Invalid
    from flowyard.runs import service as runs_service

    user, workflow_id, credential_id, files = made
    with database.session() as db:
        service.update(db, user, BOX, credential_id, production={"password": "s3cr3t-guess"})
    with database.session() as db, pytest.raises(Invalid) as refused:
        runs_service.start_by_hand(db, user, workflow_id, definition=flow(credential_id), box=BOX, files=files)
    said = str(refused.value.problems[0].values)
    assert refused.value.problems[0].message == mailboxes.NOT_READ_BY_HAND and "s3cr3t-guess" not in said


def test_a_look_is_kept_with_its_time_and_failure_for_the_step_s_window(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    deploy(database, user, workflow_id, flow(credential_id))
    look(database, files, START)
    with database.session() as db:
        assert mailboxes.looks(db, user, workflow_id, "t") == {
            "production": {"last_look_at": START.isoformat(), "problem": None,
                           "next_look_at": (START + timedelta(minutes=5)).isoformat()}}
        service.update(db, user, BOX, credential_id, production={"password": "s3cr3t-guess"})
    look(database, files, START + timedelta(minutes=5))
    with database.session() as db:
        found = mailboxes.looks(db, user, workflow_id, "t")["production"]
        assert found["last_look_at"] == (START + timedelta(minutes=5)).isoformat() and "s3cr3t" not in found["problem"]
        assert found["problem"]


# Plan 76 (the owner, 11. 12. 2026): Only when: a mail that does not fit starts no run and is left as it is (neither read
# nor moved), and is not looked at again.
def test_only_the_mails_that_fit_run_the_others_are_left(database, server, made):
    box, _port = server
    user, workflow_id, credential_id, files = made
    only = [{"field": "subject", "operator": "starts_with", "value": "Faktura"},
            {"field": "from", "operator": "contains", "value": "shop@"}]
    deploy(database, user, workflow_id, flow(credential_id, only_when=only))
    look(database, files, START)
    inbox = box.folders["INBOX"]
    inbox.add(mail("Faktura 12"))
    inbox.add(mail("Newsletter"))
    assert len(look(database, files, START + timedelta(minutes=5))) == 1
    assert [item["json"]["subject"] for _environment, _trigger, item in runs(database)] == ["Faktura 12"]
    assert [sorted(one[1]) for one in inbox.mails] == [["\\Seen"], []]  # the newsletter left unread
    assert look(database, files, START + timedelta(minutes=10)) == []  # and not taken again
    deploy(database, user, workflow_id, flow(credential_id, only_when=only, only_combine="any"))
    inbox.add(mail("Newsletter 2"))  # from shop@: any of them fits
    assert len(look(database, files, START + timedelta(minutes=15))) == 1
