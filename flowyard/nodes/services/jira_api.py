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
import io
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from ...credentials.runtime import JIRA_ADDRESS, Values, mask, secrets_of
from ...engine import StepFailed
from ...i18n_keys import N_
from ...net import client as http
from ..steps import REQUEST_MESSAGES

TRANSPORT: Any = None  # the tests put the fake Jira here
PAGE = 100  # entries asked for at once (Jira gives fewer when it wants)
CLOUD_PRODUCTS = ["jira-software"]  # a user made on Cloud gets Jira Software (Cloud asks which products)

REFUSED = N_("Jira answered {status}: {detail}")
NO_SUCH_STATUS = N_("This issue cannot go to the status “{status}” now; it can go to: {offered}.")
NO_FILE = N_("Jira's attachment is no file of this run.")


# --- Atlassian Document Format ---------------------------------------------------------------------------------

def adf_from_text(text: str) -> dict[str, Any]:
    """Plain text as ADF: paragraphs at blank lines, a line break inside one as a hardBreak."""
    content = []
    for block in str(text or "").replace("\r\n", "\n").split("\n\n"):
        block = block.strip("\n")
        if not block:
            continue
        parts: list[dict[str, Any]] = []
        for number, line in enumerate(block.split("\n")):
            if number:
                parts.append({"type": "hardBreak"})
            if line:
                parts.append({"type": "text", "text": line})
        content.append({"type": "paragraph", "content": parts})
    return {"type": "doc", "version": 1, "content": content}


BLOCKS = {"paragraph", "heading", "blockquote", "codeBlock", "listItem", "panel", "tableRow", "rule"}
NESTED = BLOCKS | {"bulletList", "orderedList"}  # a block holding one of these is read by its children


def text_from_adf(doc: Any) -> str:
    """ADF as plain text: blocks at blank lines, a hardBreak a line break, a mention, an emoji or a card by its text;
    a string stays as it is."""
    if doc is None:
        return ""
    if isinstance(doc, str):
        return doc

    def inline(node: dict[str, Any]) -> str:
        kind, attrs = node.get("type"), node.get("attrs") or {}
        if kind == "text":
            return str(node.get("text", ""))
        if kind == "hardBreak":
            return "\n"
        if kind in ("mention", "emoji", "status"):
            return str(attrs.get("text") or attrs.get("shortName") or "")
        if kind in ("inlineCard", "blockCard"):
            return str(attrs.get("url", ""))
        return "".join(inline(child) for child in node.get("content") or [] if isinstance(child, dict))

    def blocks(node: dict[str, Any]) -> list[str]:
        children = [child for child in node.get("content") or [] if isinstance(child, dict)]
        if node.get("type") in BLOCKS and not any(child.get("type") in NESTED for child in children):
            return [inline(node)]
        return [text for child in children for text in blocks(child)]

    return "\n\n".join(blocks(doc) if isinstance(doc, dict) else [])


# --- the client --------------------------------------------------------------------------------------------------

