# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ask OSV (https://osv.dev, the source pip-audit and Dependabot read too) about every pinned
dependency: the Python packages of requirements*.txt and constraints.txt, and every package of the
editor's frontend/package-lock.json (design 0.1, 6.11). Prints what is known to be vulnerable and
exits with 1 then; 0 when nothing is. Sends only package names and versions.

    .venv/bin/python tools/check_vulnerabilities.py
"""
from __future__ import annotations

import json
import re
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BATCH = "https://api.osv.dev/v1/querybatch"
PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)")
PER_REQUEST = 1000  # the most queries OSV takes at once


def packages() -> list[tuple[str, str, str]]:
    """(ecosystem, name, version) of every pin, each once."""
    found: set[tuple[str, str, str]] = set()
    for name in ("requirements.txt", "requirements-dev.txt", "constraints.txt"):
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
            line = line.partition("#")[0].strip()
            if not line or line.startswith("-"):  # -r, -c
                continue
            pinned = PIN.match(line)
            if pinned is None:
                sys.exit(f"{name}: no pin, so nobody can be asked about it: {line}")
            found.add(("PyPI", pinned.group(1).lower(), pinned.group(2)))
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    for path, entry in lock["packages"].items():
        if path:
            found.add(("npm", path.rsplit("node_modules/", 1)[-1], entry["version"]))
    return sorted(found)


def _post(url: str, body: dict) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "flowyard-osv-check"})
    with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310 - a fixed https address
        return json.load(answer)


def main(post: Callable[[str, dict], dict] = _post) -> int:
    asked = packages()
    known: dict[tuple[str, str, str], list[str]] = {}
    waiting: list[tuple[tuple[str, str, str], dict]] = [(one, {}) for one in asked]  # with the page of its answer to ask for
    while waiting:
        part, waiting = waiting[:PER_REQUEST], waiting[PER_REQUEST:]
        answer = post(BATCH, {"queries": [{"package": {"ecosystem": ecosystem, "name": name}, "version": version, **page}
                                          for (ecosystem, name, version), page in part]})
        for (one, _page), result in zip(part, answer["results"], strict=True):
            if not isinstance(result, dict) or not set(result) <= {"vulns", "next_page_token"} \
                    or not isinstance(result.get("vulns", []), list):
                sys.exit(f"OSV gave no answer about {' '.join(one)}: {result}")
            known.setdefault(one, []).extend(vuln["id"] for vuln in result.get("vulns", []))
            if result.get("next_page_token"):
                waiting.append((one, {"page_token": result["next_page_token"]}))
    vulnerable = [f"{' '.join(one)}: {', '.join(ids)}" for one, ids in known.items() if ids]
    for line in vulnerable:
        print(line)
    print(f"{len(asked)} packages asked about at OSV: "
          + (f"{len(vulnerable)} with known vulnerabilities" if vulnerable else "no known vulnerabilities"))
    return 1 if vulnerable else 0


if __name__ == "__main__":
    sys.exit(main())
