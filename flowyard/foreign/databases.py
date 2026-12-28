# SPDX-License-Identifier: AGPL-3.0-or-later
"""n8n's PostgreSQL and MySQL (plan 89) as Flowyard's query with parameters: a query as it is, its $1 a %s with a value of
its own; and for reading, putting in, changing and deleting rows, the statement those settings stand for. What a table's
columns take from the item as it comes has none. The format is the export's; nothing of n8n's code or texts."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ..nodes.values import as_dict, as_list
from .expressions import by_expression
from .made import Made, Mapper, Said, chosen, names_of, rows_of
from .texts import Texts, marked, path_of
from .typed import names_in

NUMBERED = re.compile(r"\$([0-9]{1,4})(?![0-9])(:\w+|~)?")
ONE_EXPRESSION = re.compile(r"\{\{[^{}]*\}\}")
SIMPLE = re.compile(r"[\w.\[\]\"-]+(?:\|\w+)*")  # an expression that holds together by itself: a field, behind filters or not
MAX_ROWS = 200  # of parameters
CONDITIONS = {"equal": "=", "!=": "!=", "LIKE": "LIKE", ">": ">", "<": "<", ">=": ">=", "<=": "<=",
              "IS NULL": "IS NULL", "IS NOT NULL": "IS NOT NULL"}


# --- a query of its own -------------------------------------------------------------------------------------------------

def _whole_expression(text: str) -> str | None:
    """What stands in the {{ }} of a text that is one of them."""
    return text.strip()[2:-2].strip() if ONE_EXPRESSION.fullmatch(text.strip()) else None


def _elements(source: str) -> list[str] | None:
    """The elements of an expression that is a list, [a, 'b, c']; None for any other."""
    texts = Texts()
    code = texts.out_of(source)
    if not code.startswith("["):
        return None
    depth, edges = 0, [0]  # the bracket and the commas between the elements
    for at, sign in enumerate(code):
        depth += (sign in "([{") - (sign in ")]}")
        if not depth and at < len(code) - 1:  # it ends before the source does: [a, b][0]
            return None
        if depth == 1 and sign == ",":
            edges.append(at)
    found = [code[start + 1:end].strip() for start, end in zip(edges, [*edges[1:], len(code) - 1])]
    return [texts.back_into(one) for one in found if one]


def _parameters(p: dict[str, Any], version: float, said: Said) -> list[str]:
    """The values for $1, $2…: an expression, or several between commas; the first version named fields of the item."""
    if version < 2:
        fields = names_of(as_dict(p.get("additionalFields")).get("queryParams"), said, "parameters")
        return ["{{ json" + path_of(name.split(".")) + " }}" for name in fields]
    given = as_dict(p.get("options")).get("queryReplacement")
    if isinstance(given, list):
        return [said.text(one, "parameters") for one in given]
    text = said.text(given, "parameters")
    source = _whole_expression(text)
    if source is not None and (elements := _elements(source)) is not None:
        return ["{{ " + one + " }}" for one in elements]
    plain, back = marked(text)
    found = [back(part).strip() for part in plain.split(",")]
    return found if any(found) else []


def _doubled(source: str) -> str:
    """An expression inside a query, each % of what it gives doubled; nothing is an empty text, as in every other."""
    source = source.strip()
    if source.endswith(("|number", "|length", "|int")):
        return f" {source} "
    one = source if SIMPLE.fullmatch(source) else f"({source})"
    return f' {one}{"" if source.endswith("|text") else "|text"}|replace("%", "%%") '


def _as_asked(found: list[str], wanted: list[int], said: Said) -> dict[str, Any]:
    """The values as the query asks for them, one for each of its $2, $1, $1."""
    if len(found) == 1 and len({*wanted}) > 1 and (source := _whole_expression(found[0])) is not None:  # it gives them all
        if wanted == [*range(1, len(wanted) + 1)]:
            return {"parameters_list": found[0]}
        found = ["{{ (" + source + f")[{number}]" + " }}" for number in range(min(max(wanted), MAX_ROWS))]
    there = range(1, len(found) + 1)
    said.dropped.extend(f"${number}" for number in dict.fromkeys(wanted) if number not in there)
    return {"parameters": [{"value": found[number - 1] if number in there else ""} for number in wanted]}


def _query(p: dict[str, Any], version: float, said: Said) -> dict[str, Any]:
    """The query with its values as parameters. Without any, $5 is a price, or for the server to refuse, there as here; a %
    is always doubled, also one the item brings."""
    asked = said.template(p.get("query", ""), "query")
    query, back = marked(asked, _doubled)
    found = _parameters(p, version, said)
    if (source := _whole_expression(asked)) is not None:
        said.dropped.extend(f"queryReplacement: {one}" for one in found)
        return {"query": "{{ (" + source + ')|replace("%", "%%") }}'}
    signs = list(NUMBERED.finditer(query)) if found else []
    if odd := [sign[0] for sign in signs if sign[2]]:  # a list or a name in place of a value: no parameter does that
        said.dropped += [*odd, f"queryReplacement: {', '.join(found)}"]
        signs = []
    query = query.replace("%", "%%")
    if not signs:
        return {"query": back(query)}
    return {"query": back(NUMBERED.sub("%s", query)), **_as_asked(found, [int(sign[1]) for sign in signs], said)}


# --- the other operations -----------------------------------------------------------------------------------------------

class NoStatement(Exception):
    """These settings have no statement of their own."""


@dataclass
class Statement:
    """A statement as it is put together: its names quoted, its values as parameters."""
    said: Said
    postgres: bool  # MySQL otherwise
    values: list[dict[str, str]] = field(default_factory=list)

    def name(self, given: Any) -> str:
        """A name of a table or a column, chosen in a list there or typed; the % doubled, as in every query with parameters.
        One that comes from the item has none: nothing here quotes it, and it could end the statement."""
        given, sign = chosen(given), '"' if self.postgres else "`"
        if not given or not isinstance(given, str) or given.startswith("="):
            raise NoStatement
        return sign + given.replace(sign, sign * 2).replace("%", "%%") + sign

    def names(self, given: Iterable[Any]) -> str:
        return ", ".join(map(self.name, given))

    def value(self, given: Any, column: Any = "") -> str:
        """The place of a value; one that is no text keeps its kind, a list or an object goes as JSON."""
        self.said.typed += names_in(given, str(chosen(column)))
        if isinstance(given, (dict, list)):
            given = json.dumps(given, ensure_ascii=False)
        self.values.append({"value": self.said.value(given, "parameters")})
        return "%s"

    def equal(self, columns: dict[str, Any]) -> list[str]:
        return [f"{self.name(name)} = {self.value(value, name)}" for name, value in columns.items()]

    def row(self, columns: dict[str, Any]) -> str:
        """A new row, as it stands behind INSERT INTO and the table."""
        return f"({self.names(columns)}) VALUES ({', '.join(self.value(value, name) for name, value in columns.items())})"


def _table(p: dict[str, Any], sql: Statement) -> str:
    schema = chosen(p.get("schema")) if sql.postgres else None
    return (f"{sql.name(schema)}." if schema else "") + sql.name(p.get("table"))


def _where(p: dict[str, Any], sql: Statement) -> str:
    found = []
    for row in rows_of(p, "where", "values"):
        condition = CONDITIONS.get(str(row.get("condition", "equal")))
        if condition is None or not row.get("column"):  # without it more rows would be reached
            raise NoStatement
        found.append(f"{sql.name(row['column'])} {condition}")
        if not condition.startswith("IS"):
            found[-1] += f" {sql.value(row.get('value', ''), row['column'])}"
    if not found:
        return ""
    return " WHERE " + (" OR " if p.get("combineConditions") == "OR" else " AND ").join(found)


def _columns(p: dict[str, Any]) -> dict[str, Any]:
    """The columns with their values as they are defined in the node; none when the item gives them as it comes."""
    columns = as_dict(p.get("columns"))
    if columns:
        return as_dict(columns.get("value")) if columns.get("mappingMode", "defineBelow") == "defineBelow" else {}
    rows = rows_of(p, "valuesToSend", "values") if p.get("dataMode") == "defineBelow" else []
    return {str(row["column"]): row.get("value") for row in rows if row.get("column")}


def _matched(p: dict[str, Any], columns: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the columns a row is found by, those that change), each with its value."""
    names = [str(name) for name in as_list(as_dict(p.get("columns")).get("matchingColumns"))]
    if p.get("columnToMatchOn"):  # the older settings have the key and its value apart
        names = [str(chosen(p["columnToMatchOn"]))]
        columns = {**columns, names[0]: p.get("valueToMatchOn")}
    match = {name: columns.get(name) for name in names}
    rest = {name: value for name, value in columns.items() if name not in match}
    if not match or not rest or None in match.values():  # one without a value: more rows would be reached
        raise NoStatement
    return match, rest


