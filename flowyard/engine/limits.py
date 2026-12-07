# SPDX-License-Identifier: AGPL-3.0-or-later
"""What expressions (expressions.py) and their regular expressions (patterns.py) share, apart from both
so that neither imports the other at its start: the error of an expression and the size budget of the
evaluation that runs in this context (review of plan 18, I1)."""
from __future__ import annotations

import contextvars

from jinja2.sandbox import SecurityError


class ExpressionError(Exception):
    """An expression could not be parsed or evaluated (including sandbox violations)."""


# Remaining budget of the evaluation running in this context (None outside evaluate_string).
_budget: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar("flowyard_expr_budget",
                                                                         default=None)


def _charge(size: int) -> None:
    budget = _budget.get()
    if budget is None:
        return
    budget[0] -= max(size, 0)
    if budget[0] < 0:
        raise SecurityError("the expression produces too much data")
