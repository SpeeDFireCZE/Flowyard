# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps a workflow is made of (design of the editor, E3): REGISTRY by type, and describe() for
the editor (GET /api/v1/node-types), its texts in the reader's language."""
from __future__ import annotations

from typing import Any

from .. import i18n
from .base import GROUPS, KINDS, NodeType
from . import code, compare, data, files, flow, forms, markup, packages, respond, sections, steps, variables
from .services import (ai, akamai, approval, chat, chattrigger, email, form_wait, ftp, graphql, jira, jira_trigger,
                       mailtrigger, notify, smb, sql, ssh)

# in the order the store shows them within a section
STEPS = tuple(step for module in (steps, flow, respond, data, files, markup, email, ftp, ssh, smb, graphql, sql, mailtrigger,
                                  chat, forms, notify, ai, compare, approval, chattrigger, variables, akamai, jira,
                                  jira_trigger, code, packages, form_wait) for step in module.STEPS)

__all__ = ["GROUPS", "KINDS", "REGISTRY", "NodeType", "describe", "param_of"]

REGISTRY: dict[str, type[NodeType]] = {step.type: step for step in STEPS}
BUILT_IN = frozenset(REGISTRY)  # the steps Flowyard has itself; custom steps join REGISTRY (plan 59)


def param_of(type: str, name: str) -> dict[str, Any]:
    """The parameter `name` of a step; {} of one nobody has (a draft of a custom step, an older editor)."""
    step = REGISTRY.get(type)
    return step.param_named(name) if step else {}


def _param(param: dict[str, Any]) -> dict[str, Any]:
    """A parameter for the editor: texts translated; choices as [{"value", "label"}]."""
    shown = {key: value for key, value in param.items()
             if key not in ("choice_labels", "label_values", "choice_groups", "suggestion_labels")}
    shown.update(label=i18n.translate_with(param["label"], None, **param.get("label_values", {})),
                 required=bool(param.get("required")))
    if "hint" in param:
        shown["hint"] = i18n.translate(param["hint"])
    if "range" in param:  # of a number, with what is said of another (plan 96)
        low, high, why = param["range"]
        shown["range"] = [low, high, i18n.translate(why)]
    if "choices" in param:
        labels = param.get("choice_labels", {})
        shown["choices"] = [{"value": value, "label": i18n.translate(labels[value]) if value in labels else value}
                            for value in param["choices"]]
    if "suggestions" in param:  # values offered to pick, anything else typed too (plan 64)
        named = param.get("suggestion_labels", {})
        shown["suggestions"] = [{"value": value, "label": i18n.translate(named[value]) if value in named
                                 else str(value)} for value in param["suggestions"]]
    if "columns" in param:  # a rows param's columns (plan 66), each as a param is given
        shown["columns"] = [_param({"default": "", **column}) for column in param["columns"]]
    if "choice_groups" in param:  # the choices by groups, for the editor's picker (plan 73)
        shown["choice_groups"] = [{"label": i18n.translate(label), "values": list(values)}
                                  for label, values in param["choice_groups"]]
    return shown


def describe() -> list[dict[str, Any]]:
    """Every step as the editor shows it, in the order of their groups: the built-in ones, then the custom steps
    installed (plan 59)."""
    order = {group: number for number, group in enumerate(GROUPS)}
    return [describe_one(step) for step in sorted(REGISTRY.values(), key=lambda step: order[step.group])]


def describe_one(step: Any) -> dict[str, Any]:
    """One step as the editor shows it (a draft's preview too, plan 60: a type not registered)."""
    custom = step.type not in BUILT_IN
    section = sections.section_of(step, custom=custom)
    return {"type": step.type, "label": i18n.translate(step.label), "description": i18n.translate(step.description),
            "group": step.group, "section": section, "section_label": i18n.translate(sections.LABELS[section]),
            "section_order": sections.ORDER[section],  # the store's sections (plan 69)
            "type_version": step.type_version,  # a new step is made in it (plan 66)
            # several fields filled at once by a menu of the window (plan 64: the Webhook's signature)
            "fill_ins": [{"label": fill["label"], "values": dict(fill["values"])} for fill in step.fill_ins],
            "inputs": list(step.inputs), "outputs": list(step.outputs),
            "counted_outputs": step.counted_outputs,  # how many numbered outputs it uses (plan 53: Switch)
            "optional_outputs": step.optional_outputs,  # outputs a switch param turns off (plan 74: Switch's Other)
            "input_labels": {name: i18n.translate(label) for name, label in step.input_labels.items()},
            "output_labels": {name: i18n.translate(label) for name, label in step.output_labels.items()},
            "settings_tab": step.settings_tab,
            # the whole input at once: it fails as one, so On error of an item does not apply (review M3)
            "batch": step.run_batch is not None,
            "by_item_when": step.by_item_when,  # but item by item when this choice is made (plan 20)
            "credentials": [{"name": slot["name"], "label": i18n.translate(slot["label"]), "types": list(slot["types"]),
                             **({"shown_when": slot["shown_when"]} if slot.get("shown_when") else {})}
                            for slot in step.credential_slots],  # what it takes (plan 21), when (4. 12.)
            # "expression": a number that may be worked out (plan 96); every text may
            "params": [{**_param(param), **({"expression": True} if step.works_out(param) else {})} for param in step.params],
            # a custom step (plan 59): the built-in step whose icon it takes, and which file it is
            "icon": step.data.get("icon") if custom else None,
            "custom": {"id": step.data["id"], "version": step.data["version"]} if custom else None}
