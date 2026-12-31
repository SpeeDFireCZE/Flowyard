# SPDX-License-Identifier: AGPL-3.0-or-later
"""A whole number somebody typed or sent (flowyard/whole_numbers.py). "²".isdigit() is true and int("²") raises, and so
does int() of thousands of digits: a form, a step's value or a cron with one ended in an error of the server."""
from __future__ import annotations

import pytest

from flowyard import cron, db_pool, mail
from flowyard.engine import StepFailed, walk
from flowyard.nodes import param_of
from flowyard.nodes.base import number_of
from flowyard.nodes.services import port_of
from flowyard.projects import Invalid
from flowyard.whole_numbers import whole
from tests._engine import context, definition, edge, node
from tests._world import build, sign_in
from tests.conftest import form_token

ODD = ["²", "٣", "9" * 5000, "1_0", "+5", "-1", "1.0", "", None, "x"]


@pytest.mark.parametrize("text", ODD)
def test_only_digits_in_the_range_are_a_number(text):
    assert whole(text, 0, 100) is None
    assert whole(" 12 ", 0, 100) == 12 and whole("0100", 0, 100) == 100 and whole("101", 0, 100) is None


@pytest.mark.parametrize("text", ["²", "9" * 5000])
def test_nowhere_does_an_odd_digit_break_anything(client, text):
    with pytest.raises(cron.CronError):
        cron.parse(f"{text} * * * *")
    with pytest.raises(StepFailed):
        number_of(param_of("respondToWebhook", "code"), text, {})
    assert port_of({"port": text}, 22) == 22
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": text}, 200)],
                      [edge("m", "l")])
    said = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=lambda _record: None)
    assert said.status == "error" and "digit" not in str(said.error_message)
    people, _ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        with pytest.raises(Invalid):
            db_pool.save(db, text, True, workers=4, actor=people["owner"], ip=None)
        with pytest.raises(Invalid):
            mail.save(db, people["owner"], {"host": "mail.example.org", "port": text, "from": "a@example.org"},
                      box=client.app.state.secret_box, ip=None)
    sign_in(client, people["owner"])
    form = {"csrf_token": form_token(client, "/credentials"), "name": "Odd", "type": "bearer", "store": text,
            "workflow": text, "production_token": "t", "production_hosts": "api.example.com"}
    assert client.post("/credentials", data={**form, "project": text}).status_code in (404, 422)
    ssh = {**form, "type": "ssh", "project": str(_ids["finance"]), "production_host": "a.example.com",
           "production_user": "u", "production_password": "p", "production_port": text}
    assert client.post("/credentials", data=ssh).status_code == 422
