# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code shape: no function or method above 100 lines, no module above 600 lines.

A function is measured from its `def` to the last line of its body, without the functions and
classes defined inside it: those are measured on their own, under a dotted name (`Class.method`,
`outer.inner`). A long function is split into named steps, a long module into a package. A function
that has to stay long goes into EXCEPTIONS with the reason; the list may only shrink, so an exception
that no longer exceeds the limit fails the test. Migrations (flowyard/migrations/versions/) are left
out: each is written once and never edited again.
"""
# Adapted from Jellyscope (same author).
import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.guard

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = REPO_ROOT / "flowyard" / "migrations" / "versions"
FUNCTION_LIMIT = 100
MODULE_LIMIT = 600
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

# "path/from/the/repository.py:dotted.name" -> why the function stays longer than FUNCTION_LIMIT.
EXCEPTIONS: dict[str, str] = {}


def checked_files() -> list[Path]:
    files = [REPO_ROOT / "run.py", REPO_ROOT / "manage.py", *sorted((REPO_ROOT / "flowyard").rglob("*.py"))]
    return [path for path in files if MIGRATIONS not in path.parents]


def _span(node: ast.AST) -> int:
    return node.end_lineno - node.lineno + 1


def long_functions(source: str, limit: int) -> list[str]:
    """The dotted names of the functions and methods of `source` longer than `limit` lines."""
    found = []

    def walk(node: ast.AST, path: tuple[str, ...]) -> int:
        """Check the functions below `node`; return the lines their outermost definitions span."""
        nested = 0
        for child in ast.iter_child_nodes(node):
            if isinstance(child, DEFINITIONS):
                name = (*path, child.name)
                inner = walk(child, name)
                if not isinstance(child, ast.ClassDef) and _span(child) - inner > limit:
                    found.append(".".join(name))
                nested += _span(child)
            else:
                nested += walk(child, path)
        return nested

    walk(ast.parse(source), ())
    return sorted(found)


def repo_long_functions() -> list[str]:
    found = []
    for path in checked_files():
        relative = path.relative_to(REPO_ROOT).as_posix()
        found += [f"{relative}:{name}" for name in long_functions(path.read_text(encoding="utf-8"), FUNCTION_LIMIT)]
    return found


def test_checked_files_are_the_application_without_migrations():
    files = checked_files()
    assert REPO_ROOT / "run.py" in files and REPO_ROOT / "manage.py" in files
    assert REPO_ROOT / "flowyard" / "web" / "login.py" in files
    assert REPO_ROOT / "flowyard" / "migrations" / "env.py" in files
    assert not [path for path in files if MIGRATIONS in path.parents]


def test_no_function_is_longer_than_100_lines():
    found = repo_long_functions()
    assert [key for key in found if key not in EXCEPTIONS] == [], \
        f"split these into named steps (limit {FUNCTION_LIMIT} lines) or add an exception with the reason"
    assert [key for key in EXCEPTIONS if key not in found] == [], \
        "these exceptions no longer exceed the limit (or no longer exist): delete them from EXCEPTIONS"
    assert all(reason.strip() for reason in EXCEPTIONS.values()), "every exception needs a reason"


def test_no_module_is_longer_than_600_lines():
    too_long = []
    for path in checked_files():
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > MODULE_LIMIT:
            too_long.append(f"{path.relative_to(REPO_ROOT).as_posix()} has {lines} lines")
    assert too_long == [], f"split these modules into a package (limit {MODULE_LIMIT} lines)"


def test_length_check_catches_a_long_function():
    # 101 lines: the def and 100 statements.
    assert long_functions("def too_long():\n" + "    x = 1\n" * 100, 100) == ["too_long"]
    assert long_functions("async def too_long():\n" + "    x = 1\n" * 100, 100) == ["too_long"]
    assert long_functions("def just_fits():\n" + "    x = 1\n" * 99, 100) == []
    # Counted from the def: the decorator line does not push a function of 100 lines over the limit.
    assert long_functions("@decorated\ndef just_fits():\n" + "    x = 1\n" * 99, 100) == []
    nested = "def outer():\n    def inner():\n" + "        x = 1\n" * 100 + "    return inner()\n"
    assert long_functions(nested, 100) == ["outer.inner"]
    method = "class Box:\n    def run(self):\n" + "        x = 1\n" * 100
    assert long_functions(method, 100) == ["Box.run"]
