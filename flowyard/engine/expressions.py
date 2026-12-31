# SPDX-License-Identifier: AGPL-3.0-or-later
"""`{{ ... }}` expressions in node parameters, evaluated with Jinja2 in the sandbox of sandbox.py.

Rules:
- Only strings that contain `{{` are expressions; everything else is returned unchanged.
- Only `{{ }}` output tags are allowed (no `{% %}` statements); `{# #}` comments are dropped, but `${#x}` of a shell is none, nor is a `{#` that
  nothing ends.
- A string that is exactly one `{{ expr }}` (surrounding whitespace ignored) keeps the native
  type of the result (number, bool, dict, list, None), a copy of the item's data, never a part of the item itself.
  Anything else renders to a string, where None/undefined render as "", booleans as true/false and dicts/lists as JSON.
- Context (flowyard/engine/walk.py): json (current item's data), binary (its files: name, mime,
  size only), index, items (the step's input, as data), steps (step name -> output items' data),
  origin (step name -> the data of its item this one was made of: links.py), workflow ({id, name}),
  execution ({id, environment, started_at}), now (aware UTC datetime). No environment variables, no
  file content, no imports.
- `secret` is SECRET_MARK, a mark only: HTTP Request puts its Secret credential there as it sends (plan 80), so the
  value is never in an expression's result nor in a run's records.
- `json.field` prefers the dict key over a dict method of the same name (so `json.items`
  is the field "items", not dict.items)."""
# Taken from Flowyard's prototype (same author) with its tests; the context of the engine (walk.py) adds `binary`, `steps`
# and `execution`.
from __future__ import annotations

import itertools
import re
import threading
from collections.abc import Mapping
from datetime import date
from typing import Any

from jinja2 import nodes
from jinja2.sandbox import SecurityError

from ..masking import begun
from ..strict_json import whole
from . import StepFailed
from .explained import Explained, of_javascript, of_type
from .filters import as_number
from .limits import ExpressionError, evaluation_budget, out_of_time
from .plain import native
from .sandbox import SECRET_MARK, FlowyardSandbox, SafeMapping

__all__ = ["SECRET_MARK", "ExpressionEngine", "ExpressionError", "SafeMapping", "default_engine", "split"]
MAX_ERROR_SOURCE = 200
MAX_ERROR_DETAIL = 300
# of one text, which is compiled whole: a hundred thousand took 1.6 GB, and nobody else went on for four seconds
MAX_EXPRESSIONS, MAX_LETTERS = 5000, 100_000
_CACHE_LIMIT, _CACHE_LETTERS = 2048, 2_000_000  # compiled texts kept, and their letters (forty bytes each)

_BEGINS = re.compile(r"\{#")
_SINGLE = re.compile(r"^\s*\{\{[-+]?(?P<expr>.*?)[-+]?\}\}\s*$", re.DOTALL)


def split(text: str) -> tuple[list[str], list[str]]:
    """(the texts between, the {{ }} expressions) as {{.*?}} would split them, by finding, not a pattern: a text of
    many "{{" never takes time growing with its square (GitHub's code scanning of 1.2.0)."""
    between, expressions, at = [], [], 0
    while (start := text.find("{{", at)) >= 0 and (end := text.find("}}", start + 2)) >= 0:
        between.append(text[at:start])
        expressions.append(text[start:end + 2])
        at = end + 2
    between.append(text[at:])
    return between, expressions


def _with_its_braces(source: str) -> str:
    """The text with each {# that begins no comment written so that Jinja reads it as text; one pass."""
    if "{#" not in source:
        return source
    last_end, made = source.rfind("#}"), []
    at = done = 0  # where `between` begins in the source; up to where the source is in `made`
    for between, expression in itertools.zip_longest(*split(source), fillvalue=""):
        for found in _BEGINS.finditer(between):
            start = at + found.start()
            if source[start - 1:start] == "$" or start + 2 > last_end:
                made += [source[done:start], "{{ '{#' }}"]
                done = start + 2
        at += len(between) + len(expression)
    return "".join(made) + source[done:]


