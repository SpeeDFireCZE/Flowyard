# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page and the API of insights (design of runs, B8; plan 14, Task 3): the numbers of the
workflows one may see, the chart drawn on the server with a text alternative, the table per
workflow, the filters, a refused period at its field; the API for a key with insights:read."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime, timedelta

import pytest

from flowyard import insights
from flowyard.models import Workflow
from tests._world import API, build, sign_in
from tests.test_key_selection import service_key


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def put(client, workflow_id, hours_ago=1, **amounts):
    with client.app.state.database.session() as db:
        insights.add(db, workflow_id, "hour", insights.hour_of(datetime.now(UTC) - timedelta(hours=hours_ago)), amounts)


def rows_of(page):
    body = page[page.index('id="insights-workflows"'):]
    return re.findall(r'<a href="/workflows/(\d+)">', body[:body.index("</table>")])


def test_a_member_sees_the_numbers_of_their_workflows_only(world):
    """Review Focus 4."""
    client, people, ids = world
    with client.app.state.database.session() as db:
        db.get(Workflow, ids["Invoices"]).time_saved_minutes = 3
    put(client, ids["Invoices"], succeeded=4, failed=1, duration_ms=5000, other_runs=2)
    put(client, ids["List"], succeeded=50)
    sign_in(client, people["mia"])
    answer = client.get("/insights")
    page = html.unescape(answer.text)
    assert answer.status_code == 200 and re.search(r'href="/insights"[^>]* aria-current="page"', answer.text)
    assert rows_of(page) == [str(ids["Invoices"])] and "List" not in page
    assert '<svg class="insights-chart" role="img"' in answer.text and "<title" in answer.text
    assert "UTC" in page  # the days' time zone
    summary = page[page.index('insights-summary"'):page.index("</dl>")]
    assert ">5<" in summary and "20 %" in summary and "1.0 s" in summary and "12 min" in summary
    assert "Other runs" in summary and ">2<" in summary


def test_the_chart_has_its_numbers_as_a_table_too(world):
    client, people, ids = world
    put(client, ids["Invoices"], hours_ago=2, succeeded=3, failed=2)
    sign_in(client, people["mia"])
    page = client.get("/insights?period=24h").text
    table = page[page.index('id="insights-chart-table"'):]
    table = table[:table.index("</table>")]
    assert table.count("<tr>") == 25 and "<td>3</td><td>2</td>" in table  # a head and 24 hours


def test_a_custom_period_that_does_not_hold_stands_at_its_field(world):
    client, people, _ids = world
    sign_in(client, people["mia"])
    answer = client.get("/insights?period=custom&from=2026-13-01&to=2026-11-20")
    assert answer.status_code == 422
    field = re.search(r'<input[^>]*id="field-from"[^>]*>', answer.text).group(0)
    assert 'aria-invalid="true"' in field and 'value="2026-13-01"' in field
    assert "Enter a date as YYYY-MM-DD." in html.unescape(answer.text)


def test_the_table_sorts_by_a_column_both_ways(world):
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=1, failed=3)
    put(client, ids["Notes"], succeeded=9)
    sign_in(client, people["mia"])
    page = client.get("/insights").text
    assert rows_of(page) == [str(ids["Notes"]), str(ids["Invoices"])]  # most runs first
    assert 'aria-sort="descending"' in page
    page = client.get("/insights?sort=failed&order=desc").text
    assert rows_of(page) == [str(ids["Invoices"]), str(ids["Notes"])]
    page = client.get("/insights?sort=failed&order=asc").text
    assert rows_of(page) == [str(ids["Notes"]), str(ids["Invoices"])] and 'aria-sort="ascending"' in page


def test_a_project_filter_and_nothing_to_count(world):
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=2)
    put(client, ids["Notes"], succeeded=3)
    sign_in(client, people["mia"])
    page = client.get(f"/insights?project={ids['finance']}").text
    assert rows_of(page) == [str(ids["Invoices"])]
    sign_in(client, people["otto"])
    page = html.unescape(client.get("/insights").text)
    assert "No runs in this period." in page and 'id="insights-workflows"' not in page


