# SPDX-License-Identifier: AGPL-3.0-or-later
"""English in code: no Czech in comments, docstrings or names.

Comments (read with tokenize), the docstrings of modules, classes and functions (ast.get_docstring)
and names (every identifier, so definitions and uses alike) must not contain a Czech letter, and a
name must be plain ASCII. Other strings are not checked: they quote GUI texts, hold test data or
name a language in that language (LANGUAGE_NAMES). Czech belongs only in
flowyard/translations/cs.json and docs/.
"""
# Adapted from Jellyscope (same author).
import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

pytestmark = pytest.mark.guard

REPO_ROOT = Path(__file__).resolve().parent.parent
CZECH_LETTERS = re.compile("[áčďéěíňóřšťúůýžÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ]")
DOCUMENTED = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def checked_files() -> list[Path]:
    return [REPO_ROOT / "run.py", REPO_ROOT / "manage.py", *sorted((REPO_ROOT / "flowyard").rglob("*.py")),
            *sorted((REPO_ROOT / "tests").rglob("*.py"))]


def non_english(source: str) -> list[str]:
    """Every Czech comment, docstring and name of `source`, as "line: snippet"."""
    findings = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and CZECH_LETTERS.search(token.string):
            findings.append((token.start[0], token.string))
        elif token.type == tokenize.NAME and not token.string.isascii():
            findings.append((token.start[0], f"name {token.string}"))
    for node in ast.walk(ast.parse(source)):
        docstring = ast.get_docstring(node, clean=False) if isinstance(node, DOCUMENTED) else None
        for offset, line in enumerate((docstring or "").splitlines()):
            if CZECH_LETTERS.search(line):
                findings.append((node.body[0].lineno + offset, f"docstring {line.strip()}"))
    return [f"{line}: {snippet}" for line, snippet in sorted(findings)]


def test_checked_files_are_the_code_and_the_tests():
    files = checked_files()
    assert REPO_ROOT / "run.py" in files and REPO_ROOT / "manage.py" in files
    assert REPO_ROOT / "flowyard" / "i18n.py" in files
    assert REPO_ROOT / "flowyard" / "migrations" / "versions" / "0001_foundation.py" in files
    assert REPO_ROOT / "tests" / "browser" / "walkthrough.py" in files


def test_comments_docstrings_and_names_are_english():
    findings = []
    for path in checked_files():
        relative = path.relative_to(REPO_ROOT).as_posix()
        findings += [f"{relative}:{finding}" for finding in non_english(path.read_text(encoding="utf-8"))]
    assert findings == [], "write these comments, docstrings and names in English"


def test_english_check_catches_czech():
    assert non_english("# přidej uzel\n") == ["1: # přidej uzel"]
    assert non_english('"""Vrátí počet."""\n') == ["1: docstring Vrátí počet."]
    assert non_english("počet = 1\n") == ["1: name počet"]
    assert non_english('name = "Čeština"\n') == []


def test_english_check_reads_every_docstring_and_name():
    source = ('class Box:\n    """Krabička."""\n\n    def run(self):\n        """Spustí.\n\n        Dvakrát."""\n\n'
              'def tidy(naïve=1):\n    return naïve\n')
    assert non_english(source) == ["2: docstring Krabička.", "5: docstring Spustí.", "7: docstring Dvakrát.",
                                   "9: name naïve", "10: name naïve"]


def test_english_check_lets_english_and_strings_through():
    source = ('"""Count the nodes - one per line."""\n'
              '# A dash – and an arrow → are fine in English.\n'
              'LANGUAGE_NAMES = {"cs": "Čeština"}\n'
              'label = f"Přihlásit {LANGUAGE_NAMES}"\n')
    assert non_english(source) == []
