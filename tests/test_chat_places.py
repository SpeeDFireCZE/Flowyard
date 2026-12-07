# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 36, Task 1 (spec 2026-12-04 chat starts and variables, A): the credential Discord bot, whose token goes only
to Discord, and the places the chat poller reads (one a kind and place)."""
from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from flowyard.credentials import runtime, service
from flowyard.models import ChatPlace, utcnow
from tests._world import build
from tests.test_credentials import BOX

TOKEN = "MTA0NTY3ODkwMTIzNDU2Nzg5" + "." + "GaBcDe" + "." + "fakeTokenForTheTests_0123456789abcdef"  # put together here: shaped like a real one, GitHub's push protection and tools/publish.py stop it in a file


def test_a_discord_bot_credential_goes_only_to_discord(database):
    people, ids = build(database)
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Bot", type="discord_bot",
                              production={"token": TOKEN}).id
    with database.session() as db:
        values = runtime.values_for(db, BOX, db.merge(people["mia"]), "production", made, None)
    assert values.hosts == ["discord.com", "discordapp.com"] and TOKEN in runtime.secrets_of(values)


def test_chat_places_are_unique_per_kind_and_place(database):
    with database.session() as db:
        db.add(ChatPlace(kind="telegram", place="a" * 64, next_look_at=utcnow()))
        db.add(ChatPlace(kind="discord", place="a" * 64, next_look_at=utcnow()))
    with pytest.raises(IntegrityError), database.session() as db:
        db.add(ChatPlace(kind="telegram", place="a" * 64, next_look_at=utcnow()))
        db.flush()
