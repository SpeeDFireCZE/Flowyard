# SPDX-License-Identifier: AGPL-3.0-or-later
"""The credential Akamai EdgeGrid and the step Akamai (plan 37; spec 2026-12-04 Akamai and Code, A)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from flowyard.credentials import runtime, service
from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.nodes.services import edgegrid
from flowyard.projects import Invalid
from tests._engine import context, definition, edge, node
from tests._world import build
from tests.test_credentials import BOX
from tests.fakes.http import Handler, serving

HOST = "-".join(("akab", "abcdefghijklmnop", "qrstuvwxyz012345.luna.akamaiapis.net"))
CLIENT_TOKEN = "akab-client-token-0123456789abcdef"
CLIENT_SECRET = base64.b64encode(b"secret-client-secret-0123456789").decode()
ACCESS_TOKEN = "akab-access-token-0123456789abcdef"
VALUES = {"host": HOST, "client_token": CLIENT_TOKEN, "client_secret": CLIENT_SECRET, "access_token": ACCESS_TOKEN}


def _expected(method, url, body, timestamp, nonce):
    """The formula as Akamai documents it, written out apart from the implementation."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    unsigned = (f"EG1-HMAC-SHA256 client_token={CLIENT_TOKEN};access_token={ACCESS_TOKEN};"
                f"timestamp={timestamp};nonce={nonce};")
    content = base64.b64encode(hashlib.sha256(body[:131072]).digest()).decode() if method == "POST" and body else ""
    data = "\t".join([method, parts.scheme, parts.netloc, parts.path + (f"?{parts.query}" if parts.query else ""),
                      "", content, unsigned])
    key = base64.b64encode(hmac.new(CLIENT_SECRET.encode(), timestamp.encode(), hashlib.sha256).digest())
    signature = base64.b64encode(hmac.new(key, data.encode(), hashlib.sha256).digest()).decode()
    return unsigned + f"signature={signature}"


@pytest.mark.parametrize(("method", "url", "body"), [
    ("GET", f"https://{HOST}/papi/v1/groups?contractId=ctr_1", b""),
    ("POST", f"https://{HOST}/ccu/v3/invalidate/url/production", b'{"objects": ["https://example.com/a"]}'),
    ("POST", f"https://{HOST}/ccu/v3/invalidate/url/production", b"x" * 200_000)])
def test_the_signature_follows_the_formula(method, url, body):
    timestamp, nonce = "20261204T15:30:00+0000", "6f1b6c1e-1b1a-4b1c-9b1a-0123456789ab"
    found = edgegrid.authorization(method=method, url=url, body=body, client_token=CLIENT_TOKEN,
                                   client_secret=CLIENT_SECRET, access_token=ACCESS_TOKEN, timestamp=timestamp,
                                   nonce=nonce)
    assert found == _expected(method, url, body, timestamp, nonce)


def test_the_timestamp_is_akamai_s_form():
    from datetime import UTC, datetime

    assert edgegrid.timestamp(datetime(2026, 12, 4, 15, 30, 0, tzinfo=UTC)) == "20261204T15:30:00+0000"


def test_the_host_must_be_akamai_s(database):
    people, ids = build(database)
    with database.session() as db, pytest.raises(Invalid):
        service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Evil", type="akamai",
                       production={**VALUES, "host": "attacker.example.com"})


def test_the_tokens_are_secrets_and_go_only_to_its_host(database):
    people, ids = build(database)
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Akamai", type="akamai",
                              production=VALUES).id
    with database.session() as db:
        values = runtime.reader(db, BOX, db.merge(people["mia"]), "production", made, None)()
    assert values.hosts == [HOST]
    assert {CLIENT_SECRET, ACCESS_TOKEN, CLIENT_TOKEN} <= set(runtime.secrets_of(values))


# --- the step (Task 2) ----------------------------------------------------------------------------------------

class _Akamai(Handler):
    seen: list[dict] = []
    status = 201
    said: dict = {"httpStatus": 201, "detail": "Request accepted", "purgeId": "p-1"}

    def _any(self):
        size = int(self.headers.get("Content-Length") or 0)
        _Akamai.seen.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                             "prefixes": self.headers.get("PAPI-Use-Prefixes"),
                             "body": self.rfile.read(size).decode() if size else ""})
        self.answer(_Akamai.status, _Akamai.said)

    do_GET = do_POST = do_PUT = do_DELETE = _any  # noqa: N815