def test_the_api_answers_a_key_with_insights_read_and_only_its_workflows(world):
    """Review Focus 4: also through an API key."""
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=2, failed=1)
    put(client, ids["Plan"], succeeded=5)
    limited = service_key(client, people, project_ids=[ids["finance"]], scopes=["insights:read"])
    answer = client.get("/api/v1/insights?period=30d", headers={"Authorization": f"Bearer {limited}"})
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert (found["summary"]["runs"], found["summary"]["failure_rate"]) == (3, pytest.approx(1 / 3))
    assert [row["workflow"]["id"] for row in found["workflows"]] == [ids["Invoices"]]
    assert (found["kind"], found["zone"], len(found["buckets"])) == ("day", "UTC", 30)
    other = service_key(client, people, scopes=["workflows:read"])
    assert client.get("/api/v1/insights", headers={"Authorization": f"Bearer {other}"}).status_code == 403
    refused = client.get("/api/v1/insights?period=custom&from=nope",
                         headers={"Authorization": f"Bearer {limited}"})
    assert refused.status_code == 422 and refused.json()["problems"][0]["field"] == "from"
    sign_in(client, people["mia"])
    assert client.get("/api/v1/insights", headers=API).json()["summary"]["runs"] == 3


# -- plan 14, Task 4: the minutes a run saves and the last 7 days on the workflow page ----------------
def details(client, workflow_id, **changes):
    page = client.get(f"/workflows/{workflow_id}").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    return client.post(f"/workflows/{workflow_id}", data={"csrf_token": token, "name": "Invoices", "description": "",
                                                          "tags": "money, shared", **changes})


def test_an_editor_saves_the_minutes_a_run_saves_and_a_reader_sees_them(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = details(client, ids["Invoices"], time_saved_minutes="7")
    assert answer.status_code == 303 and "saved=workflow_saved" in answer.headers["location"]
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Invoices"]).time_saved_minutes == 7
    for wrong in ("1441", "-1", "abc"):
        refused = details(client, ids["Invoices"], time_saved_minutes=wrong)
        field = re.search(r'<input[^>]*id="field-time_saved_minutes"[^>]*>', refused.text).group(0)
        assert refused.status_code == 422 and 'aria-invalid="true"' in field and f'value="{wrong}"' in field
    with client.app.state.database.session() as db:
        assert db.get(Workflow, ids["Invoices"]).time_saved_minutes == 7
    from tests._world import set_role

    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    page = html.unescape(client.get(f"/workflows/{ids['Invoices']}").text)
    assert 'id="field-time_saved_minutes"' not in page and "7 min" in page


def test_the_api_changes_the_minutes_a_run_saves(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = client.patch(f"/api/v1/workflows/{ids['Invoices']}", json={"time_saved_minutes": 12}, headers=API)
    assert answer.status_code == 200 and answer.json()["time_saved_minutes"] == 12
    refused = client.patch(f"/api/v1/workflows/{ids['Invoices']}", json={"time_saved_minutes": 5000}, headers=API)
    assert refused.status_code == 422 and refused.json()["problems"][0]["field"] == "time_saved_minutes"


def test_the_workflow_page_opens_its_insights_from_its_head(world):
    """Plan 17, Task 4 (the owner): Insights is a button in the head of the workflow's page (the card
    of the last 7 days is gone); it opens the insights of that workflow alone."""
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=3, failed=1, duration_ms=8000)
    put(client, ids["Notes"], succeeded=40)
    sign_in(client, people["mia"])
    page = html.unescape(client.get(f"/workflows/{ids['Invoices']}").text)
    head = page[page.index('<div class="page-actions">'):page.index("<dialog")]
    assert f'href="/insights?workflow={ids["Invoices"]}"' in head and "last-days-title" not in page
    filtered = client.get(f"/insights?workflow={ids['Invoices']}").text
    assert rows_of(filtered) == [str(ids["Invoices"])]


# -- the review of plan 14 ------------------------------------------------------------------------
def test_a_key_with_only_insights_read_reads_nothing_else(world):
    """Review of plan 14, I1: insights:read lets a key see the team projects for their numbers only."""
    client, people, ids = world
    token = service_key(client, people, scopes=["insights:read"])
    for path in ("/api/v1/projects", "/api/v1/workflows", f"/api/v1/workflows/{ids['Invoices']}", "/api/v1/tags"):
        answer = client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert (answer.status_code, answer.json().get("missing_scope")) == (403, "workflows:read"
                                                                             if "projects" not in path
                                                                             else "projects:read"), path


def test_the_page_names_the_days_it_counted_and_keeps_dates_only_for_chosen_days(world):
    """Review of plan 14, I2: dates typed with a preset do not count, and the page says so."""
    client, people, _ids = world
    sign_in(client, people["mia"])
    page = html.unescape(client.get("/insights?period=7d&from=2026-01-01&to=2026-01-31").text)
    today = datetime.now(UTC).date()
    assert f"{today - timedelta(days=6):%Y-%m-%d} – {today:%Y-%m-%d}" in page
    field = re.search(r'<input[^>]*id="field-from"[^>]*>', page).group(0)
    assert "value=" not in field and "From and To count only with the period Chosen days." in page
    page = html.unescape(client.get("/insights?period=custom&from=2026-01-01&to=2026-01-31").text)
    assert "2026-01-01 – 2026-01-31" in page and 'value="2026-01-01"' in page
    assert "From and To count only" not in page


@pytest.mark.parametrize("query", ["project=99999999999999999999", f"workflow={2**63}", "project=9999999999",
                                   "workflow=9999999999"])
def test_an_id_out_of_range_finds_nothing(world, query):
    """Review of plan 14, M1."""
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=2)
    sign_in(client, people["mia"])
    answer = client.get(f"/api/v1/insights?{query}", headers=API)
    assert (answer.status_code, answer.json()["summary"]["runs"]) == (200, 0)
    assert client.get(f"/insights?{query}").status_code == 200


