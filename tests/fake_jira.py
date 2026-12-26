# SPDX-License-Identifier: AGPL-3.0-or-later
"""A fake Jira for the tests (plan 70), Cloud (REST v3, Basic auth, ADF, the enhanced search with nextPageToken) or
Data Center (REST v2, a personal access token, plain text, the search with startAt), built from Atlassian's
documentation. `handle` answers an httpx.Request (httpx.MockTransport). Pages hold PAGE entries at most, so paging is
always exercised. `requests` lists "METHOD path" of every request; `bodies` the JSON bodies sent. `installed` puts a
fake Jira in the client's place; KINDS gives each kind's credential values and host."""
from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from flowyard.net import guard
from flowyard.nodes.services import jira_api
from tests.fakes.http import transport

SITE = "https://acme.atlassian.net"
EMAIL = "olivia@example.com"
API_TOKEN = "atatt3xffgf0-made-up-token-of-a-test"
ADDRESS = "https://jira.example.com/jira"
PAT = "NjE2-made-up-personal-access-token"
PAGE = 2
CLOUD = {"site": SITE, "email": EMAIL, "api_token": API_TOKEN}
DATA_CENTER = {"address": ADDRESS, "token": PAT}
KINDS = {"jira_cloud": (CLOUD, "acme.atlassian.net"), "jira_dc": (DATA_CENTER, "jira.example.com")}


