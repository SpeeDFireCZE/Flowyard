# SPDX-License-Identifier: AGPL-3.0-or-later
"""README.md describes every environment variable Flowyard knows, and only those.

Every FLOWYARD_* name that flowyard/, run.py or manage.py mentions (code, messages, translations)
is in README.md, and every FLOWYARD_* name in README.md is read by that code: it is a whole string
constant in one of its Python files, which is what os.environ.get(), env.get() and the helpers
around them are given. The suite's own FLOWYARD_TEST_* variables are left out on both sides.
"""
import ast
import re
import subprocess
from pathlib import Path, PurePosixPath

import pytest

pytestmark = pytest.mark.guard

REPO_ROOT = Path(__file__).resolve().parent.parent
CODE = ("flowyard", "run.py", "manage.py")
VARIABLE = re.compile(r"FLOWYARD_[A-Z0-9_]+")
TEST_PREFIX = "FLOWYARD_TEST_"
# Binary files of the code (the fonts) hold no text to read.
BINARY_SUFFIXES = {".woff2"}


def code_files() -> list[PurePosixPath]:
    """Tracked and new files of the code that git does not ignore (no __pycache__)."""
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "--", *CODE], cwd=REPO_ROOT,
                            capture_output=True, text=True, check=True).stdout.splitlines()
    return sorted({PurePosixPath(line) for line in listed if (REPO_ROOT / line).is_file()})


def variables_in(text: str) -> set[str]:
    return {name for name in VARIABLE.findall(text) if not name.startswith(TEST_PREFIX)}


def variables_mentioned() -> set[str]:
    names: set[str] = set()
    for path in code_files():
        if path.suffix not in BINARY_SUFFIXES:
            names |= variables_in((REPO_ROOT / path).read_text(encoding="utf-8"))
    return names


def variables_read() -> set[str]:
    names: set[str] = set()
    for path in code_files():
        if path.suffix == ".py":
            tree = ast.parse((REPO_ROOT / path).read_text(encoding="utf-8"), filename=str(path))
            names |= {node.value for node in ast.walk(tree)
                      if isinstance(node, ast.Constant) and isinstance(node.value, str)
                      and VARIABLE.fullmatch(node.value) and not node.value.startswith(TEST_PREFIX)}
    return names


def variables_in_readme() -> set[str]:
    return variables_in((REPO_ROOT / "README.md").read_text(encoding="utf-8"))


def test_the_scan_sees_the_code():
    """Against a check that finds nothing: a variable of the server and one of manage.py."""
    assert {"FLOWYARD_DATA_DIR", "FLOWYARD_NEW_PASSWORD"} <= variables_read()
    assert "FLOWYARD_DATA_DIR" in variables_in_readme()


def test_every_variable_of_the_code_is_in_the_readme():
    assert sorted(variables_mentioned() - variables_in_readme()) == []


def test_every_variable_of_the_readme_is_read_by_the_code():
    assert sorted(variables_in_readme() - variables_read()) == []


def test_the_readme_names_every_tab_of_the_settings_and_no_plan_of_ours():
    """The plans are not published; their numbers say nothing to a reader."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert re.findall(r"\bplans? \d+\w*", readme) == []
    page = (REPO_ROOT / "flowyard" / "templates" / "settings" / "page.html").read_text(encoding="utf-8")
    tabs = [name.split("#")[0] for name in re.findall(r'\("[\w-]+", _\("([^"]+)"\)\)', page)]
    listed = re.search(r"\*Settings\* \(admins\) has the tabs (.+?):\n", readme, re.S).group(1)
    assert len(tabs) > 10 and re.findall(r"\*([^*]+)\*", listed) == tabs
