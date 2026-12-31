# SPDX-License-Identifier: AGPL-3.0-or-later
"""One client for Jira Cloud and Jira Data Center (plan 70; the owner, 8. 12.: "API endpointy budou automaticky"),
from Atlassian's own documentation (the OpenAPI of Jira Cloud's REST v3, the REST v2 of Data Center, the webhooks'
pages). The credential's kind chooses the API:

- jira_cloud: REST v3 under the site, Basic auth of the e-mail and an API token; the enhanced search
  (/search/jql, nextPageToken); text fields in Atlassian Document Format (ADF), written from plain text and read back
  as `<field>_text` beside them; attachments' content at /attachment/content/{id}; a webhook signed by a secret.
- jira_dc: REST v2 under the address (its context path kept), a personal access token as Bearer; the search with
  startAt; text as it is; an attachment's content at the address it names; a webhook without a secret.

Every call goes through the run's guarded HTTP client (only the credential's host), its answer read as JSON; a
refusal of Jira is said in its own words (errorMessages and errors by field), every secret masked."""
from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from ...credentials.kinds import JIRA_ADDRESS
from ...credentials.runtime import Values, mask, request_failed, secrets_of
from ...engine import StepFailed
from ...engine.numbers import number
from ...i18n_keys import N_
from ...masking import cut
from ...net import client as http
from ..values import as_dict, as_list, text
from . import MAX_SAID
from .jira_adf import adf_from_text, text_from_adf

TRANSPORT: Any = None  # the tests put the fake Jira here
PAGE = 100  # entries asked for at once (Jira gives fewer when it wants)
CLOUD_PRODUCTS = ["jira-software"]  # a user made on Cloud gets Jira Software (Cloud asks which products)

REFUSED = N_("Jira answered {status}: {detail}")
NO_SUCH_STATUS = N_("This issue cannot go to the status “{status}” now; it can go to: {offered}.")
NO_FILE = N_("Jira's attachment is no file of this run.")
NO_ID = N_("“{value}” is no ID or key of Jira.")
ODD = N_("Jira's answer is not what its API gives (HTTP {status}): is the address of the credential Jira's own?")


# --- the client --------------------------------------------------------------------------------------------------