@pytest.mark.parametrize(("query", "field"), [("from=9999-12-30&to=9999-12-31", "to"), ("from=0001-01-01&to=0001-01-02", "from")])
def test_a_day_at_the_edge_of_the_calendar_is_refused_at_its_field(world, query, field):
    """Review of plan 14, M1 (the year 1 overflows in a zone east of UTC)."""
    client, people, _ids = world
    with client.app.state.database.session() as db:
        from flowyard import instance_settings

        instance_settings.set(db, "instance.time_zone", "Europe/Prague")
    sign_in(client, people["mia"])
    answer = client.get(f"/api/v1/insights?period=custom&{query}", headers=API)
    assert answer.status_code == 422 and answer.json()["problems"][0]["field"] == field
    assert client.get(f"/insights?period=custom&{query}").status_code == 422


def test_a_workflow_filter_names_its_workflow_and_keeps_the_period(world):
    """Review of plan 14, M1 and M6: a filter that is no number is no filter."""
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=2)
    sign_in(client, people["mia"])
    page = html.unescape(client.get(f"/insights?period=30d&project={ids['finance']}&workflow={ids['Invoices']}").text)
    assert re.search(rf'<option value="{ids["Invoices"]}" selected', page)  # the filter's choice (since 3. 12.)
    assert re.search(r'<option value="30d" selected', page)
    page = html.unescape(client.get("/insights?workflow=abc").text)
    assert not re.search(r'name="workflow"[\s\S]*?<option value="\d+" selected', page)


def test_in_czech_the_counts_have_their_own_words(world):
    """Review of plan 14, M5: not the words of a run's state."""
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=2, failed=1)
    with client.app.state.database.session() as db:
        from flowyard.models import User

        db.get(User, people["mia"].id).language = "cs"
    sign_in(client, people["mia"])
    page = html.unescape(client.get("/insights").text)
    legend = page[page.index('class="insights-legend"'):page.index("</ul>", page.index('class="insights-legend"'))]
    assert "Úspěšné" in legend and "Chyby" in legend and "Selhal" not in page[page.index('insights-summary"'):]