@pytest.fixture
def akamai(monkeypatch):
    from flowyard.nodes.services import akamai as step

    with serving(_Akamai) as address:
        _Akamai.seen, _Akamai.status = [], 201
        _Akamai.said = {"httpStatus": 201, "detail": "Request accepted", "purgeId": "p-1"}
        monkeypatch.setattr(step, "SCHEME", "http")
        yield address


def run_step(host, params, items=({"json": {"page": "https://example.com/a"}},)):
    values = Values({**VALUES, "host": host}, [host.split(":")[0]], "akamai", "Akamai", "production")
    step = dict(node("k", "akamai", "Akamai", params, 200), credentials={"edgegrid": 1})
    records = []
    outcome = walk.run(definition([node("m", "manualTrigger", "Start"), step], [edge("m", "k")]), start_node_id="m",
                       first_items=list(items), on_step=records.append,
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda _chosen: values))
    return outcome, records[-1]


def test_purge_posts_the_objects_signed(akamai):
    outcome, record = run_step(akamai, {"action": "purge", "purge_what": "url", "purge_how": "invalidate",
                                        "network": "production", "objects": "{{ json.page }}\nhttps://example.com/b"})
    assert outcome.status == "success"
    (seen,) = _Akamai.seen
    assert (seen["method"], seen["path"]) == ("POST", "/ccu/v3/invalidate/url/production")
    assert json.loads(seen["body"]) == {"objects": ["https://example.com/a", "https://example.com/b"]}
    assert seen["auth"].startswith(f"EG1-HMAC-SHA256 client_token={CLIENT_TOKEN};access_token={ACCESS_TOKEN};")
    assert record.outputs["main"][0]["json"]["akamai"] == {"status": 201, "body": _Akamai.said}


def test_purge_by_cp_code_sends_numbers_to_staging(akamai):
    run_step(akamai, {"action": "purge", "purge_what": "cpcode", "purge_how": "delete", "network": "staging",
                      "objects": "12345, 678"})
    (seen,) = _Akamai.seen
    assert seen["path"] == "/ccu/v3/delete/cpcode/staging" and json.loads(seen["body"]) == {"objects": [12345, 678]}


def test_an_api_call_sends_its_method_path_query_and_body(akamai):
    _Akamai.status, _Akamai.said = 200, {"groups": {"items": []}}
    run_step(akamai, {"action": "call", "method": "PUT", "path": "/papi/v1/groups",
                      "query": [{"name": "contractId", "value": "ctr_1"}], "body": {"a": 1}})
    (seen,) = _Akamai.seen
    assert (seen["method"], seen["path"], json.loads(seen["body"])) == ("PUT", "/papi/v1/groups?contractId=ctr_1",
                                                                         {"a": 1})


def test_activation_state_asks_papi(akamai):
    _Akamai.status, _Akamai.said = 200, {"activations": {"items": [{"status": "ACTIVE"}]}}
    run_step(akamai, {"action": "activation", "property_id": "prp_1", "activation_id": "atv_2",
                      "contract_id": "ctr_1", "group_id": "grp_3"})
    (seen,) = _Akamai.seen
    assert (seen["method"], seen["path"]) == ("GET", "/papi/v1/properties/prp_1/activations/atv_2"
                                                     "?contractId=ctr_1&groupId=grp_3")


def test_a_refusal_says_akamai_s_words_without_secrets(akamai):
    _Akamai.status = 403
    _Akamai.said = {"title": "Forbidden", "detail": f"token {ACCESS_TOKEN} may not purge"}
    outcome, _record = run_step(akamai, {"action": "purge", "objects": "https://example.com/a"})
    assert outcome.status == "error" and ACCESS_TOKEN not in json.dumps(outcome.error_values)
    assert "may not purge" in json.dumps(outcome.error_values)


def test_the_definitions_check_the_fields_of_the_action():
    from flowyard import definitions

    def problems(params):
        flow = definition([node("m", "manualTrigger", "Start"),
                           dict(node("k", "akamai", "Akamai", params, 200), credentials={"edgegrid": 1})],
                          [edge("m", "k")])
        return [(problem.field, problem.message) for problem in definitions.check(flow, full=True)[0]]

    assert problems({"action": "purge", "objects": "https://example.com/a"}) == []
    assert problems({"action": "purge", "objects": ""})
    assert problems({"action": "call", "path": "papi/no-slash"})
    assert problems({"action": "activation", "property_id": ""})