def _select(p: dict[str, Any], options: dict[str, Any], sql: Statement, table: str) -> str:
    columns = sql.names(one for one in as_list(options.get("outputColumns")) if one != "*")
    text = f"SELECT {columns or '*'} FROM {table}{_where(p, sql)}"
    order = [f"{sql.name(row['column'])} {'DESC' if row.get('direction') == 'DESC' else 'ASC'}"
             for row in rows_of(p, "sort", "values") if row.get("column")]
    if order:
        text += f" ORDER BY {', '.join(order)}"
    limit = p.get("limit")
    if p.get("returnAll"):
        return text
    if by_expression(limit) and (source := _whole_expression(sql.said.text(limit, "parameters"))) is not None:
        sql.values.append({"value": "{{ (" + source + ")|int }}"})
        return f"{text} LIMIT %s"
    return f"{text} LIMIT {sql.said.whole(limit, 1, 10**9, 50, 'limit')}"


def _insert(p: dict[str, Any], options: dict[str, Any], sql: Statement, table: str) -> str:
    columns, skip = _columns(p), options.get("skipOnConflict")
    if not columns:
        raise NoStatement
    if sql.postgres:
        return f"INSERT INTO {table} {sql.row(columns)}{' ON CONFLICT DO NOTHING' if skip else ''} RETURNING *"
    return f"INSERT{' IGNORE' if skip else ''} INTO {table} {sql.row(columns)}"


