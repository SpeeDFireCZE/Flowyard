# SPDX-License-Identifier: AGPL-3.0-or-later
"""A GET of a service's list for a loader (plan 67): only to the credential's own hosts, through the guard with the
administrator's allowed hosts, its answer's JSON; a refusal in the service's words, every secret masked."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ..credentials.runtime import mask, secrets_of
from ..engine import StepFailed
from ..i18n_keys import N_
from ..net import client as http
from ..nodes.steps import REQUEST_MESSAGES

REFUSED = N_("{service} refused to list them: {detail}")
NOT_ITS_HOST = N_("The credential goes only to {service}.")
NO_ANSWER = N_("{service} did not answer: {detail}")


NO_FILE = N_("{service} answered with a file, not a list.")


def _no_file(service: str) -> Any:
    def refuse(*_args: Any) -> Any:
        raise StepFailed(NO_FILE, service=service)
    return refuse


def get_json(url: str, values: Any, allowed: list[str], timeout: float, service: str,
             headers: list[tuple[str, str]]) -> Any:
    secrets = secrets_of(values)
    if (urlsplit(url).hostname or "").lower() not in [one.lower() for one in values.hosts]:
        raise StepFailed(NOT_ITS_HOST, service=service)
    try:
        answer = http.send("GET", url, params=[], headers=[("Accept", "application/json"), *headers], timeout=timeout,
                           allowed=allowed, form="json", to_file=_no_file(service), fail_status=False,
                           secret_headers=tuple(name for name, _value in headers))
    except http.RequestFailed as failed:  # in words, as the step HTTP Request says it (a refused host named)
        raise StepFailed(REQUEST_MESSAGES.get(failed.kind, REQUEST_MESSAGES["failed"]),
                         **mask(failed.values, secrets)) from None
    if answer.status >= 400:
        found = answer.body if isinstance(answer.body, dict) else {}
        said = found.get("error") or found.get("message") or found.get("detail") or found.get("title")
        detail = (said.get("message") if isinstance(said, dict) else said) or f"HTTP {answer.status}"
        raise StepFailed(REFUSED, service=service, detail=mask(str(detail), secrets)[:300])
    return answer.body