def test_the_form_hides_the_tokens_as_passwords():
    """The full suite of plan 37: Akamai's fields were missing from the form; its tokens are typed as passwords."""
    from flowyard.web.credential_form import PASSWORD_FIELDS, VALUE_FIELDS

    assert {"client_token", "client_secret", "access_token"} <= set(PASSWORD_FIELDS) & set(VALUE_FIELDS)


# --- the review of plan 37 -------------------------------------------------------------------------------------

def test_a_url_with_a_comma_stays_one_object(akamai):
    run_step(akamai, {"action": "purge", "purge_what": "url", "objects": "https://example.com/a,b.jpg\n"
                                                                          "https://example.com/?ids=1,2"})
    (seen,) = _Akamai.seen
    assert json.loads(seen["body"]) == {"objects": ["https://example.com/a,b.jpg", "https://example.com/?ids=1,2"]}


def test_a_cp_code_is_ascii_digits(akamai):
    outcome, _record = run_step(akamai, {"action": "purge", "purge_what": "cpcode", "objects": "12²"})
    from flowyard.nodes.services import akamai as step

    assert outcome.status == "error" and outcome.error_message == step.BAD_CP_CODE and _Akamai.seen == []


def test_the_path_signed_is_the_path_sent(akamai):
    _Akamai.status, _Akamai.said = 200, {}
    run_step(akamai, {"action": "call", "path": "/papi/v1/x/../groups/é"})
    (seen,) = _Akamai.seen
    fields = dict(part.split("=", 1) for part in seen["auth"].split(" ", 1)[1].rstrip(";").split(";"))
    expected = _expected("GET", f"http://{akamai}{seen['path']}", b"", fields["timestamp"], fields["nonce"])
    assert seen["auth"] == expected


def test_an_activation_id_is_checked(akamai):
    outcome, _record = run_step(akamai, {"action": "activation", "property_id": "prp_1", "activation_id": "../x"})
    assert outcome.status == "error" and _Akamai.seen == []


def test_an_answer_that_is_a_file_goes_on_with_the_item(akamai, monkeypatch):
    """Review of plan 37, minor: it was saved as the run's file and then forgotten."""
    from flowyard.net import client as http
    from flowyard.nodes.services import akamai as step

    ref = {"id": "f9", "name": "report.csv"}
    monkeypatch.setattr(step.http, "send", lambda *_a, **_k: http.Answer(200, {}, None, ref))
    _outcome, record = run_step(akamai, {"action": "call", "path": "/reporting/v1/x"})
    assert record.outputs["main"][0]["binary"] == {"file": {"id": "f9", "name": "report.csv"}}


# --- plan 71 (the owner, 8. 12.): the address before the path, PAPI's prefixes, the answer's headers ---------------

def test_a_property_manager_call_asks_for_prefixed_ids_and_others_do_not(akamai):
    _Akamai.status, _Akamai.said = 200, {"ok": True}
    run_step(akamai, {"action": "call", "method": "GET", "path": "/papi/v1/properties?contractId=ctr_1"})
    run_step(akamai, {"action": "call", "method": "GET", "path": "/config-dns/v2/zones"})
    assert [(one["path"], one["prefixes"]) for one in _Akamai.seen] == [
        ("/papi/v1/properties?contractId=ctr_1", "true"), ("/config-dns/v2/zones", None)]  # Review Focus 2


def test_the_answer_with_its_headers_when_asked(akamai):
    _Akamai.status, _Akamai.said = 200, {"ok": True}
    _outcome, plain = run_step(akamai, {"action": "call", "method": "GET", "path": "/papi/v1/groups"})
    _outcome, whole = run_step(akamai, {"action": "call", "method": "GET", "path": "/papi/v1/groups",
                                        "answer": "with_headers"})
    assert set(plain.outputs["main"][0]["json"]["akamai"]) == {"status", "body"}
    headers = whole.outputs["main"][0]["json"]["akamai"]["headers"]
    assert headers["content-type"] == "application/json" and "set-cookie" not in headers


def test_a_path_typed_with_the_credential_s_address_is_taken_as_its_path(akamai):  # Review Focus 1
    from flowyard.nodes.services import akamai as step

    _Akamai.status, _Akamai.said = 200, {"ok": True}
    outcome, _record = run_step(akamai, {"action": "call", "method": "GET",
                                         "path": f"http://{akamai}/papi/v1/groups?contractId=ctr_1"})
    assert outcome.status == "success" and _Akamai.seen[-1]["path"] == "/papi/v1/groups?contractId=ctr_1"
    outcome, record = run_step(akamai, {"action": "call", "method": "GET",
                                        "path": "https://akab-other.luna.akamaiapis.net/papi/v1/groups"})
    assert outcome.status == "error" and record.error["message"] == step.OTHER_HOST
    assert len(_Akamai.seen) == 1  # nothing went to another host


