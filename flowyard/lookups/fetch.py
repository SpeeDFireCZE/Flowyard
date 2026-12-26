# SPDX-License-Identifier: AGPL-3.0-or-later
"""A GET of a service's list for a loader (plan 67) at an address of the credential's own service (a constant, or a value of
the credential), through the guard with the administrator's allowed hosts: its answer's JSON; a refusal in the service's
words, every secret masked."""
from __future__ import annotations

from typing import Any

from ..credentials.runtime import request_failed, secrets_of
from ..engine import StepFailed
from ..i18n_keys import N_
from ..net import client as http
from ..nodes.services import refusal

REFUSED = N_("{service} refused to list them: {detail}")


def get_json(url: str, values: Any, allowed: list[str], timeout: float, service: str,
             headers: list[tuple[str, str]]) -> Any:
    try:
        answer = http.send("GET", url, params=[], headers=[("Accept", "application/json"), *headers], timeout=timeout,
                           allowed=allowed, form="json", secret_headers=tuple(name for name, _value in headers))
    except http.RequestFailed as failed:  # in words, as the step HTTP Request says it (a refused host named)
        raise request_failed(failed, secrets_of(values)) from None
    if answer.status >= 400:
        raise StepFailed(REFUSED, service=service, detail=refusal(answer, values, "error", "message", "detail", "title"))
    return answer.body