class FakeJira:
    def __init__(self, kind: str = "jira_cloud") -> None:
        self.kind = kind
        self.cloud = kind == "jira_cloud"
        self.base = urlsplit(SITE if self.cloud else ADDRESS).path.rstrip("/")
        self.api = "/rest/api/3" if self.cloud else "/rest/api/2"
        self.issues: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, list[dict[str, Any]]] = {}
        self.attachments: dict[str, dict[str, Any]] = {}
        self.users: dict[str, dict[str, Any]] = {}
        self.webhooks: dict[str, dict[str, Any]] = {}
        self.notified: list[dict[str, Any]] = []
        self.requests: list[str] = []
        self.bodies: list[Any] = []
        self.refuse_webhooks = False  # 403 to a webhook's registration: no rights
        # the review of plans 69-73: a registration Jira makes but whose answer is lost (a timeout), an empty 201,
        # and a registration Jira refuses as bad (400: its JQL)
        self.lose_created_answer = False
        self.empty_created = False
        self.bad_webhook, self.bad_webhook_status = False, 400
        self.nameless_content = False  # the content served without its name (Cloud's media host after its 303)
        self.down = False
        self.next = 10000

    # --- what a test sets up ---------------------------------------------------------------------------------

    def add_issue(self, key: str, summary: str, *, status: str = "To Do", description: Any = None) -> dict[str, Any]:
        self.next += 1
        issue = {"id": str(self.next), "key": key, "fields": {"summary": summary, "status": {"name": status},
                                                               "description": description, "attachment": []}}
        self.issues[key] = issue
        return issue

    # --- the provider ---------------------------------------------------------------------------------------

    def _authorized(self, request: httpx.Request) -> bool:
        given = request.headers.get("authorization", "")
        if self.cloud:
            return given == "Basic " + base64.b64encode(f"{EMAIL}:{API_TOKEN}".encode()).decode()
        return given == f"Bearer {PAT}"

    def _text(self, value: Any) -> Any:
        """What a text field holds: ADF for Cloud (a plain string is refused, as v3 does), a string for DC."""
        if self.cloud and isinstance(value, str):
            raise ValueError("Cloud takes Atlassian Document Format here")
        return value

    def _hook_address(self, number: Any) -> str:
        return f"https://x{self.base}/rest/webhooks/1.0/webhook/{number}"

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(f"{request.method} {path}")
        if self.down:
            raise httpx.ConnectError("Jira is down", request=request)
        if not self._authorized(request):
            return httpx.Response(401, json={"errorMessages": ["You are not authenticated."], "errors": {}})
        if not path.startswith(self.base):
            return httpx.Response(404)
        path = path[len(self.base):]
        query = {key: values[0] for key, values in parse_qs(request.url.query.decode()).items()}
        body = None
        if request.headers.get("content-type", "").startswith("application/json") and request.content:
            body = json.loads(request.content)
            self.bodies.append(body)
        try:
            return self._route(request, path, query, body)
        except ValueError as error:
            return httpx.Response(400, json={"errorMessages": [str(error)], "errors": {}})

    def _route(self, request: httpx.Request, path: str, query: dict[str, str], body: Any) -> httpx.Response:
        method, api = request.method, self.api
        # the lists a field loads (plan 67)
        if method == "GET" and path in (f"{api}/project/search", f"{api}/project"):
            listed = [{"id": "10000", "key": "ACME", "name": "Acme"}, {"id": "10001", "key": "OPS", "name": "Ops"}]
            return httpx.Response(200, json={"values": listed, "isLast": True} if path.endswith("/search") else listed)
        if method == "GET" and path == f"{api}/issuetype":
            return httpx.Response(200, json=[{"id": "1", "name": "Task"}, {"id": "2", "name": "Bug"}])
        if method == "GET" and path == f"{api}/priority":
            return httpx.Response(200, json=[{"id": "1", "name": "High"}, {"id": "2", "name": "Low"}])
        if method == "GET" and path == f"{api}/status":
            return httpx.Response(200, json=[{"id": "1", "name": "To Do"}, {"id": "3", "name": "Done"}])
        if path == "/rest/webhooks/1.0/webhook" and method == "GET":
            return httpx.Response(200, json=[{"self": self._hook_address(number), **hook}
                                             for number, hook in self.webhooks.items()])
        if path == "/rest/webhooks/1.0/webhook" and method == "POST":
            if self.refuse_webhooks:
                return httpx.Response(403, json={"errorMessages": ["You do not have permission."], "errors": {}})
            if self.bad_webhook:
                return httpx.Response(self.bad_webhook_status, json={"errorMessages": [f"The JQL is not valid: {body['url']}"],
                                                 "errors": {}})
            self.next += 1
            self.webhooks[str(self.next)] = body
            if self.lose_created_answer:
                raise httpx.ReadTimeout("Jira made it but its answer is lost", request=request)
            if self.empty_created:
                return httpx.Response(201)
            return httpx.Response(201, json={"self": self._hook_address(self.next), **body})
        if (found := re.fullmatch(r"/rest/webhooks/1.0/webhook/(\d+)", path)) and method == "DELETE":
            return httpx.Response(204 if self.webhooks.pop(found[1], None) is not None else 404)
        if path == f"{api}/issue" and method == "POST":
            fields = body["fields"]
            self._text(fields.get("description", {"type": "doc"} if self.cloud else ""))
            key = f"{fields['project']['key']}-{len(self.issues) + 1}"
            issue = self.add_issue(key, fields["summary"], description=fields.get("description"))
            return httpx.Response(201, json={"id": issue["id"], "key": key, "self": f"…/issue/{issue['id']}"})
        if path == (f"{api}/search/jql" if self.cloud else f"{api}/search") and method == "POST":
            return self._search(body)
        if found := re.fullmatch(rf"{api}/issue/([A-Z]+-\d+)", path):
            issue = self.issues.get(found[1])
            if issue is None:
                return httpx.Response(404, json={"errorMessages": ["Issue does not exist or you do not have "
                                                                   "permission to see it."], "errors": {}})
            if method == "GET":
                if query.get("expand") == "changelog" and not self.cloud:
                    return httpx.Response(200, json={**issue, "changelog": {"histories": self._history(found[1])}})
                return httpx.Response(200, json=issue)
            if method == "PUT":
                for name, value in body.get("fields", {}).items():
                    issue["fields"][name] = self._text(value) if name == "description" else value
                return httpx.Response(204)
            if method == "DELETE":
                self.issues.pop(found[1])
                return httpx.Response(204)
        if found := re.fullmatch(rf"{api}/issue/([A-Z]+-\d+)/transitions", path):
            transitions = [{"id": "11", "name": "Start", "to": {"name": "In Progress"}},
                           {"id": "21", "name": "Finish", "to": {"name": "Done"}}]
            if method == "GET":
                return httpx.Response(200, json={"transitions": transitions})
            chosen = next(one for one in transitions if one["id"] == body["transition"]["id"])
            self.issues[found[1]]["fields"]["status"] = chosen["to"]
            return httpx.Response(204)
        if (found := re.fullmatch(rf"{api}/issue/([A-Z]+-\d+)/changelog", path)) and self.cloud:
            return self._page(self._history(found[1]), query, "values")
        if (found := re.fullmatch(rf"{api}/issue/([A-Z]+-\d+)/notify", path)) and method == "POST":
            self.notified.append(body)
            return httpx.Response(204)
        if found := re.fullmatch(rf"{api}/issue/([A-Z]+-\d+)/comment", path):
            comments = self.comments.setdefault(found[1], [])
            if method == "GET":
                return self._page(comments, query, "comments")
            self.next += 1
            comment = {"id": str(self.next), "body": self._text(body["body"])}
            comments.append(comment)
            return httpx.Response(201, json=comment)
        if found := re.fullmatch(rf"{api}/issue/([A-Z]+-\d+)/comment/(\d+)", path):
            comments = self.comments.setdefault(found[1], [])
            comment = next((one for one in comments if one["id"] == found[2]), None)
            if comment is None:
                return httpx.Response(404, json={"errorMessages": ["No comment."], "errors": {}})
            if method == "GET":
                return httpx.Response(200, json=comment)
            if method == "PUT":
                comment["body"] = self._text(body["body"])
                return httpx.Response(200, json=comment)
            comments.remove(comment)
            return httpx.Response(204)
        if (found := re.fullmatch(rf"{api}/issue/([A-Z]+-\d+)/attachments", path)) and method == "POST":
            if request.headers.get("x-atlassian-token") != "no-check":
                return httpx.Response(403, json={"errorMessages": ["XSRF check failed"], "errors": {}})
            name, data = _multipart_file(request)
            self.next += 1
            attachment = {"id": str(self.next), "filename": name, "size": len(data), "mimeType": "text/plain",
                          "content": f"{SITE if self.cloud else ADDRESS}/secure/attachment/{self.next}/{name}",
                          "_data": data}
            self.attachments[attachment["id"]] = attachment
            self.issues[found[1]]["fields"]["attachment"].append(_shown(attachment))
            return httpx.Response(200, json=[_shown(attachment)])
        if found := re.fullmatch(rf"{api}/attachment/(\d+)", path):
            attachment = self.attachments.get(found[1])
            if attachment is None:
                return httpx.Response(404, json={"errorMessages": ["No attachment."], "errors": {}})
            if method == "DELETE":
                self.attachments.pop(found[1])
                for issue in self.issues.values():
                    issue["fields"]["attachment"] = [one for one in issue["fields"]["attachment"]
                                                     if one["id"] != found[1]]
                return httpx.Response(204)
            return httpx.Response(200, json=_shown(attachment))
        if (found := re.fullmatch(rf"{api}/attachment/content/(\d+)", path)) and self.cloud \
                or (found := re.fullmatch(r"/secure/attachment/(\d+)/.+", path)) and not self.cloud:
            attachment = self.attachments[found[1]]
            return httpx.Response(200, content=attachment["_data"], headers={
                "content-type": "application/octet-stream",
                "content-disposition": "attachment" if self.nameless_content
                else f'attachment; filename="{attachment["filename"]}"'})
        if path == f"{api}/user":
            return self._user(method, query, body)
        return httpx.Response(404)

    def _search(self, body: dict[str, Any]) -> httpx.Response:
        matching = [issue for issue in self.issues.values() if body["jql"] in ("", "project = ACME")]
        size = min(int(body.get("maxResults") or PAGE), PAGE)
        if self.cloud:
            start = int(body.get("nextPageToken") or 0)
            page = matching[start:start + size]
            more = start + size < len(matching)
            return httpx.Response(200, json={"issues": page, **({"nextPageToken": str(start + size)} if more else {}),
                                             "isLast": not more})
        start = int(body.get("startAt") or 0)
        return httpx.Response(200, json={"issues": matching[start:start + size], "startAt": start, "maxResults": size,
                                         "total": len(matching)})

    def _page(self, values: list[Any], query: dict[str, str], name: str) -> httpx.Response:
        start, size = int(query.get("startAt", 0)), min(int(query.get("maxResults", PAGE)), PAGE)
        page = values[start:start + size]
        return httpx.Response(200, json={name: page, "startAt": start, "maxResults": size, "total": len(values),
                                         "isLast": start + size >= len(values)})

    def _history(self, key: str) -> list[dict[str, Any]]:
        return [{"id": str(number), "items": [{"field": "status", "toString": f"step {number}"}]}
                for number in range(3)]

    def _user(self, method: str, query: dict[str, str], body: Any) -> httpx.Response:
        which = query.get("accountId") or query.get("username")
        if method == "POST":
            if self.cloud and not body.get("products"):
                raise ValueError("products is required")
            self.next += 1
            user = {"accountId": f"acc-{self.next}", "emailAddress": body["emailAddress"]} if self.cloud else \
                {"name": body["name"], "emailAddress": body["emailAddress"], "displayName": body.get("displayName")}
            self.users[user.get("accountId") or user["name"]] = user
            return httpx.Response(201, json=user)
        if which not in self.users:
            return httpx.Response(404, json={"errorMessages": ["The user does not exist."], "errors": {}})
        if method == "GET":
            return httpx.Response(200, json=self.users[which])
        self.users.pop(which)
        return httpx.Response(204)

    def transport(self) -> httpx.MockTransport:
        return transport(self.handle)


def installed(monkeypatch: Any, kind: str = "jira_cloud") -> FakeJira:
    """A fake Jira of `kind` that the client calls for the rest of the test."""
    fake = FakeJira(kind)
    monkeypatch.setattr(jira_api, "TRANSPORT", fake.transport())
    # the guard asks DNS for the host: a public address, so no test hangs on the network
    monkeypatch.setattr(guard, "system_resolver", lambda host, port: ["93.184.216.34"])
    return fake


def _shown(attachment: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in attachment.items() if not key.startswith("_")}


def _multipart_file(request: httpx.Request) -> tuple[str, bytes]:
    """The part named "file" of a multipart body: its file name and bytes."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    for part in request.content.split(b"--" + boundary):
        head, _, data = part.partition(b"\r\n\r\n")
        if b'name="file"' in head:
            name = re.search(rb'filename="([^"]*)"', head)[1].decode()
            return name, data.rsplit(b"\r\n", 1)[0]
    raise ValueError("no part named file")
