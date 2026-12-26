# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned dependencies: every package the application and its tests install has one exact version,
written down once.

requirements.txt names what the application uses, requirements-dev.txt what the tests add, and
constraints.txt the versions of everything those packages pull in. Following the requirements of
the installed packages (with their environment markers and extras) from requirements-dev.txt must
reach exactly the pinned packages, each installed at its pinned version: a package that a new
version starts to need, or one that it no longer needs, fails the test until the files say so.
"""
from importlib import metadata
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

pytestmark = pytest.mark.guard

REPO_ROOT = Path(__file__).resolve().parent.parent
REQUIREMENT_FILES = ("requirements.txt", "requirements-dev.txt", "constraints.txt")
OPTIONS = {"-c constraints.txt", "-r requirements.txt"}


def requirement_lines(file: str) -> list[str]:
    """The lines of a requirements file without comments and blank lines."""
    lines = (line.split("#", 1)[0].strip() for line in (REPO_ROOT / file).read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line]


def pins(file: str) -> dict[str, Requirement]:
    """Normalized name -> requirement, for the packages written in one file (not in the files it includes)."""
    found = (Requirement(line) for line in requirement_lines(file) if not line.startswith("-"))
    return {canonicalize_name(requirement.name): requirement for requirement in found}


def installed_with(file: str) -> list[Requirement]:
    """What `pip install -r file` asks for: its own packages and those of the files it includes with -r."""
    included = [line.split(None, 1)[1] for line in requirement_lines(file) if line.startswith("-r ")]
    return [*pins(file).values(), *(requirement for name in included for requirement in installed_with(name))]


def needed_packages(roots: list[Requirement]) -> tuple[set[str], set[str]]:
    """The normalized names of the roots and of everything they need in this environment, and those
    of them that are not installed."""
    todo = [(canonicalize_name(root.name), extra) for root in roots for extra in ("", *root.extras)]
    seen: set[tuple[str, str]] = set()
    missing: set[str] = set()
    while todo:
        name, extra = todo.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        try:
            requires = metadata.requires(name) or []
        except metadata.PackageNotFoundError:
            missing.add(name)
            continue
        for requirement in map(Requirement, requires):
            if requirement.marker is None or requirement.marker.evaluate({"extra": extra}):
                todo += [(canonicalize_name(requirement.name), e) for e in ("", *requirement.extras)]
    return {name for name, _ in seen}, missing


def pinned_version(requirement: Requirement) -> str:
    """The version of a name==version pin ("?" for anything else, which test_every_pin_is_exact_and_single reports)."""
    specifiers = list(requirement.specifier)
    return specifiers[0].version if len(specifiers) == 1 and specifiers[0].operator == "==" else "?"


def test_requirements_use_the_constraints():
    assert "-c constraints.txt" in requirement_lines("requirements.txt")


def test_every_pin_is_exact_and_single():
    problems, pinned_in = [], {}
    for file in REQUIREMENT_FILES:
        for line in requirement_lines(file):
            if line.startswith("-"):
                if line not in OPTIONS:
                    problems.append(f"{file}: {line} (only -r requirements.txt and -c constraints.txt)")
                continue
            requirement = Requirement(line)
            specifiers = list(requirement.specifier)
            if (requirement.url or requirement.marker or len(specifiers) != 1
                    or specifiers[0].operator != "==" or "*" in specifiers[0].version):
                problems.append(f"{file}: {line} (not name==version)")
            name = canonicalize_name(requirement.name)
            if name in pinned_in:
                problems.append(f"{file}: {name} is already pinned in {pinned_in[name]}")
            pinned_in.setdefault(name, file)
    assert problems == []


def test_everything_installed_for_the_tests_is_pinned():
    pinned = {name: requirement for file in REQUIREMENT_FILES for name, requirement in pins(file).items()}
    needed, missing = needed_packages(installed_with("requirements-dev.txt"))
    assert sorted(needed - set(pinned)) == [], "needed but not pinned"
    assert sorted(set(pinned) - needed) == [], "pinned but needed by nothing"
    assert sorted(missing) == [], "pinned but not installed (pip install -r requirements-dev.txt)"
    wrong = {name: f"pinned {pinned_version(requirement)}, installed {metadata.version(name)}"
             for name, requirement in pinned.items() if metadata.version(name) != pinned_version(requirement)}
    assert wrong == {}


def test_the_constraints_say_who_needs_each_package():
    """The first part is what requirements.txt pulls in, the second only what the tests' tools add: httpcore and
    certifi, which httpx brings to every installation, stood among the tools."""
    text = (REPO_ROOT / "constraints.txt").read_text(encoding="utf-8")
    application, tools = text.split("# What the application pulls in")[1].split("# What the test tools pull in")
    with_the_application, _missing = needed_packages(installed_with("requirements.txt"))
    listed = [{canonicalize_name(line.split("==")[0]) for line in part.splitlines() if "==" in line and line[0] != "#"}
              for part in (application, tools)]
    assert sorted(listed[0] - with_the_application) == [] and sorted(listed[1] & with_the_application) == []


def test_what_the_application_imports_comes_with_its_requirements():
    """A module the application imports is installed by requirements.txt alone, not only by the tests' file: a fresh
    install (the Docker image of plan 27) has nothing else (httpx was in requirements-dev.txt only)."""
    import ast
    import sys

    imported: set[str] = set()
    for path in [*(REPO_ROOT / "flowyard").rglob("*.py"), REPO_ROOT / "run.py", REPO_ROOT / "manage.py"]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    third_party = {name for name in imported if name not in sys.stdlib_module_names and name != "flowyard"}
    providers = metadata.packages_distributions()
    with_the_application, _missing = needed_packages(installed_with("requirements.txt"))
    outside = sorted(name for name in third_party
                     if not {canonicalize_name(one) for one in providers.get(name, [name])} & with_the_application)
    assert outside == []
