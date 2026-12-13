# SPDX-License-Identifier: AGPL-3.0-or-later
"""`{{ ... }}` expressions in node parameters, evaluated with Jinja2's ImmutableSandboxedEnvironment.

Rules:
- Only strings that contain `{{` are expressions; everything else is returned unchanged.
- Only `{{ }}` output tags are allowed (no `{% %}` statements); `{# #}` comments are dropped.
- A string that is exactly one `{{ expr }}` (surrounding whitespace ignored) keeps the native
  type of the result (number, bool, dict, list, None). Anything else renders to a string, where
  None/undefined render as "", booleans as true/false and dicts/lists as JSON.
- Context (flowyard/engine/walk.py): json (current item's data), binary (its files: name, mime,
  size only), index, items (the step's input, as data), steps (step name -> output items' data),
  workflow ({id, name}), execution ({id, environment, started_at}), now (aware UTC datetime). No
  environment variables, no file content, no imports.
- `secret` is SECRET_MARK, a mark only: HTTP Request puts its Secret credential there as it sends (plan 80), so the
  value is never in an expression's result nor in a run's records.
- `json.field` prefers the dict key over a dict method of the same name (so `json.items`
  is the field "items", not dict.items).

The sandbox looks into plain data only (security audit of 12. 12.: `vars` held the run, and {{ vars.run.credential(7) }}
gave a credential's value): attributes are read and methods called on text, numbers, lists, dicts, sets, dates and
times and the mappings it trusts (SafeMapping), and only its own functions are called; any other object that gets into
an expression's names stays closed. It blocks attributes starting with "_" and internal attributes (raising at once,
not rendering as empty), mutating methods of list/dict/set, and the cheap
memory-amplification tricks we know of (repetition with `*` incl. nested lists, huge powers,
`%`/format/padding widths, `replace`, `join`, `indent`). On top of the per-operation limits,
one evaluation has a cumulative budget (MAX_EVALUATION_SIZE): every guarded operation and
every element produced by `map` is charged, and the result (native value or rendered text,
counting shared references as JSON would) must fit as well. `dict` is a plain constructor
(no `dict.fromkeys`) and `batch`/`slice` are not available (both repeat one value n times).
It does not bound CPU time and is not a proof against every amplification (risk 4 of the design
of 0.1).
"""
# Taken from the prototype (spike/flowyard_spike/engine/expressions.py, same author) with its tests;
# the context of Flowyard's engine (flowyard/engine/walk.py) adds `binary`, `steps` and `execution`.


from __future__ import annotations

import json
import math
import re
import secrets
import shlex
import threading
from collections.abc import Mapping
import time as clock
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from jinja2 import ChainableUndefined, TemplateSyntaxError, Undefined, nodes, pass_context, pass_eval_context
from jinja2.filters import sync_do_join
from jinja2.sandbox import ImmutableSandboxedEnvironment, SecurityError
from markupsafe import Markup

from . import StepFailed, patterns
from .limits import ExpressionError, _budget, _charge

MAX_SEQUENCE_RESULT = 1_000_000  # max estimated size of str/list made by *, replace, join, indent
MAX_POWER_BITS = 100_000  # max estimated bit length of an int produced by `**`
MAX_PAD_WIDTH = 10_000  # max width for center/ljust/rjust/zfill/indent/format widths
# Cumulative size (characters/elements, shared references counted) one evaluation may produce.
# Large enough for real data passing through (HTTP bodies are capped at 10 MiB).
MAX_EVALUATION_SIZE = 16_000_000
MAX_ERROR_SOURCE = 200
_CACHE_LIMIT = 2048


class SafeMapping(Mapping):  # noqa: B024 - a base: its subclasses give the three methods of a Mapping
    """A mapping an expression may read as a dict of data (`vars`): its keys and a Mapping's own methods, nothing else
    public; what it keeps is in __slots__ with a leading underscore (tests/test_expression_objects.py holds every
    subclass to it)."""

    __slots__ = ()


# What an expression may look into: exactly these types (a subclass may carry more than data: a credential's Values
# is a dict), the mappings the sandbox trusts and what is not there (Undefined).
_DATA = frozenset({str, bytes, int, float, bool, type(None), list, tuple, dict, set, frozenset, range,
                   datetime, date, time, timedelta, timezone,
                   # what a date gives for its parts, and the text of the filters tojson, e and safe (code review of
                   # the audit: (json.x | tojson).replace(...) and now.isocalendar().week were closed)
                   type(date.min.isocalendar()), clock.struct_time, Markup})