class ExpressionEngine:
    """Thread-safe evaluator with a small cache of compiled expressions."""

    def __init__(self) -> None:
        self.env = FlowyardSandbox()
        self._cache: dict[str, tuple[str, Any]] = {}
        self._letters = 0  # of the texts in it
        self._lock = threading.Lock()

    def evaluate(self, value: Any, context: Mapping[str, Any], *, dates: bool = False) -> Any:
        """Evaluate expressions anywhere inside a param value (str, dict, list). One value has one
        budget for all of its expressions (review of plan 12, I2: each row of a list had its own).
        `dates`: a {{ }} that is a date gives the date (to a database), not its ISO text."""
        with evaluation_budget():
            return self._evaluate(value, context, dates)

    def number(self, source: str, context: Mapping[str, Any]) -> int | float:
        """The number a text gives, as its author would get it by the filter `number`; Explained when it gives none."""
        found = self.evaluate(source, context)
        try:
            return as_number(found)
        except Explained as exc:
            exc.source = self._short(source)
            raise

    def _evaluate(self, value: Any, context: Mapping[str, Any], dates: bool) -> Any:
        if isinstance(value, str):
            return self._evaluate_string(value, context, dates) if "{{" in value else whole(value)
        if isinstance(value, dict):
            return {k: self._evaluate(v, context, dates) for k, v in value.items()}
        if isinstance(value, list):
            return [self._evaluate(v, context, dates) for v in value]
        return value

    def _evaluate_string(self, source: str, context: Mapping[str, Any], dates: bool) -> Any:
        try:
            kind, compiled = self._compiled(source)
            if kind == "template":
                return whole(compiled.render(**context))
            found = compiled(**context)
            return found if dates and isinstance(found, date) else native(found)
        except Explained as exc:
            exc.source = self._short(source)
            raise
        except SecurityError as exc:
            raise ExpressionError(f"Not allowed in {self._short(source)}: {exc}") from None
        except (ExpressionError, StepFailed):  # a step's own failure keeps its sentence (vars refused: 13. 12.)
            raise
        except Exception as exc:  # any evaluation failure becomes a node error
            if isinstance(exc, TypeError) and (why := of_type(exc)) is not None:
                why.source = self._short(source)
                raise why from None
            raise ExpressionError(self._said(source, exc)) from None

    # --- internals ---------------------------------------------------------------------

    @staticmethod
    def _short(source: str) -> str:
        return repr(source if len(source) <= MAX_ERROR_SOURCE else source[:MAX_ERROR_SOURCE] + "…")

    def _said(self, source: str, error: Exception) -> str:
        """What went wrong, cut: some errors hold the whole value (audit of 24. 12.: 900 KB in the list of runs)."""
        head = f"Error in {self._short(source)}: "
        return begun(f"{head}{type(error).__name__}: {error}", len(head) + MAX_ERROR_DETAIL)

    def _compiled(self, source: str) -> tuple[str, Any]:
        cached = self._cache.get(source)
        if cached is not None:
            return cached
        with out_of_time():
            result = self._compile(source)
        with self._lock:
            if len(self._cache) >= _CACHE_LIMIT or self._letters + len(source) > _CACHE_LETTERS:
                self._cache.clear()
                self._letters = 0
            if source not in self._cache:
                self._letters += len(source)
            self._cache[source] = result
        return result

    def _compile(self, source: str) -> tuple[str, Any]:
        template = _with_its_braces(source)
        written = split(template)[1]
        if len(written) > MAX_EXPRESSIONS or sum(map(len, written)) > MAX_LETTERS:
            raise ExpressionError(f"A text has at most {MAX_EXPRESSIONS} expressions, of {MAX_LETTERS} characters in all: "
                                  f"{self._short(source)}")
        try:
            outputs: list[nodes.Node] = []
            for node in self.env.parse(template).body:
                if not isinstance(node, nodes.Output):
                    raise ExpressionError(f"Only {{{{ }}}} expressions are supported, not statements: {self._short(source)}")
                outputs.extend(node.nodes)
            expressions = [n for n in outputs if not isinstance(n, nodes.TemplateData)]
            text = [n for n in outputs if isinstance(n, nodes.TemplateData) and n.data.strip()]
            match = _SINGLE.match(source)
            if len(expressions) == 1 and not text and match:
                return "native", self.env.compile_expression(match.group("expr"), undefined_to_none=True)
            return "template", self.env.from_string(template)
        except (ExpressionError, SecurityError):  # not allowed: a part of it is worked out here already
            raise
        except Exception as exc:  # TemplateSyntaxError; brackets too deep, a number Python does not read
            if (sign := of_javascript(source)) is not None:
                raise sign from None
            detail = getattr(exc, "message", None) or begun(f"{type(exc).__name__}: {exc}", MAX_ERROR_DETAIL)
            raise ExpressionError(f"Syntax error in {self._short(source)}: {detail}") from None


default_engine = ExpressionEngine()
