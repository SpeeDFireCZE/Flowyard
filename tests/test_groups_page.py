# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page Groups (plan 28d, task 3; the owner, 3. 12.): everybody sees the groups they are in; a group admin adds
people to their group and removes those they may, without Settings."""
from __future__ import annotations

from flowyard import groups
from tests._world import sign_in
from tests.conftest import form_token
from tests.test_group_admins import world  # noqa: F401 - the fixture


def test_everybody_sees_their_groups_and_a_group_admin_manages_its_members(client, world):  # noqa: F811
    database, people, books, other = world
    with database.session() as db:
        groups.set_admin(db, people["admin"], books, people["gina"].id, True)
    sign_in(client, people["hugo"])  # a member: the group, no Members…
    page = client.get("/groups").text
    assert 'href="/groups"' in page and "Books" in page and "Other" not in page and "data-group-members" not in page
    sign_in(client, people["gina"])
    page = client.get(f"/groups?group={books}").text
    assert f'data-group-members="{books}"' in page and f'id="group-{books}-members"' in page
    window = page[page.index(f'id="group-{books}-members"'):]
    window = window[:window.index("</dialog>")]
    assert f'/groups/{books}/members/{people["hugo"].id}/remove' in window  # a plain member: Remove
    assert f'/groups/{books}/members/{people["gina"].id}/remove' not in window  # a group admin: none
    added = client.post(f"/groups/{books}/members", data={"csrf_token": form_token(client, "/groups"),
                                                          "user_id": str(people["jane"].id)})
    assert added.status_code == 303 and f"/groups?group={books}" in added.headers["location"]
    removed = client.post(f"/groups/{books}/members/{people['hugo'].id}/remove",
                          data={"csrf_token": form_token(client, "/groups")})
    assert removed.status_code == 303
    with database.session() as db:
        assert [row.name for row in groups.members(db, people["admin"], books)] == ["Gina", "Jane"]
    refused = client.post(f"/groups/{other}/members", data={"csrf_token": form_token(client, "/groups"),
                                                            "user_id": str(people["jane"].id)})
    assert refused.status_code == 403