# The kinds whose own ways of making a value are called: now.strptime(text, form), now.fromisoformat(text) are the
# only way to read a date from text (code review of the audit). Not a dict's or a list's: fromkeys repeats one value.
_MAKERS = frozenset({datetime, date, time, timedelta, str, bytes, int, float})
_NO_OWNER = object()
_OWN_FORMAT = object()  # on the function the sandbox itself puts in place of a text's format (wrap_str_format)


def _is_data(value: Any) -> bool:
    return type(value) in _DATA or isinstance(value, (SafeMapping, Undefined))


def to_jsonable(value: Any) -> Any:
    """Convert a value to plain JSON types (fresh objects, no shared references)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Undefined):
        return None
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset, range)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _safe_dict(*args: Any, **kwargs: Any) -> dict:
    """`dict(...)` for expressions: the constructor only, without dict.fromkeys."""
    return dict(*args, **kwargs)


def _finalize(value: Any) -> Any:
    if value is None or isinstance(value, Undefined):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        _charge(len(value))
        return value
    if isinstance(value, (dict, list, tuple)):
        _charge(estimated_size(value, MAX_EVALUATION_SIZE + 1))
        return json.dumps(to_jsonable(value), ensure_ascii=False)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


_FIELD = re.compile(r"\{[^{}]*\}")
_LONG_NUMBER = re.compile(r"\d{5,}")
_PERCENT_SPEC = re.compile(r"%(?:\([^)]*\))?[^a-zA-Z%]*[a-zA-Z%]")


def _check_str_format(template: str) -> None:
    for field in _FIELD.findall(template):
        if _LONG_NUMBER.search(field):
            raise SecurityError("format width or precision is too large")
    if re.search(r":[^{}]*\{", template):
        raise SecurityError("nested format fields are not allowed")


def _check_percent_format(template: str) -> None:
    """For `%` formatting (operator and `format` filter): no huge or `*` widths."""
    for spec in _PERCENT_SPEC.findall(template):
        if "*" in spec or _LONG_NUMBER.search(spec):
            raise SecurityError("format width or precision is too large")


def _check_width(width: Any) -> None:
    if isinstance(width, int) and not isinstance(width, bool):
        if abs(width) > MAX_PAD_WIDTH:
            raise SecurityError(f"width {width} is larger than {MAX_PAD_WIDTH}")
        _charge(abs(width))  # a padded result is at least this long


def _check_result(size: int) -> None:
    if size > MAX_SEQUENCE_RESULT:
        raise SecurityError("result is too large")
    _charge(size)


def estimated_size(value: Any, budget: int = MAX_SEQUENCE_RESULT) -> int:
    """Rough size of a value counting every reference (what JSON output would contain).

    Stops counting as soon as `budget` is exceeded, so it is cheap even for aliased lists.
    """
    total = 0
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            total += len(current)
        elif isinstance(current, (list, tuple)):
            total += len(current) + 1
            if total <= budget:
                stack.extend(current)
        elif isinstance(current, Mapping):
            total += len(current) + 1
            if total <= budget:
                stack.extend(current.keys())
                stack.extend(current.values())
        else:
            total += 1
        if total > budget:
            return total
    return total


def _replace_size(text: str, old: str, new: str, count: Any = None) -> int:
    hits = text.count(old) if old else len(text) + 1
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        hits = min(hits, count)
    return len(text) + hits * max(len(new) - len(old), 0)


def _join_size(separator: str, parts: list[Any]) -> int:
    budget = MAX_SEQUENCE_RESULT + 1
    total = len(separator) * max(len(parts) - 1, 0)
    for part in parts:
        if total > budget:
            break
        total += estimated_size(part, budget)
    return total


_PAD_METHODS = {"center", "ljust", "rjust", "zfill", "expandtabs"}


# where HTTP Request's Secret credential goes (plan 80): a mark of this process, so no item's data can know it and get
# the secret put into it (code review of 1.2.0, I2)
SECRET_MARK = f"⟦secret·{secrets.token_urlsafe(12)}⟧"


class FlowyardSandbox(ImmutableSandboxedEnvironment):
    intercepted_binops = frozenset({"*", "**", "%"})

    def __init__(self) -> None:
        super().__init__(undefined=ChainableUndefined, finalize=_finalize, autoescape=False)
        # Only harmless globals; lipsum/cycler/joiner/namespace are not useful here.
        self.globals = {"range": self.globals["range"], "dict": _safe_dict, "secret": SECRET_MARK}
        # Regular expressions with a time limit (engine/patterns.py; plan 18).
        self.globals.update(patterns.GLOBALS)
        for name in ("batch", "slice"):  # fill_with repeats one value up to n times
            self.filters.pop(name, None)
        self._guard_filters()

    def _guard_filters(self) -> None:
        """Wrap filters whose output can be much larger than their input."""
        original = {name: self.filters[name]
                    for name in ("center", "indent", "format", "replace", "join", "map")}

        def center(value: Any, width: int = 80) -> str:
            _check_width(width)
            return original["center"](value, width)

        def indent(value: Any, width: Any = 4, first: bool = False, blank: bool = False) -> str:
            _check_width(width)
            text = str(value)
            per_line = len(width) if isinstance(width, str) else width if isinstance(width, int) else 0
            _check_result(len(text) + (text.count("\n") + 1) * max(per_line, 0))
            return original["indent"](value, width, first, blank)

        def format_filter(value: Any, *args: Any, **kwargs: Any) -> str:
            _check_percent_format(str(value))
            result = original["format"](value, *args, **kwargs)
            _charge(len(result))
            return result

        @pass_context
        def map_filter(context, value: Any, *args: Any, **kwargs: Any):
            # `range(n) | map(...)` repeats any per-call limit n times; charge every element
            # (references counted, so map(attribute=..., default=big) is charged too).
            for item in original["map"](context, value, *args, **kwargs):
                _charge(estimated_size(item, MAX_EVALUATION_SIZE + 1))
                yield item

        @pass_eval_context
        def replace(eval_ctx, value: Any, old: Any, new: Any, count: Any = None) -> str:
            _check_result(_replace_size(str(value), str(old), str(new), count))
            return original["replace"](eval_ctx, value, old, new, count)

        @pass_eval_context
        def join(eval_ctx, value: Any, d: str = "", attribute: Any = None) -> str:
            parts = list(value)
            _check_result(_join_size(str(d), parts))
            return sync_do_join(eval_ctx, parts, d, attribute)

        self.filters.update(center=center, indent=indent, format=format_filter, replace=replace,
                            join=join, map=map_filter)
        # a value as one word of a shell command, whatever it holds (an SSH step or block; security review of 7. 12.)
        self.filters["shell_quote"] = lambda value: shlex.quote(str(value))

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        """Only data is looked into (security audit of 12. 12.): no attribute of any other object."""
        return _is_data(obj) and super().is_safe_attribute(obj, attr, value)

    def is_safe_callable(self, obj: Any) -> bool:
        """Only the sandbox's own functions and the methods of data are called."""
        own = any(obj is one for one in self.globals.values()) \
            or getattr(obj, "__dict__", {}).get("sandbox_format") is _OWN_FORMAT
        owner = getattr(obj, "__self__", _NO_OWNER)
        data = (isinstance(owner, type) and owner in _MAKERS) or (not isinstance(owner, type) and _is_data(owner))
        return (own or data) and super().is_safe_callable(obj)

    def unsafe_undefined(self, obj: Any, attribute: str) -> Undefined:
        raise SecurityError(
            f"access to attribute {attribute!r} of {type(obj).__name__!r} object is not allowed"
        )

    def getattr(self, obj: Any, attribute: str) -> Any:
        if isinstance(obj, Mapping) and attribute in obj:
            return obj[attribute]
        if attribute.startswith("_"):  # blocked whether or not the attribute exists
            return self.unsafe_undefined(obj, attribute)
        return super().getattr(obj, attribute)

    def getitem(self, obj: Any, argument: Any) -> Any:
        if (isinstance(argument, str) and argument.startswith("_")
                and not (isinstance(obj, Mapping) and argument in obj)):
            return self.unsafe_undefined(obj, argument)
        return super().getitem(obj, argument)

    def wrap_str_format(self, value: Any):
        wrapped = super().wrap_str_format(value)
        if wrapped is not None:
            _check_str_format(value.__self__)
            wrapped.__dict__["sandbox_format"] = _OWN_FORMAT  # the sandbox's own: it may be called
        return wrapped

    def call_binop(self, context, operator: str, left: Any, right: Any) -> Any:
        if operator == "*":
            for seq, count in ((left, right), (right, left)):
                if (isinstance(seq, (str, list, tuple)) and isinstance(count, int)
                        and not isinstance(count, bool) and count > 1):
                    budget = MAX_SEQUENCE_RESULT // count + 1
                    size = estimated_size(seq, budget) * count
                    if size > MAX_SEQUENCE_RESULT:
                        raise SecurityError("result of repetition is too large")
                    _charge(size)
        elif operator == "**":
            if isinstance(left, int) and isinstance(right, int) and right > 0:
                if abs(left) > 1 and max(abs(left).bit_length(), 1) * right > MAX_POWER_BITS:
                    raise SecurityError("result of power is too large")
        elif operator == "%" and isinstance(left, str):
            _check_percent_format(left)
        return super().call_binop(context, operator, left, right)

    def call(__self, __context, __obj, *args, **kwargs):  # noqa: N805 - Jinja's signature
        owner = getattr(__obj, "__self__", None)
        name = getattr(__obj, "__name__", "")
        if isinstance(owner, str):
            if name in _PAD_METHODS:
                for arg in (*args, *kwargs.values()):
                    _check_width(arg)
            elif name == "replace" and len(args) >= 2:
                _check_result(_replace_size(owner, str(args[0]), str(args[1]), args[2] if len(args) > 2 else None))
            elif name == "join" and args:
                parts = list(args[0])
                _check_result(_join_size(owner, parts))
                args = (parts, *args[1:])
        return super().call(__context, __obj, *args, **kwargs)