class JiraApi:
    """Jira for one credential's values; `seconds()`: how long the next call may take; `save_file(stream, name, media type)`
    keeps a downloaded attachment; `stopped` and `look`: the run's Cancel within a call, and its end between two."""

    def __init__(self, values: Values, *, seconds: Callable[[], float], allowed: list[str],
                 save_file: Callable[[Any, str, str], Any] | None = None, stopped: Callable[[], bool] | None = None,
                 look: Callable[[], None] = lambda: None) -> None:
        self.cloud = values.kind == "jira_cloud"
        self.base = str(values.get(JIRA_ADDRESS[values.kind]) or "").rstrip("/")
        self.api = "/rest/api/3" if self.cloud else "/rest/api/2"
        self.seconds, self.allowed, self.save_file, self.stopped, self.look = seconds, allowed, save_file, stopped, look
        self.secrets = secrets_of(values)
        if self.cloud:
            pair = f"{values.get('email', '')}:{values.get('api_token', '')}".encode()
            self.authorization = "Basic " + base64.b64encode(pair).decode()
        else:
            self.authorization = f"Bearer {values.get('token', '')}"

    # --- calls ---

    def _call(self, method: str, path: str, *, params: list[tuple[str, str]] | None = None, body: Any = None,
              files: dict[str, tuple[str, Any, str]] | None = None, headers: list[tuple[str, str]] = (),
              form: str = "json", url: str | None = None, hide: tuple[str, ...] = (),
              to_file: Any = None) -> http.Answer:
        masks = [*self.secrets, *(one for one in hide if one)]  # and what this call carries of its own
        try:
            answer = http.send(method, url or self.base + path, params=params or [],
                               headers=[("Authorization", self.authorization), ("Accept", "application/json"),
                                        *headers],
                               json_body=body, files=files, timeout=self.seconds(), allowed=self.allowed, form=form,
                               to_file=to_file or self.save_file or _no_file, transport=TRANSPORT,
                               secret_headers=("Authorization",), stopped=self.stopped)
        except http.RequestFailed as failed:
            raise request_failed(failed, masks) from None
        if answer.status >= 400:
            raise StepFailed(REFUSED, status=answer.status, detail=cut(mask(_said(answer.body), masks), MAX_SAID))
        return answer

    def _json(self, method: str, path: str, *, listed: bool = False, **given: Any) -> Any:
        """The object (or the list, `listed`) an address of the API answers with; ODD for anything else: a page of a proxy,
        null where an object was."""
        answer = self._call(method, path, **given)
        if not isinstance(answer.body, list if listed else dict):
            raise StepFailed(ODD, status=answer.status)
        return answer.body

    def read(self, path: str) -> list[Any]:
        """A list of Jira's API (what a field loads, plan 67)."""
        return self._json("GET", path, listed=True)

    def _text_in(self, value: Any) -> Any:
        """A text as Jira takes it: ADF for Cloud. A document read from another issue or comment goes on as it is, to Data
        Center as its text (audit of 24. 12. 2026: it was Python's text of the document)."""
        if isinstance(value, dict):
            return value if self.cloud else text_from_adf(value)
        return adf_from_text(text(value)) if self.cloud else text(value)

    def _fields_in(self, fields: dict[str, Any]) -> dict[str, Any]:
        sent = dict(fields)
        if "description" in sent:
            sent["description"] = self._text_in(sent["description"])
        return sent

    def _issue_out(self, issue: Any) -> Any:
        fields = as_dict(as_dict(issue).get("fields"))
        if "description" in fields:
            fields["description_text"] = text_from_adf(fields["description"])
        return issue

    def _comment_out(self, comment: Any) -> Any:
        if isinstance(comment, dict) and "body" in comment:
            comment["body_text"] = text_from_adf(comment["body"])
        return comment

    def _issue(self, key: str) -> str:
        return f"{self.api}/issue/{_part(key)}"

    def _comment(self, key: str, comment_id: str) -> str:
        return f"{self._issue(key)}/comment/{_part(comment_id)}"

    def _attachment(self, attachment_id: str) -> str:
        return f"{self.api}/attachment/{_part(attachment_id)}"

    def _every(self, page: Callable[[int, Any], tuple[Any, Any]], limit: int | None = None) -> list[Any]:
        """The entries of a list that comes in pages, each once: `page(gone, mark)` gives those after the `gone` first
        ones and the mark of the next page (None: that was the last). It ends at a page that brings nothing new or comes
        round (one page for ever was 100 000 items), looks at the run before each, and holds no more than a step may give
        (audit of 24. 12. 2026)."""
        from ...engine import items as item_tools  # here: the engine imports the steps (a circle at import)
        from ...engine import walk

        limit = min(walk.MAX_ITEMS, walk.MAX_ITEMS if limit is None else limit)
        found: list[Any] = []
        known: set[str] = set()
        marks: set[str] = set()
        gone, size, mark = 0, 0, None
        while len(found) < limit:
            self.look()
            entries, mark = page(gone, mark)
            entries = [one for one in as_list(entries) if isinstance(one, dict)]
            fresh = {str(one.get("id") or one.get("key") or json.dumps(one, sort_keys=True)): one for one in entries}
            fresh = {name: one for name, one in fresh.items() if name not in known}
            found += fresh.values()
            known |= fresh.keys()
            gone += len(entries)
            size += sum(item_tools.size_of({"json": one}) for one in fresh.values())
            if size > walk.MAX_BYTES:
                raise StepFailed(walk.TOO_MUCH_DATA)
            if not fresh or mark is None or str(mark) in marks:
                break
            marks.add(str(mark))
        return found[:limit]

    def _pages(self, path: str, name: str) -> list[Any]:
        """Every entry of a list Jira gives in pages of startAt (comments, Cloud's changelog)."""
        def page(gone: int, _mark: Any) -> tuple[Any, Any]:
            found = self._json("GET", path, params=[("startAt", str(gone)), ("maxResults", str(PAGE))])
            entries = found.get(name) or []
            left = not found.get("isLast") and gone + len(entries) < (number(found.get("total")) or 0)
            return entries, gone + len(entries) if left else None

        return self._every(page)

    # --- projects (what a field loads) ---

    def projects(self, gone: int) -> tuple[list[Any], bool]:
        """Cloud's projects after the `gone` first ones, a page of them, and whether there are more."""
        found = self._json("GET", f"{self.api}/project/search", params=[("startAt", str(gone)), ("maxResults", str(PAGE))])
        entries = as_list(found.get("values"))
        return entries, bool(entries) and found.get("isLast") is False

    # --- issues ---

    def create_issue(self, fields: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", f"{self.api}/issue", body={"fields": self._fields_in(fields)})

    def get_issue(self, key: str, fields: list[str] | None) -> dict[str, Any]:
        params = [("fields", ",".join(fields))] if fields else []
        return self._issue_out(self._json("GET", self._issue(key), params=params))

    def search(self, jql: str, fields: list[str] | None, limit: int | None) -> list[dict[str, Any]]:
        """Every issue the JQL finds (at most `limit`, and never more than a run carries), each once, the pages followed."""
        def page(gone: int, mark: Any) -> tuple[Any, Any]:
            body: dict[str, Any] = {"jql": jql, "maxResults": PAGE if limit is None else min(PAGE, limit),
                                    "fields": fields or ["*navigable"]}
            if self.cloud:
                found = self._json("POST", f"{self.api}/search/jql", body={**body, **({"nextPageToken": mark} if mark else {})})
                return found.get("issues"), found.get("nextPageToken") or None
            found = self._json("POST", f"{self.api}/search", body={**body, "startAt": gone})
            after = gone + len(found.get("issues") or [])
            return found.get("issues"), after if after < (number(found.get("total")) or 0) else None

        return [self._issue_out(issue) for issue in self._every(page, limit)]

    def update_issue(self, key: str, fields: dict[str, Any]) -> dict[str, Any]:
        self._call("PUT", self._issue(key), body={"fields": self._fields_in(fields)})
        return {"key": key, "updated": True}

    def delete_issue(self, key: str, subtasks: bool) -> dict[str, Any]:
        self._call("DELETE", self._issue(key), params=[("deleteSubtasks", "true" if subtasks else "false")])
        return {"key": key, "deleted": True}

    def transitions(self, key: str) -> list[dict[str, Any]]:
        found = as_list(self._json("GET", f"{self._issue(key)}/transitions").get("transitions"))
        return [{**one, "to": as_dict(one.get("to"))} for one in found if isinstance(one, dict)]

    def change_status(self, key: str, to: str) -> dict[str, Any]:
        """Through the transition whose target status (or own name) is `to`, in any case."""
        offered = self.transitions(key)
        wanted = str(to or "").strip().casefold()

        def named(one: dict[str, Any]) -> list[str]:  # its target's name and its own; a null name is none
            return [str(name) for name in (one["to"].get("name"), one.get("name")) if name]

        chosen = next((one for one in offered if wanted in (name.casefold() for name in named(one))), None)
        if chosen is None:
            names = ", ".join(named(one)[0] for one in offered if named(one))
            raise StepFailed(NO_SUCH_STATUS, status=str(to), offered=names or "–")
        self._call("POST", f"{self._issue(key)}/transitions", body={"transition": {"id": chosen["id"]}})
        return {"key": key, "status": chosen["to"].get("name") or chosen.get("name")}

    def changelog(self, key: str) -> list[dict[str, Any]]:
        if self.cloud:
            return self._pages(f"{self._issue(key)}/changelog", "values")
        found = self._json("GET", self._issue(key), params=[("expand", "changelog"), ("fields", "summary")])
        return (found.get("changelog") or {}).get("histories") or []

    def notify(self, key: str, subject: str, said: str, to: dict[str, Any]) -> dict[str, Any]:
        self._call("POST", f"{self._issue(key)}/notify", body={"subject": subject, "textBody": said, "to": to})
        return {"key": key, "notified": True}

    # --- comments ---

    def comments(self, key: str) -> list[dict[str, Any]]:
        return [self._comment_out(one) for one in self._pages(f"{self._issue(key)}/comment", "comments")]

    def get_comment(self, key: str, comment_id: str) -> dict[str, Any]:
        return self._comment_out(self._json("GET", self._comment(key, comment_id)))

    def add_comment(self, key: str, said: Any) -> dict[str, Any]:
        return self._comment_out(self._json("POST", f"{self._issue(key)}/comment", body={"body": self._text_in(said)}))

    def update_comment(self, key: str, comment_id: str, said: Any) -> dict[str, Any]:
        return self._comment_out(self._json("PUT", self._comment(key, comment_id), body={"body": self._text_in(said)}))

    def delete_comment(self, key: str, comment_id: str) -> dict[str, Any]:
        self._call("DELETE", self._comment(key, comment_id))
        return {"key": key, "comment_id": str(comment_id), "deleted": True}

    # --- attachments ---

    def attachments(self, key: str) -> list[dict[str, Any]]:
        found = self._json("GET", self._issue(key), params=[("fields", "attachment")])
        return list((found.get("fields") or {}).get("attachment") or [])

    def add_attachment(self, key: str, name: str, stream: Any, media_type: str) -> list[Any]:
        return self._json("POST", f"{self._issue(key)}/attachments", files={"file": (name, stream, media_type)},
                          headers=[("X-Atlassian-Token", "no-check")], listed=True)

    def download(self, attachment_id: str) -> tuple[dict[str, Any], Any]:
        """The attachment's metadata and its content as a file of the run (save_file), named as the attachment is (Cloud
        serves the content from its media host after a redirect, maybe without the name: review of plans 69-73)."""
        meta = self._json("GET", self._attachment(attachment_id))
        name, save = str(meta.get("filename") or ""), self.save_file or _no_file

        def named(stream: Any, given: str, kind: str) -> Any:
            return save(stream, name or given, kind)

        if self.cloud:
            answer = self._call("GET", f"{self.api}/attachment/content/{_part(attachment_id)}", form="file",
                                to_file=named)
        else:
            # Data Center names it, by the address it knows itself by; asked at the credential's own scheme, host and port:
            # the token never goes elsewhere or in clear (review of plan 70)
            content, own = urlsplit(str(meta.get("content") or "")), urlsplit(self.base)
            if not content.path.startswith("/"):
                raise StepFailed(NO_FILE)
            answer = self._call("GET", "", url=content._replace(scheme=own.scheme, netloc=own.netloc).geturl(), form="file",
                                to_file=named)
        return meta, answer.file

    def remove_attachment(self, attachment_id: str) -> dict[str, Any]:
        self._call("DELETE", self._attachment(attachment_id))
        return {"attachment_id": str(attachment_id), "removed": True}

    # --- users ---

    def _who(self, account_or_name: str) -> list[tuple[str, str]]:
        return [("accountId" if self.cloud else "username", str(account_or_name).strip())]

    def create_user(self, email: str, name: str) -> dict[str, Any]:
        """Cloud invites by the e-mail; Data Center makes the user, Jira making the password (the person sets theirs)."""
        if self.cloud:
            body: dict[str, Any] = {"emailAddress": email, "products": CLOUD_PRODUCTS}
        else:
            body = {"name": name, "emailAddress": email, "displayName": name}
        return self._json("POST", f"{self.api}/user", body=body)

    def get_user(self, account_or_name: str) -> dict[str, Any]:
        return self._json("GET", f"{self.api}/user", params=self._who(account_or_name))

    def delete_user(self, account_or_name: str) -> dict[str, Any]:
        self._call("DELETE", f"{self.api}/user", params=self._who(account_or_name))
        return {"user": str(account_or_name), "deleted": True}

    # --- webhooks (an administrator's) ---

    def register_webhook(self, name: str, url: str, events: list[str], jql: str, secret: str) -> str:
        """Jira's id of the webhook made; Cloud signs its calls with `secret` (X-Hub-Signature). The address's token
        and the secret are masked in a refusal (Jira may repeat the address); an answer without the webhook's address
        finds it by its own (review of plans 69-73)."""
        body: dict[str, Any] = {"name": name, "url": url, "events": events, "excludeBody": False,
                                "filters": {"issue-related-events-section": jql or ""}}
        if self.cloud:
            body["secret"] = secret
        hide = (*parse_qs(urlsplit(url).query).get("token", []), secret)
        made = _webhook_id(self._call("POST", "/rest/webhooks/1.0/webhook", body=body, hide=hide).body)
        if made:
            return made
        known = self.webhooks_at(url, hide=hide)
        if not known:
            raise StepFailed(REFUSED, status=201, detail="no webhook in the answer")
        return known[-1]

    def webhooks(self, hide: tuple[str, ...] = ()) -> dict[str, str]:
        """The addresses Jira's webhooks call, by their ids."""
        return {made: str(one.get("url") or "") for one in self._json("GET", "/rest/webhooks/1.0/webhook", hide=hide, listed=True)
                if (made := _webhook_id(one))}

    def webhooks_at(self, url: str, hide: tuple[str, ...] = ()) -> list[str]:
        """Jira's ids of the webhooks that call `url`: one an earlier pass made but never heard back of."""
        hide = hide or tuple(parse_qs(urlsplit(url).query).get("token", []))
        return [webhook_id for webhook_id, address in self.webhooks(hide).items() if address == url]

    def remove_webhook(self, webhook_id: str) -> None:
        self._call("DELETE", f"/rest/webhooks/1.0/webhook/{_part(webhook_id)}")


def _webhook_id(found: Any) -> str:
    """The id at the end of a webhook's own address ("self"); "" when there is none."""
    return str(as_dict(found).get("self") or "").rstrip("/").rsplit("/", 1)[-1]


def _part(value: Any) -> str:
    """A value as one segment of a path, quoted whole: a slash or a question mark in it reaches no other path, and one or two
    dots, which lead a step up (a comment called ".." was the whole issue; audit of 24. 12. 2026), are no ID."""
    value = text(value).strip()
    if value in ("", ".", ".."):
        raise StepFailed(NO_ID, value=value)
    return quote(value, safe="")


def _said(body: Any) -> str:
    """Jira's words of a refusal: errorMessages, then errors by field, or a list of them (Atlassian's gateway); else what
    came."""
    if isinstance(body, dict):
        errors = body.get("errors")
        listed = [one.get("title") or one.get("detail") or one.get("message") if isinstance(one, dict) else one
                  for one in as_list(errors)]
        by_field = [f"{field}: {text(said)}" for field, said in as_dict(errors).items()]
        words = [text(one) for one in [*as_list(body.get("errorMessages")), *listed, body.get("message")] if one]
        if words or by_field:
            return "; ".join([*words, *by_field])
    return " ".join(text(body).split())


def _no_file(_stream: Any, _name: str, _kind: str) -> Any:
    raise StepFailed(NO_FILE)