def test_the_path_offers_common_paths_and_takes_its_address_from_the_credential():
    from flowyard import nodes

    path = next(param for param in next(one for one in nodes.describe() if one["type"] == "akamai")["params"]
                if param["name"] == "path")
    offered = [one["value"] for one in path["suggestions"]]  # [{value, label}] since plan 64
    assert "/papi/v1/groups" in offered and "/ccu/v3/invalidate/url/production" in offered
    assert path["address_of"] == "edgegrid"


def test_the_credentials_offered_for_akamai_name_their_host(client):
    from tests._world import API, sign_in

    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Akamai",
                       type="akamai", production=VALUES, uat_uses_production=True)
    sign_in(client, people["mia"])
    found = client.get(f"/api/v1/workflows/{ids['Invoices']}/credentials?types=akamai", headers=API).json()["choices"]
    assert [(one["name"], one.get("host")) for one in found] == [("Akamai", HOST)]


def test_a_credential_whose_values_cannot_be_read_is_still_offered(client, monkeypatch):  # review of plans 69-73, m11
    """A broken box or an unreachable vault: the list of credentials answers, the host is just not said."""
    from flowyard.credentials import runtime
    from tests._world import API, sign_in

    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Akamai",
                       type="akamai", production=VALUES, uat_uses_production=True)

    def broken(*_args, **_kwargs):
        raise RuntimeError("the vault does not answer")

    monkeypatch.setattr(runtime, "reader", broken)
    sign_in(client, people["mia"])
    answer = client.get(f"/api/v1/workflows/{ids['Invoices']}/credentials?types=akamai", headers=API)
    assert answer.status_code == 200 and [(one["name"], one["host"]) for one in answer.json()["choices"]] == [("Akamai", None)]


# --- audit of 24. 12. 2026 ------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("what", "given", "objects"), [
    ("tag", "news, sport", ["news", "sport"]), ("tag", "news\n sport ,", ["news", "sport"]),
    ("tag", "{{ ['news', 'sport'] }}", ["news", "sport"]),
    ("cpcode", "{{ [123, 456] }}", [123, 456]), ("cpcode", "123, 456\n789", [123, 456, 789]),
    ("url", "https://a.example/1, https://a.example/2,/three", ["https://a.example/1", "https://a.example/2", "/three"]),
    ("url", "https://a.example/map?at=50.1,14.4", ["https://a.example/map?at=50.1,14.4"])])
def test_what_is_purged_is_cut_where_the_hint_says(akamai, what, given, objects):
    """"One a line, or separated by commas": of tags and URLs one object with commas in it went, Akamai said 201 and the
    pages stayed."""
    run_step(akamai, {"action": "purge", "purge_what": what, "objects": given})
    assert json.loads(_Akamai.seen[-1]["body"]) == {"objects": objects}


def test_a_query_keeps_nought_and_no_and_a_delete_its_body(akamai):
    _Akamai.status, _Akamai.said = 200, {"ok": True}
    run_step(akamai, {"action": "call", "method": "DELETE", "path": "/x", "body": {"ids": [1]},
                      "query": [{"name": "page", "value": "{{ json.page }}"}, {"name": "all", "value": "{{ json.all }}"}]},
             items=({"json": {"page": 0, "all": False}},))
    assert (_Akamai.seen[-1]["path"], _Akamai.seen[-1]["body"]) == ("/x?page=0&all=false", '{"ids": [1]}')


@pytest.mark.parametrize("path", ["http://[::1", "https://[x]/papi", "https://"])
def test_an_address_that_is_none_is_no_path(akamai, path):
    from flowyard.nodes.services import akamai as akamai_step
    outcome, record = run_step(akamai, {"action": "call", "path": path})
    assert outcome.status == "error" and record.error["message"] in (akamai_step.BAD_PATH, akamai_step.OTHER_HOST) and _Akamai.seen == []


def test_a_path_that_is_no_address_says_so(akamai):
    outcome, record = run_step(akamai, {"action": "call", "path": "/papi/{{ json.p }}/x"}, items=({"json": {"p": "a\nb"}},))
    assert outcome.status == "error" and _Akamai.seen == [] and "InvalidURL" not in json.dumps(record.error)