_SINGLE = re.compile(r"^\s*\{\{[-+]?(?P<expr>.*?)[-+]?\}\}\s*$", re.DOTALL)


class ExpressionEngine:
    """Thread-safe evaluator with a small cache of compiled expressions."""

    def __init__(self) -> None:
        self.env = FlowyardSandbox()
        self._cache: dict[str, tuple[str, Any]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def is_expression(value: Any) -> bool:
        return isinstance(value, str) and "{{" in value

    def evaluate(self, value: Any, context: Mapping[str, Any]) -> Any:
        """Evaluate expressions anywhere inside a param value (str, dict, list). One value has one
        budget for all of its expressions (review of plan 12, I2: each row of a list had its own)."""
        if _budget.get() is not None:
            return self._evaluate(value, context)
        token, matches = _budget.set([MAX_EVALUATION_SIZE]), patterns.evaluation_started()
        try:
            return self._evaluate(value, context)
        finally:
            _budget.reset(token)
            patterns.evaluation_ended(matches)

    def _evaluate(self, value: Any, context: Mapping[str, Any]) -> Any:
        if isinstance(value, str):
            return self.evaluate_string(value, context) if "{{" in value else value
        if isinstance(value, dict):
            return {k: self._evaluate(v, context) for k, v in value.items()}
        if isinstance(value, list):
            return [self._evaluate(v, context) for v in value]
        return value

    def check(self, source: str) -> None:
        """Raise ExpressionError if the expression does not parse (used at save time)."""
        if "{{" in source:
            self._compiled(source)

    def evaluate_string(self, source: str, context: Mapping[str, Any]) -> Any:
        kind, compiled = self._compiled(source)
        # Inside evaluate() the value's budget goes on; alone, the string has one of its own.
        token = _budget.set([MAX_EVALUATION_SIZE]) if _budget.get() is None else None
        try:
            if kind == "native":
                result = compiled(**context)
                if estimated_size(result, MAX_EVALUATION_SIZE + 1) > MAX_EVALUATION_SIZE:
                    raise SecurityError("the expression produces too much data")
                return result
            return compiled.render(**context)
        except SecurityError as exc:
            raise ExpressionError(f"Not allowed in {self._short(source)}: {exc}") from None
        except (ExpressionError, StepFailed):  # a step's own failure keeps its sentence (vars refused: 13. 12.)
            raise
        except Exception as exc:  # any evaluation failure becomes a node error
            raise ExpressionError(
                f"Error in {self._short(source)}: {type(exc).__name__}: {exc}"
            ) from None
        finally:
            if token is not None:
                _budget.reset(token)

    # --- internals ---------------------------------------------------------------------

    @staticmethod
    def _short(source: str) -> str:
        return repr(source if len(source) <= MAX_ERROR_SOURCE else source[:MAX_ERROR_SOURCE] + "…")

    def _compiled(self, source: str) -> tuple[str, Any]:
        cached = self._cache.get(source)
        if cached is not None:
            return cached
        result = self._compile(source)
        with self._lock:
            if len(self._cache) >= _CACHE_LIMIT:
                self._cache.clear()
            self._cache[source] = result
        return result

    def _compile(self, source: str) -> tuple[str, Any]:
        try:
            tree = self.env.parse(source)
        except TemplateSyntaxError as exc:
            raise ExpressionError(f"Syntax error in {self._short(source)}: {exc.message}") from None
        outputs: list[nodes.Node] = []
        for node in tree.body:
            if not isinstance(node, nodes.Output):
                raise ExpressionError(
                    f"Only {{{{ }}}} expressions are supported, not statements: {self._short(source)}"
                )
            outputs.extend(node.nodes)
        expressions = [n for n in outputs if not isinstance(n, nodes.TemplateData)]
        text = [n for n in outputs if isinstance(n, nodes.TemplateData) and n.data.strip()]
        match = _SINGLE.match(source)
        try:
            if len(expressions) == 1 and not text and match:
                return "native", self.env.compile_expression(match.group("expr"), undefined_to_none=True)
            return "template", self.env.from_string(source)
        except TemplateSyntaxError as exc:
            raise ExpressionError(f"Syntax error in {self._short(source)}: {exc.message}") from None


default_engine = ExpressionEngine()
