# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repository-wide checks: version, test database backend, license headers, Python syntax.

Every file of the repository (tracked or new, without the ignored ones and the documents in
docs/) starts with the SPDX license line in the comment syntax of its type. A new
type of file fails test_every_file_type_is_decided until it gets a header in HEADERS or a place in
EXEMPT.
"""
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest

pytestmark = pytest.mark.guard

REPO_ROOT = Path(__file__).resolve().parent.parent
LICENSE = "SPDX-License-Identifier: AGPL-3.0-or-later"
SKIPPED_FOLDERS = ("docs",)
# File suffix -> the header line; shell scripts have it on the second line, under the shebang.
HEADERS = {
    ".py": f"# {LICENSE}",
    ".mako": f"# {LICENSE}",
    ".sh": f"# {LICENSE}",
    ".html": f"{{# {LICENSE} #}}",
    ".css": f"/* {LICENSE} */",
    ".svg": f"<!-- {LICENSE} -->",
    ".js": f"// {LICENSE}",
    ".vue": f"<!-- {LICENSE} -->",
    ".yml": f"# {LICENSE}",  # docker-compose.yml (plan 27)
}
NAMED_HEADERS = {"Dockerfile": f"# {LICENSE}"}  # files known by their name, not a suffix (plan 27)
# Files without a header: documents, data, settings and fonts (their licence is the OFL.txt beside
# them; "" = no suffix, only the names below).
# .tgz: the editor's dependencies as their authors packed them (frontend/vendor/, design 0.1, U6).
# .example: .env.example, settings to copy (plan 27). .webp: the README's screenshots (tools/readme_screenshots.py).
EXEMPT = {".md", ".txt", ".json", ".ini", ".woff2", ".tgz", ".example", ".webp", ""}
EXEMPT_WITHOUT_SUFFIX = {"LICENSE", "NOTICE", ".gitignore", ".dockerignore",
                         "python-minimum"}  # python-minimum: one line, "3.12"


def repository_files() -> list[PurePosixPath]:
    """Tracked and new files that git does not ignore, without docs/."""
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=REPO_ROOT,
                            capture_output=True, text=True, check=True).stdout.splitlines()
    files = sorted({PurePosixPath(line) for line in listed})
    return [path for path in files
            if path.parts[0] not in SKIPPED_FOLDERS and (REPO_ROOT / path).is_file()]


def has_header(path: PurePosixPath) -> bool:
    lines = (REPO_ROOT / path).read_text(encoding="utf-8").splitlines()
    if path.suffix == ".sh":
        return len(lines) > 1 and lines[0].startswith("#!") and lines[1] == HEADERS[".sh"]
    return bool(lines) and lines[0] == NAMED_HEADERS.get(path.name, HEADERS.get(path.suffix))


def is_decided(path: PurePosixPath) -> bool:
    if path.suffix in HEADERS or path.name in NAMED_HEADERS:
        return True
    return path.suffix in EXEMPT and (path.suffix != "" or path.name in EXEMPT_WITHOUT_SUFFIX)


def test_version():
    """The version in the code is the newest released section of CHANGELOG.md (1.0.0, the owner, 7. 12.), and the
    editor's package says the same."""
    import json
    import re

    import flowyard

    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    newest = re.search(r"^## (\d+\.\d+\.\d+)$", changelog, re.MULTILINE).group(1)
    assert flowyard.__version__ == newest
    assert json.loads((REPO_ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))["version"] == newest


def test_backend_matches_option(database_url, request):
    expected = {"sqlite": "sqlite", "postgres": "postgresql"}[request.config.getoption("--db")]
    assert database_url.split(":", 1)[0].split("+", 1)[0] == expected


def test_the_file_list_sees_the_repository():
    files = {str(path) for path in repository_files()}
    assert {"run.py", "tests/test_repo.py", "flowyard/templates/base.html", "run_tests.sh"} <= files
    assert not any(name.startswith(("docs/", ".venv/")) for name in files)


def test_every_file_has_spdx_header():
    missing = [str(path) for path in repository_files()
               if (path.suffix in HEADERS or path.name in NAMED_HEADERS) and not has_header(path)]
    assert missing == []


def test_scripts_and_fonts_are_decided():
    """Pages get small scripts with a header; fonts are binary, their licence is the OFL.txt beside them."""
    assert HEADERS[".js"] == f"// {LICENSE}"
    assert is_decided(PurePosixPath("flowyard/static/fonts/outfit/outfit-latin.woff2"))
    assert is_decided(PurePosixPath("flowyard/static/fonts/outfit/OFL.txt"))


def test_every_file_type_is_decided():
    undecided = [str(path) for path in repository_files() if not is_decided(path)]
    assert undecided == []


def test_ruff_finds_nothing():
    """Syntax a Python 3.12 would not accept (the oldest supported version) and unused or
    undefined names."""
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--target-version", "py312", "--select", "E9,F",
         "flowyard", "tests", "tools", "run.py", "manage.py"],
        cwd=REPO_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


FIXED_LIMIT = re.compile(r"(?:(?:monotonic|perf_counter|process_time|thread_time)\(\) - \w+|\b(?:took|elapsed)) <=? [0-9.]+(?![0-9.]| \* slower)")


def test_a_limit_of_time_goes_by_the_speed_of_the_machine():
    """GitHub's are several times slower at times: two releases failed there by a second or less (tests/_speed.py)."""
    fixed = [f"{path.name}:{number}" for path in sorted((REPO_ROOT / "tests").glob("test_*.py"))
             for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1) if FIXED_LIMIT.search(line)]
    assert not fixed, "write it as < seconds * slower()"