class JiraApi:
    """Jira for one credential's values; `save_file(stream, name, media type)` keeps a downloaded attachment."""

    def __init__(self, values: Values, *, timeout: float, allowed: list[str],
                 save_file: Callable[[Any, str, str], Any] | None = None) -> None:
        self.cloud = values.kind == "jira_cloud"
        self.base = str(values.get(JIRA_ADDRESS[values.kind]) or "").rstrip("/")
        self.api = "/rest/api/3" if self.cloud else "/rest/api/2"
        self.timeout, self.allowed, self.save_file = timeout, allowed, save_file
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
                               json_body=body, files=files, timeout=self.timeout, allowed=self.allowed, form=form,
                               to_file=to_file or self.save_file or _no_file, transport=TRANSPORT,
                               secret_headers=("Authorization",))
        except http.RequestFailed as failed:
            raise StepFailed(REQUEST_MESSAGES.get(failed.kind, REQUEST_MESSAGES["failed"]),
                             **mask(failed.values, masks)) from None
        if answer.status >= 400:
            raise StepFailed(REFUSED, status=answer.status, detail=mask(_said(answer.body), masks)[:500])
        return answer

    def _json(self, method: str, path: str, **given: Any) -> Any:
        answer = self._call(method, path, **given)
        return answer.body if answer.status != 204 else {}

    def read(self, path: str, params: list[tuple[str, str]] | None = None) -> Any:
        """A GET of Jira's API: its JSON (the lists a field loads, plan 67)."""
        return self._json("GET", path, params=params)

    def _text_in(self, value: Any) -> Any:
        return adf_from_text(value) if self.cloud and isinstance(value, str) else value

    def _fields_in(self, fields: dict[str, Any]) -> dict[str, Any]:
        sent = dict(fields)
        if "description" in sent:
            sent["description"] = self._text_in(sent["description"])
        return sent

    def _issue_out(self, issue: Any) -> Any:
        fields = issue.get("fields") if isinstance(issue, dict) else None
        if isinstance(fields, dict) and "description" in fields:
            fields["description_text"] = text_from_adf(fields["description"])
        return issue

    def _comment_out(self, comment: Any) -> Any:
        if isinstance(comment, dict) and "body" in comment:
            comment["body_text"] = text_from_adf(comment["body"])
        return comment

    def _issue(self, key: str) -> str:
        return f"{self.api}/issue/{_part(str(key).strip())}"

    def _comment(self, key: str, comment_id: str) -> str:
        return f"{self._issue(key)}/comment/{_part(comment_id)}"

    def _attachment(self, attachment_id: str) -> str:
        return f"{self.api}/attachment/{_part(attachment_id)}"

    def _pages(self, path: str, name: str, params: list[tuple[str, str]] = ()) -> list[Any]:
        """Every entry of a list Jira gives in pages of startAt (comments, Cloud's changelog)."""
        found: list[Any] = []
        while True:
            page = self._json("GET", path, params=[*params, ("startAt", str(len(found))), ("maxResults", str(PAGE))])
            values = page.get(name) or []
            found += values
            if not values or page.get("isLast") or len(found) >= int(page.get("total", len(found))):
                return found

    # --- issues ---

    def create_issue(self, fields: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", f"{self.api}/issue", body={"fields": self._fields_in(fields)})

    def get_issue(self, key: str, fields: list[str] | None) -> dict[str, Any]:
        params = [("fields", ",".join(fields))] if fields else []
        return self._issue_out(self._json("GET", self._issue(key), params=params))

    def search(self, jql: str, fields: list[str] | None, limit: int | None) -> list[dict[str, Any]]:
        """Every issue the JQL finds (at most `limit`, and never more than a run carries: MAX_ISSUES), each once, the
        pages followed."""
        found: list[dict[str, Any]] = []
        token: str | None = None
        from ...engine.walk import MAX_ITEMS  # here: the engine imports the steps (a circle at import)

        cap = MAX_ISSUES or MAX_ITEMS
        limit = cap if limit is None else min(limit, cap)
        while len(found) < limit:
            size = min(PAGE, limit - len(found))
            body: dict[str, Any] = {"jql": jql, "maxResults": size, "fields": fields or ["*navigable"]}
            if self.cloud:
                if token:
                    body["nextPageToken"] = token
                page = self._json("POST", f"{self.api}/search/jql", body=body)
            else:
                page = self._json("POST", f"{self.api}/search", body={**body, "startAt": len(found)})
            issues = page.get("issues") or []
            found += [self._issue_out(issue) for issue in issues]
            token = page.get("nextPageToken")
            more = bool(token) if self.cloud else len(found) < int(page.get("total") or 0)
            if not issues or not more:
                break
        return found[:limit]

    def update_issue(self, key: str, fields: dict[str, Any]) -> dict[str, Any]:
        self._json("PUT", self._issue(key), body={"fields": self._fields_in(fields)})
        return {"key": key, "updated": True}

    def delete_issue(self, key: str, subtasks: bool) -> dict[str, Any]:
        self._json("DELETE", self._issue(key), params=[("deleteSubtasks", "true" if subtasks else "false")])
        return {"key": key, "deleted": True}

    def transitions(self, key: str) -> list[dict[str, Any]]:
        return self._json("GET", f"{self._issue(key)}/transitions").get("transitions") or []

    def change_status(self, key: str, to: str) -> dict[str, Any]:
        """Through the transition whose target status (or own name) is `to`, in any case."""
        offered = self.transitions(key)
        wanted = str(to or "").strip().casefold()

        def named(one: dict[str, Any]) -> list[str]:  # its target's name and its own; a null name is none
            return [str(name) for name in ((one.get("to") or {}).get("name"), one.get("name")) if name]

        chosen = next((one for one in offered if wanted in (name.casefold() for name in named(one))), None)
        if chosen is None:
            names = ", ".join(named(one)[0] for one in offered if named(one))
            raise StepFailed(NO_SUCH_STATUS, status=str(to), offered=names or "–")
        self._json("POST", f"{self._issue(key)}/transitions", body={"transition": {"id": chosen["id"]}})
        return {"key": key, "status": (chosen.get("to") or {}).get("name") or chosen.get("name")}

    def changelog(self, key: str) -> list[dict[str, Any]]:
        if self.cloud:
            return self._pages(f"{self._issue(key)}/changelog", "values")
        found = self._json("GET", self._issue(key), params=[("expand", "changelog"), ("fields", "summary")])
        return (found.get("changelog") or {}).get("histories") or []

    def notify(self, key: str, subject: str, text: str, to: dict[str, Any]) -> dict[str, Any]:
        self._json("POST", f"{self._issue(key)}/notify", body={"subject": subject, "textBody": text, "to": to})
        return {"key": key, "notified": True}

    # --- comments ---

    def comments(self, key: str) -> list[dict[str, Any]]:
        return [self._comment_out(one) for one in self._pages(f"{self._issue(key)}/comment", "comments")]

    def get_comment(self, key: str, comment_id: str) -> dict[str, Any]:
        return self._comment_out(self._json("GET", self._comment(key, comment_id)))

    def add_comment(self, key: str, text: str) -> dict[str, Any]:
        return self._comment_out(self._json("POST", f"{self._issue(key)}/comment", body={"body": self._text_in(text)}))

    def update_comment(self, key: str, comment_id: str, text: str) -> dict[str, Any]:
        return self._comment_out(self._json("PUT", self._comment(key, comment_id), body={"body": self._text_in(text)}))

    def delete_comment(self, key: str, comment_id: str) -> dict[str, Any]:
        self._json("DELETE", self._comment(key, comment_id))
        return {"key": key, "comment_id": str(comment_id), "deleted": True}

    # --- attachments ---

    def attachments(self, key: str) -> list[dict[str, Any]]:
        found = self._json("GET", self._issue(key), params=[("fields", "attachment")])
        return list((found.get("fields") or {}).get("attachment") or [])

    def add_attachment(self, key: str, name: str, data: Any, media_type: str = "application/octet-stream") -> list[Any]:
        stream = io.BytesIO(data) if isinstance(data, bytes) else data
        return self._json("POST", f"{self._issue(key)}/attachments", files={"file": (name, stream, media_type)},
                          headers=[("X-Atlassian-Token", "no-check")])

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
        else:  # Data Center names it; only an address of this Jira is asked
            content = str(meta.get("content") or "")
            given, own = urlsplit(content), urlsplit(self.base)
            # this Jira's own scheme, host and port: the token never goes elsewhere or in clear (review of plan 70)
            if (given.scheme.lower(), given.netloc.lower()) != (own.scheme.lower(), own.netloc.lower()):
                raise StepFailed(NO_FILE)
            answer = self._call("GET", "", url=content, form="file", to_file=named)
        return meta, answer.file

    def remove_attachment(self, attachment_id: str) -> dict[str, Any]:
        self._json("DELETE", self._attachment(attachment_id))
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
        self._json("DELETE", f"{self.api}/user", params=self._who(account_or_name))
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
        found = self._json("POST", "/rest/webhooks/1.0/webhook", body=body, hide=hide)
        made = _webhook_id(found)
        if made:
            return made
        known = self.webhooks_at(url, hide=hide)
        if not known:
            raise StepFailed(REFUSED, status=201, detail="no webhook in the answer")
        return known[-1]

    def webhooks_at(self, url: str, hide: tuple[str, ...] = ()) -> list[str]:
        """Jira's ids of the webhooks that call `url`: one an earlier pass made but never heard back of."""
        found = self._json("GET", "/rest/webhooks/1.0/webhook", hide=hide or tuple(parse_qs(urlsplit(url).query)
                                                                                   .get("token", [])))
        return [made for one in (found if isinstance(found, list) else [])
                if isinstance(one, dict) and one.get("url") == url and (made := _webhook_id(one))]

    def remove_webhook(self, webhook_id: str) -> None:
        self._json("DELETE", f"/rest/webhooks/1.0/webhook/{_part(webhook_id)}")


MAX_ISSUES: int | None = None  # a search's issues; None: as many as a run carries between two steps (walk)


def _webhook_id(found: Any) -> str:
    """The id at the end of a webhook's own address ("self"); "" when there is none."""
    address = found.get("self") if isinstance(found, dict) else None
    return str(address).rstrip("/").rsplit("/", 1)[-1] if address else ""


def _part(value: Any) -> str:
    """A value as one segment of a path, quoted whole: a slash or a question mark in it reaches no other path."""
    return quote(str(value), safe="")


def _said(body: Any) -> str:
    """Jira's words of a refusal: errorMessages, then errors by field."""
    if isinstance(body, dict):
        words = [str(one) for one in body.get("errorMessages") or []]
        words += [f"{field}: {said}" for field, said in (body.get("errors") or {}).items()]
        if words:
            return "; ".join(words)
    return str(body or "")[:300]


def _no_file(_stream: Any, _name: str, _kind: str) -> Any:
    raise StepFailed(NO_FILE)