def test_the_rates_at_the_ends_and_the_labels_with_their_year_and_day(world):
    """Review of plan 14, M6."""
    from zoneinfo import ZoneInfo

    from flowyard.web import chart
    from flowyard.web.insights import percent

    assert (percent(0.999), percent(1.0), percent(0.001), percent(0.0)) == ("> 99 %", "100 %", "< 1 %", "0 %")
    zone = ZoneInfo("UTC")
    days = [insights.Bucket(datetime(2025, 12, 28, tzinfo=UTC) + timedelta(days=n),
                            (datetime(2025, 12, 28) + timedelta(days=n)).date()) for n in range(8)]
    labels = [label["text"] for label in chart.bar_chart(days, "day", zone)["labels"]]
    assert labels[0] == "2025-12-28" and "2026-01-01" in labels and "12-29" in labels
    hours = [insights.Bucket(datetime(2026, 11, 28, 20, tzinfo=UTC) + timedelta(hours=n), None) for n in range(24)]
    labels = [label["text"] for label in chart.bar_chart(hours, "hour", zone)["labels"]]
    assert labels[0] == "11-28 20:00" and any(label.startswith("11-29 ") for label in labels)


def test_a_filter_by_workflow_offers_the_workflows_one_sees(world):
    """The owner, 30. 11. (TODO): Insights has a filter by workflow besides the project; it offers only the workflows
    the reader sees, and choosing one shows its numbers alone."""
    client, people, ids = world
    put(client, ids["Invoices"], succeeded=3)
    sign_in(client, people["mia"])
    page = html.unescape(client.get("/insights").text)
    start = page.index('class="insights-filters"')
    form = page[start:page.index("</form>", start)]
    offered = re.findall(r'<option value="(\d*)"[^>]*>([^<]*)</option>', form[form.index('name="workflow"'):])
    assert offered[0] == ("", "Every workflow")
    assert (str(ids["Invoices"]), "Finance · Invoices") in offered and str(ids["List"]) not in [one for one, _ in offered]
    chosen = html.unescape(client.get(f"/insights?workflow={ids['Invoices']}").text)
    assert rows_of(chosen) == [str(ids["Invoices"])]
    assert re.search(rf'<option value="{ids["Invoices"]}" selected', chosen)


def test_a_workflow_the_list_leaves_out_stays_chosen(world):
    """Review of 3. 12., 14: an admin opens the Insights of a workflow in another's personal project (the list of
    choices leaves those out): it stays chosen, so the next Show keeps the filter."""
    client, people, ids = world
    sign_in(client, people["owner"])
    page = html.unescape(client.get(f"/insights?workflow={ids['List']}").text)
    assert re.search(rf'<option value="{ids["List"]}" selected', page)


def test_the_environment_is_chosen_on_the_page_and_in_the_api(world):
    """Plan 30, Task 1: Production / UAT / All, production by default; it stays with the other filters."""
    sums = insights

    client, people, ids = world
    put(client, ids["Invoices"], succeeded=2)
    with client.app.state.database.session() as db:
        sums.add(db, ids["Invoices"], "hour", sums.hour_of(datetime.now(UTC) - timedelta(hours=1)), {"failed": 4},
                 environment="uat")
    sign_in(client, people["mia"])
    page = html.unescape(client.get("/insights").text)
    assert 'name="environment"' in page and re.search(r'<option value="production" selected', page)
    uat = html.unescape(client.get("/insights?environment=uat&period=30d").text)
    assert re.search(r'<option value="uat" selected', uat) and "environment=uat" in uat  # the sorting links keep it
    answer = client.get("/api/v1/insights?environment=all", headers=API).json()
    assert (answer["summary"]["succeeded"], answer["summary"]["failed"]) == (2, 4)
    assert client.get("/api/v1/insights?environment=elsewhere", headers=API).status_code == 422
