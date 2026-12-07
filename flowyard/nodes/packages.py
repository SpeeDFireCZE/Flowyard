# SPDX-License-Identifier: AGPL-3.0-or-later
"""Package input, Package output and Run package (plan 38; engine/packages.py): a package's ends, and the step that
calls it from the flow. One input, one output: the items of Run package go in at Package input, what reaches Package
output comes out of Run package."""
from __future__ import annotations

from typing import Any

from ..engine import StepFailed
from ..engine.packages import NO_SUCH_PACKAGE
from ..i18n_keys import N_
from .base import NodeType, StepContext


class PackageInput(NodeType):
    type = "packageInput"
    label = N_("Package input")
    description = N_("Where a package's items come in: what Run package was given.")
    group = "logic"
    inputs = ()
    params: list[dict[str, Any]] = []

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        return {"main": list(ctx.items)}


class PackageOutput(NodeType):
    type = "packageOutput"
    label = N_("Package output")
    description = N_("What reaches it goes out of Run package.")
    group = "logic"
    outputs = ()
    params: list[dict[str, Any]] = []

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        given = getattr(ctx.run, "package_out", None)
        if given is not None:
            given.extend(ctx.items)
        return {}


class RunPackage(NodeType):
    type = "runPackage"
    label = N_("Run package")
    description = N_("Runs a package of this workflow's steps with its items, and goes on with what it gives.")
    group = "logic"
    params = [{"name": "package", "label": N_("Package"), "kind": "package", "default": "", "required": True}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        chosen = str((ctx.node.get("params") or {}).get("package") or "")
        if not chosen or ctx.package is None:
            raise StepFailed(NO_SUCH_PACKAGE)
        return {"main": ctx.package(chosen, list(ctx.items))}


STEPS: tuple[type[NodeType], ...] = (PackageInput, PackageOutput, RunPackage)
