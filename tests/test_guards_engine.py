# SPDX-License-Identifier: AGPL-3.0-or-later
"""The architecture of runs (design of runs, B10): the engine, the steps, the file store and the
HTTP client know nothing of the web; outbound HTTP goes through flowyard/net/ only."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.guard

PACKAGE = Path(__file__).resolve().parent.parent / "flowyard"
WITHOUT_WEB = ("engine", "nodes", "files", "net")
# Outbound HTTP for workflows goes through flowyard/net/ (the SSRF guard). The other users of httpx
# call fixed addresses an admin set, not what a workflow names:
HTTPX_ELSEWHERE = {
    "auth/oidc.py": "the OpenID Connect provider an admin configured (https or loopback only)",
    "auth/oidc_check.py": "the test of a connection to that provider, through oidc.py's client and routes (plan 68)",
    "updates.py": "GitHub's list of releases, a fixed address",
    "backup_places/__init__.py": "the requests of the places of backups below, in one place (ask, download)",
    "backup_places/webdav.py": "the place of backups an admin configured (Settings → Tasks and backups; plan 77)",
    "backup_places/s3.py": "the place of backups an admin configured (Settings → Tasks and backups; plan 77)",
    "backup_places/azure.py": "the place of backups an admin configured (Settings → Tasks and backups; plan 77)",
}
HTTPX_IMPORT = re.compile(r"^\s*(import\s+httpx|from\s+httpx\b)", re.MULTILINE)
WEB_IMPORT = re.compile(r"^\s*(from\s+(flowyard\.web|\.\.web|\.\.\.web)\b|from\s+\.\.\s+import\s+.*\bweb\b|"
                        r"import\s+flowyard\.web)", re.MULTILINE)


def _sources(folder: str) -> list[Path]:
    return sorted((PACKAGE / folder).rglob("*.py"))


def test_the_engine_steps_files_and_net_never_import_the_web():
    found = [f"{path.relative_to(PACKAGE)}: {match.group(0).strip()}"
             for folder in WITHOUT_WEB for path in _sources(folder)
             for match in WEB_IMPORT.finditer(path.read_text(encoding="utf-8"))]
    assert found == []
    assert all(_sources(folder) for folder in ("engine", "nodes", "files"))


def test_httpx_only_in_net_and_the_listed_modules():
    found = sorted(path.relative_to(PACKAGE).as_posix() for path in PACKAGE.rglob("*.py")
                   if HTTPX_IMPORT.search(path.read_text(encoding="utf-8")))
    assert [name for name in found if not name.startswith("net/") and name not in HTTPX_ELSEWHERE] == []
    assert set(HTTPX_ELSEWHERE) <= set(found)  # an exception that is no longer needed goes