def _update(p: dict[str, Any], _options: dict[str, Any], sql: Statement, table: str) -> str:
    match, rest = _matched(p, _columns(p))
    text = f"UPDATE {table} SET {', '.join(sql.equal(rest))} WHERE {' AND '.join(sql.equal(match))}"
    return f"{text} RETURNING *" if sql.postgres else text


def _upsert(p: dict[str, Any], _options: dict[str, Any], sql: Statement, table: str) -> str:
    columns = _columns(p)
    match, rest = _matched(p, columns)
    text = f"INSERT INTO {table} {sql.row({**columns, **match})}"  # the older settings have the key apart
    if sql.postgres:
        changed = ", ".join(f"{sql.name(name)} = EXCLUDED.{sql.name(name)}" for name in rest)
        return f"{text} ON CONFLICT ({sql.names(match)}) DO UPDATE SET {changed} RETURNING *"
    changed = ", ".join(f"{sql.name(name)} = VALUES({sql.name(name)})" for name in rest)
    return f"{text} ON DUPLICATE KEY UPDATE {changed}"


def _delete(p: dict[str, Any], options: dict[str, Any], sql: Statement, table: str) -> str:
    command = p.get("deleteCommand", "truncate")
    more = " CASCADE" if sql.postgres and options.get("cascade") else ""
    if command == "truncate":
        again = " RESTART IDENTITY" if sql.postgres and p.get("restartSequences") else ""
        return f"TRUNCATE TABLE {table}{again}{more}"
    if command == "drop":
        return f"DROP TABLE {table}{more}"
    where = _where(p, sql)
    if command != "delete" or not where:  # never every row where nobody said so
        raise NoStatement
    return f"DELETE FROM {table}{where}"


STATEMENTS = {"select": _select, "insert": _insert, "update": _update, "upsert": _upsert, "deleteTable": _delete}
# what a statement that changes rows gives there; here it gives the item with sql.rows_changed
CHANGED = {"affectedRows": "sql.rows_changed", **dict.fromkeys(("insertId", "changedRows", "warningStatus", "fieldCount"))}
# options that are taken, or that change nothing here
KEPT = ("queryReplacement", "outputColumns", "skipOnConflict", "cascade", "connectionTimeout", "delayClosingIdleConnection",
        "largeNumbersOutput")


def _database(step: str) -> Mapper:
    def mapped(p: dict[str, Any], version: float, said: Said) -> Made | None:
        operation, options = p.get("operation", "insert"), as_dict(p.get("options"))
        if operation == "executeQuery":
            params = _query(p, version, said)
        elif operation in STATEMENTS:
            sql = Statement(said, postgres=step == "postgres")
            try:
                params = {"query": STATEMENTS[operation](p, options, sql, _table(p, sql))}
            except NoStatement:
                return None
            if sql.values:
                params["parameters"] = sql.values
        else:
            return None
        said.rest(options, KEPT, "options.")
        return Made(step, params, names=CHANGED)
    return mapped


MAPPERS: dict[str, Mapper] = {"postgres": _database("postgres"), "mySql": _database("mysql")}
