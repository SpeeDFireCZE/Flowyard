# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 64 (the owner, 8. 12.: all of the groups found): a step's field may offer values to pick while anything else may still be
typed (the CSV separator, the time zone, the date pattern, the HTTP code), a step may offer to fill several fields at
once (the Webhook's signature), and Schedule's time is picked with a time picker."""
from __future__ import annotations

from flowyard import i18n, nodes


def _step(step_type: str) -> dict:
    return next(one for one in nodes.describe() if one["type"] == step_type)


def _param(step_type: str, name: str) -> dict:
    return next(param for param in _step(step_type)["params"] if param["name"] == name)


def _values(param: dict) -> list:
    return [one["value"] for one in param["suggestions"]]


def test_the_csv_separators_are_offered_by_name():
    for step in ("toFile", "fromFile"):
        delimiter = _param(step, "delimiter")
        assert _values(delimiter) == [",", ";", "\t", "|"]
        assert {one["value"]: one["label"] for one in delimiter["suggestions"]}["\t"] == "Tab"


def test_the_tab_s_name_is_said_in_czech():
    assert i18n.translate("Tab", "cs") == "Tabulátor"


def test_every_time_zone_is_offered_utc_first():
    zones = _values(_param("dateTime", "zone"))
    assert zones[0] == "UTC" and "Europe/Prague" in zones and len(zones) > 300 and len(zones) == len(set(zones))


def test_the_common_date_patterns_are_offered():
    offered = _values(_param("dateTime", "pattern"))
    assert {"DD.MM.YYYY", "DD.MM.YYYY HH:mm", "YYYY-MM-DD", "MM/DD/YYYY", "HH:mm"} <= set(offered)


def test_the_common_http_codes_are_offered_with_their_names():
    code = _param("respondToWebhook", "code")
    assert _values(code) == [200, 201, 204, 301, 302, 400, 401, 403, 404, 409, 422, 429, 500, 503]
    assert {one["value"]: one["label"] for one in code["suggestions"]}[404] == "404 Not Found"


def test_the_webhook_offers_to_fill_in_a_signature():
    step = _step("webhookTrigger")
    fills = {one["label"]: one["values"] for one in step["fill_ins"]}
    assert list(fills) == ["GitHub", "Gitea", "Shopify"]
    assert fills["GitHub"] == {"signature_header": "X-Hub-Signature-256", "signature_algorithm": "sha256",
                               "signature_encoding": "hex", "signature_prefix": "sha256="}
    assert fills["Gitea"] == {"signature_header": "X-Gitea-Signature", "signature_algorithm": "sha256",
                              "signature_encoding": "hex", "signature_prefix": ""}
    assert fills["Shopify"] == {"signature_header": "X-Shopify-Hmac-Sha256", "signature_algorithm": "sha256",
                                "signature_encoding": "base64", "signature_prefix": ""}
    choices = {param["name"]: [one["value"] for one in param.get("choices", [])] for param in step["params"]}
    for values in fills.values():
        for name, value in values.items():
            assert name in choices and (not choices[name] or value in choices[name]), (name, value)


def test_a_step_without_fill_ins_says_none():
    assert _step("set")["fill_ins"] == []


def test_schedule_s_time_is_picked_with_a_time_picker():
    assert _param("scheduleTrigger", "at")["widget"] == "time"
