# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sandbox of expressions (expressions.py): what `{{ }}` may look into and call, and what one may cost.

It is a list of what is allowed, not of what is not (audits of 12. and 24. 12.):

- Attributes are read of plain data only (_DATA: text, numbers, lists, dicts, dates and times) and of the mappings it
  trusts (SafeMapping), never one that starts with "_"; `vars` held the run, and {{ vars.run.credential(7) }} gave a
  credential's value.
- Called are its own functions and the methods METHODS and MAKERS name, by the exact type, some also as JavaScript names
  them (habits.py); every filter is named in filters.py or changes.py. tests/test_expression_limits.py holds the lists.
- Some work on a long text holds the interpreter's lock from its start to its end, so the whole server stands: what
  takes time by the product of two lengths has one of them bounded (filters.MAX_NEEDLE, MAX_FORM), and a number has at most
  MAX_POWER_BITS bits.
- What it makes is counted (limits.py): one evaluation makes at most MAX_EVALUATION_SIZE bytes in all, one operation that
  repeats what it was given at most MAX_SEQUENCE_RESULT characters and elements, in EVALUATION_SECONDS.

It is not a proof against every amplification (risk 4 of the design of 0.1)."""
from __future__ import annotations

import secrets
import time as clock
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
from sys import getsizeof
from types import FunctionType
from typing import Any

from jinja2 import Undefined, nodes, pass_context
from jinja2.sandbox import ImmutableSandboxedEnvironment, SecurityError, modifies_known_mutable
from jinja2.visitor import NodeTransformer

from .. import charsets
from . import changes, explained, habits, patterns
from .filters import (CONCAT, MADE, PART, VALUE, alike, check_cases, check_join, check_needle, check_result, check_short, check_width,
                      field, own_filters, pieces, replace_size)
from .formats import check_format, for_format, for_percent, percent_format, str_format
from .limits import MAX_SEQUENCE_RESULT, NEW, charge, estimated_size, own, room
from .plain import finalize, listed

MAX_POWER_BITS = 100_000  # bits of a whole number made by ** or *
MAX_FORM = 1000  # of a date's form


class SafeMapping(Mapping):  # noqa: B024 - a base: its subclasses give the three methods of a Mapping
    """A mapping an expression may read as a dict of data (`vars`): its keys and a Mapping's own methods, nothing else
    public; what it keeps is in __slots__ with a leading underscore (tests/test_expression_objects.py holds every
    subclass to it)."""

    __slots__ = ()


# What an expression may look into: exactly these types (a subclass may carry more than data: a credential's Values
# is a dict), the mappings the sandbox trusts and what is not there (Undefined). The last two: what a date gives for
# its parts (code review of the audit of 12. 12.: now.isocalendar().week was closed).
_DATA = frozenset({str, bytes, int, float, bool, type(None), list, tuple, dict, range, datetime, date, time, timedelta,
                   timezone, type(date.min.isocalendar()), clock.struct_time})
_MAPPING = frozenset({"get", "items", "keys", "values"})
_DATE = frozenset("ctime isocalendar isoformat isoweekday replace strftime timetuple toordinal weekday".split())
# The methods that are called, by the exact type of what they belong to
METHODS: dict[type, frozenset[str]] = {
    str: frozenset("""capitalize casefold center count encode endswith expandtabs find index isalnum isalpha isascii
                      isdecimal isdigit isidentifier islower isnumeric isprintable isspace istitle isupper join ljust
                      lower lstrip partition removeprefix removesuffix replace rfind rindex rjust rpartition rsplit
                      rstrip split splitlines startswith strip swapcase title translate upper zfill""".split()),
    bytes: frozenset({"decode", "hex"}),
    int: frozenset({"bit_count", "bit_length"}),
    float: frozenset({"is_integer"}),
    list: frozenset({"copy", "count", "index"}),
    tuple: frozenset({"count", "index"}),
    dict: _MAPPING | {"copy"},
    date: _DATE,
    datetime: _DATE | {"astimezone", "date", "dst", "time", "timestamp", "timetz", "tzname", "utcoffset", "utctimetuple"},
    time: frozenset({"dst", "isoformat", "replace", "strftime", "tzname", "utcoffset"}),
    timedelta: frozenset({"total_seconds"}),
    timezone: frozenset({"dst", "tzname", "utcoffset"}),
}
# The ways a date is made: now.strptime(text, form) and now.fromisoformat(text) are the only ones to read it from text
_FROM = frozenset({"fromisocalendar", "fromisoformat", "fromordinal", "fromtimestamp", "today"})
MAKERS: dict[type, frozenset[str]] = {datetime: _FROM | {"combine", "now", "strptime", "utcfromtimestamp", "utcnow"},
                                      date: _FROM, time: frozenset({"fromisoformat"})}
_PADS = frozenset({"center", "ljust", "rjust", "zfill"})
_FROM_THE_ENDS = frozenset({"lstrip", "rfind", "rindex", "rpartition", "rsplit", "rstrip", "strip"})
_CASES = frozenset({"capitalize", "casefold", "lower", "swapcase", "title", "upper"})
GROWING = {"encode": 4, "decode": 4, "hex": 2}  # how many times the bytes it was given one of these takes
# and what stands for a letter the encoding has not: &#233; is six bytes for one ("namereplace" writes 87 for two)
ERRORS = {"strict": 1, "ignore": 1, "replace": 1, "backslashreplace": 1, "xmlcharrefreplace": 2}
_NO_OWNER = object()
_OWN = object()  # on a function the sandbox itself puts in place of a method (_own)
# where HTTP Request's Secret credential goes (plan 80): a mark of this process, so no item's data can know it and get
# the secret put into it (code review of 1.2.0, I2)
SECRET_MARK = f"⟦secret·{secrets.token_urlsafe(12)}⟧"


def _is_data(value: Any) -> bool:
    return type(value) in _DATA or isinstance(value, (SafeMapping, Undefined))


# --- the environment --------------------------------------------------------------------------------------------------

def _safe_dict(*args: Any, **kwargs: Any) -> dict:
    """`dict(...)` for expressions: the constructor only, without dict.fromkeys."""
    return dict(*args, **kwargs)


class _Rewritten(NodeTransformer):
    """`a ~ b`, `a[1:]`, `[a, b]` and `{"a": b}` as the filters CONCAT, PART and MADE, which count what they make; an
    attribute that is not called through VALUE."""

    def __init__(self) -> None:
        self.called: set[int] = set()  # the ids of what is called; the tree keeps it

    def visit_Concat(self, node: nodes.Concat) -> nodes.Filter:  # noqa: N802 - Jinja's name
        self.generic_visit(node)
        return nodes.Filter(nodes.List(node.nodes, lineno=node.lineno), CONCAT, [], [], None, None, lineno=node.lineno)

    def visit_Call(self, node: nodes.Call) -> nodes.Node:  # noqa: N802
        self.called.add(id(node.node))
        return self.generic_visit(node)

    def visit_Getattr(self, node: nodes.Getattr) -> nodes.Node:  # noqa: N802
        self.generic_visit(node)
        if id(node) in self.called:
            return node
        return nodes.Filter(node, VALUE, [], [], None, None, lineno=node.lineno)

    def visit_Getitem(self, node: nodes.Getitem) -> nodes.Node:  # noqa: N802
        self.generic_visit(node)
        if not isinstance(node.arg, nodes.Slice):
            return node
        ends = [one or nodes.Const(None, lineno=node.lineno) for one in (node.arg.start, node.arg.stop, node.arg.step)]
        return nodes.Filter(node.node, PART, ends, [], None, None, lineno=node.lineno)

    def visit_List(self, node: nodes.List | nodes.Tuple | nodes.Dict) -> nodes.Node:  # noqa: N802
        self.generic_visit(node)
        return nodes.Filter(node, MADE, [], [], None, None, lineno=node.lineno)

    visit_Tuple = visit_Dict = visit_List  # noqa: N815


class FlowyardSandbox(ImmutableSandboxedEnvironment):
    intercepted_binops = frozenset({"*", "**", "%", "+"})

    def __init__(self) -> None:
        # Nothing is worked out when a text is compiled: Jinja's optimizer takes time by the third power of a chain of
        # filters, and what it gave stayed in the compiled text for good (review of the audit's changes). A finalize
        # that asks for the context says so too.
        super().__init__(undefined=explained.NotThere, optimized=False, autoescape=False,
                         finalize=pass_context(lambda _context, value: finalize(value)))
        # Only harmless globals; lipsum/cycler/joiner/namespace are not useful here.
        self.globals = {"range": self.globals["range"], "dict": _safe_dict, "secret": SECRET_MARK}
        # Regular expressions with a time limit (engine/patterns.py; plan 18).
        self.globals.update(patterns.GLOBALS)
        self.filters = {**own_filters(self.filters), **changes.FILTERS}
        self.tests["alike"] = alike

    def _generate(self, source: nodes.Template, *args: Any, **kwargs: Any) -> str:
        return super()._generate(_Rewritten().visit(source), *args, **kwargs)

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        """Only data is looked into (security audit of 12. 12.): no attribute of any other object."""
        return _is_data(obj) and super().is_safe_attribute(obj, attr, value)

    def is_safe_callable(self, obj: Any) -> bool:
        """Only the sandbox's own functions, the methods it names (METHODS, MAKERS) and a text's maketrans are called."""
        if any(obj is one for one in (*self.globals.values(), str.maketrans)) \
                or getattr(obj, "__dict__", {}).get("sandbox_own") is _OWN:
            return super().is_safe_callable(obj)
        owner, name = getattr(obj, "__self__", _NO_OWNER), getattr(obj, "__name__", "")
        if isinstance(owner, type):
            return name in MAKERS.get(owner, ())
        return name in (_MAPPING if isinstance(owner, SafeMapping) else METHODS.get(type(owner), ()))

    def unsafe_undefined(self, obj: Any, attribute: str) -> Undefined:
        if modifies_known_mutable(obj, attribute):
            raise explained.Explained(explained.CHANGES, name=attribute)
        raise SecurityError(
            f"access to attribute {attribute!r} of {type(obj).__name__!r} object is not allowed"
        )

    def getattr(self, obj: Any, attribute: str) -> Any:
        if isinstance(obj, Mapping) and attribute in obj:
            return obj[attribute]
        if attribute.startswith("_"):  # blocked whether or not the attribute exists
            return self.unsafe_undefined(obj, attribute)
        named = habits.of(obj, attribute)
        if named is None:
            return super().getattr(obj, attribute)
        return self._own(named) if isinstance(named, FunctionType) else named

    def getitem(self, obj: Any, argument: Any) -> Any:
        if (isinstance(argument, str) and argument.startswith("_")
                and not (isinstance(obj, Mapping) and argument in obj)):
            return self.unsafe_undefined(obj, argument)
        return field(super().getitem(obj, argument))

    @staticmethod
    def _own(function: FunctionType) -> FunctionType:
        """The sandbox's own: it may be called."""
        function.__dict__["sandbox_own"] = _OWN
        return function

    def wrap_str_format(self, value: Any):
        wrapped = super().wrap_str_format(value)
        if wrapped is None:
            return None
        template, by_map = value.__self__, value.__name__ == "format_map"

        def formatted(*args: Any, **kwargs: Any) -> str:
            check_format(template, str_format(template), (*args, *kwargs.values()))
            if by_map:
                return wrapped(*(for_format(template, (), one)[1] if isinstance(one, Mapping) else one for one in args), **kwargs)
            args, named = for_format(template, args, kwargs)
            return wrapped(*args, **{name: named[name] for name in kwargs})

        return self._own(formatted)

    def call_binop(self, context, operator: str, left: Any, right: Any) -> Any:
        numbers = isinstance(left, int) and isinstance(right, int)
        if operator == "*" and numbers:
            if left.bit_length() + right.bit_length() > MAX_POWER_BITS:
                raise SecurityError("result of the product is too large")
        elif operator == "*":
            for seq, count in ((left, right), (right, left)):
                if isinstance(seq, (str, bytes, list, tuple)) and isinstance(count, int) and count > 1:
                    check_result(estimated_size(seq, MAX_SEQUENCE_RESULT // count + 1) * count)
        elif operator == "**" and numbers and right > 0:
            if abs(left) > 1 and left.bit_length() * right > MAX_POWER_BITS:
                raise SecurityError("result of power is too large")
        elif operator == "%" and isinstance(left, bytes):
            raise SecurityError("a format is a text")  # "%999999999d".encode() % 1
        elif operator == "%" and isinstance(left, str):
            check_format(left, percent_format(left), right if isinstance(right, tuple) else right.values() if isinstance(right, Mapping) else (right,))
            right = for_percent(left, right)
        elif operator == "+" and isinstance(left, (str, bytes, list, tuple)) and isinstance(right, (str, bytes, list, tuple)):
            room(getsizeof(left) + getsizeof(right))
        return own(super().call_binop(context, operator, left, right))

    def call(__self, __context, __obj, *args, **kwargs):  # noqa: N805 - Jinja's signature
        if isinstance(__obj, Undefined):
            raise explained.of_nothing(__obj)
        if not callable(__obj):
            raise explained.Explained(explained.NO_FUNCTION)
        owner, name = getattr(__obj, "__self__", None), getattr(__obj, "__name__", "")
        given = (*args, *kwargs.values())
        if isinstance(owner, (str, bytes)) and name in GROWING:
            encoding, errors = ({**dict(zip(("encoding", "errors"), args, strict=False)), **kwargs}.get(one, other)
                                for one, other in (("encoding", "utf-8"), ("errors", "strict")))
            if name != "hex" and isinstance(encoding, str) and charsets.of_text(encoding) is None:
                raise SecurityError(f"no text is written in the encoding {encoding[:40]!r}")
            if name != "hex" and errors not in ERRORS:
                raise SecurityError(f"errors are one of {', '.join(ERRORS)}")
            room(GROWING[name] * getsizeof(owner) * (ERRORS[errors] if name != "hex" else 1))
        elif isinstance(owner, str):
            if name in _PADS:
                for one in given:
                    check_width(one)
            elif name == "expandtabs":
                check_result(len(owner) + owner.count("\t") * abs(next(iter(given), 8)))
            elif name in _CASES:
                check_cases(owner)
            elif name == "replace" and len(args) >= 2 and all(isinstance(one, str) for one in args[:2]):
                check_result(replace_size(owner, args[0], args[1], given[2] if len(given) > 2 else None))
            elif name == "join" and args:
                parts = listed(args[0])
                check_join(owner, parts)
                args = (parts, *args[1:])
            elif name == "translate" and args:  # what each letter becomes, at most
                table = args[0].values() if isinstance(args[0], Mapping) else args[0] if isinstance(args[0], (list, tuple)) else ()
                check_result(len(owner) * max((len(one) for one in table if isinstance(one, str)), default=1))
            elif name in ("split", "rsplit"):
                room(NEW * pieces(owner, *args, **kwargs))
            elif name == "splitlines":
                room(NEW * pieces(owner))
            if name in _FROM_THE_ENDS:
                for one in given:
                    check_needle(owner, one)
        elif isinstance(owner, (date, time)) or isinstance(owner, type):
            for one in given:
                check_short(one, MAX_FORM)
        found = super().call(__context, __obj, *args, **kwargs)
        if isinstance(owner, str) and isinstance(found, (list, tuple)):  # the text in pieces, each a text of its own
            charge(len(found) * NEW + getsizeof(owner))
        return found if name == "get" else own(found)
