# SPDX-License-Identifier: AGPL-3.0-or-later
"""The safeguards of the editor's dependencies (design 0.1, U6; design of the editor, E5): only
frontend/src/canvas/ imports the flow library, so swapping it touches one folder; exact versions;
a tarball of every package the lock installs on Linux x64 in frontend/vendor/, matching the
lock's hash (the editor builds without the npm registry: frontend/install.sh); and licences only
from the allowed list."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.guard

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
ALLOWED = {"MIT", "ISC", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "MPL-2.0"}  # design 0.1, U6


def _package() -> dict:
    return json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))


def _direct() -> dict[str, str]:
    package = _package()
    return {**package.get("dependencies", {}), **package.get("devDependencies", {})}


SOURCES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".tsx", ".vue", ".css")
FLOW_LIBRARY = re.compile(r"@xyflow/|@vue-flow/|\breactflow\b")  # its names, old ones too


def test_only_the_canvas_imports_the_flow_library():
    sources = [path for path in (FRONTEND / "src").rglob("*") if path.suffix in SOURCES]
    assert sources, "no editor sources"
    outside = [str(path.relative_to(FRONTEND)) for path in sources
               if "canvas" not in path.relative_to(FRONTEND / "src").parts[:1]
               and FLOW_LIBRARY.search(path.read_text(encoding="utf-8"))]
    assert outside == []


def test_the_import_guard_sees_every_kind_of_source(tmp_path):
    """Review of plan 09, M11: TypeScript and module files, and the library's other name, count."""
    assert {".ts", ".mjs", ".jsx", ".tsx", ".cjs"} <= set(SOURCES)
    assert FLOW_LIBRARY.search('import { VueFlow } from "@vue-flow/core"')
    assert not FLOW_LIBRARY.search('import { ref } from "vue"')


def test_dependencies_are_exact():
    loose = {name: version for name, version in _direct().items() if not re.fullmatch(r"\d+\.\d+\.\d+", version)}
    assert _direct() and loose == {}


def test_licences_are_allowed():
    lock = json.loads((FRONTEND / "package-lock.json").read_text(encoding="utf-8"))
    found = {path.removeprefix("node_modules/"): entry.get("license")
             for path, entry in lock["packages"].items() if path}
    assert found
    assert {name: licence for name, licence in found.items() if licence not in ALLOWED} == {}


def tarball(name: str, version: str) -> str:
    """The file name npm pack gives a package."""
    return f"{name.lstrip('@').replace('/', '-')}-{version}.tgz"


def vendored() -> dict[str, str]:
    """The tarballs frontend/vendor/ holds, by file name: every package of the lock that is not
    optional, and the optional ones of Linux x64 with glibc (the platform Flowyard builds on), with
    the lock's integrity hash. Kept in step with frontend/vendor.sh."""
    lock = json.loads((FRONTEND / "package-lock.json").read_text(encoding="utf-8"))
    wanted = {}
    for path, entry in lock["packages"].items():
        here = not entry.get("optional") or (entry.get("os") == ["linux"] and entry.get("cpu") == ["x64"]
                                             and entry.get("libc", ["glibc"]) == ["glibc"])
        if path and here:
            wanted[tarball(path.rsplit("node_modules/", 1)[-1], entry["version"])] = entry["integrity"]
    return wanted


def test_vendor_holds_every_package_the_build_installs():
    """Review of plan 09, I6 and M11: the whole tree, not only the direct dependencies, each the very
    tarball the lock names (its sha512), and nothing else."""
    wanted = vendored()
    held = {path.name: path for path in (FRONTEND / "vendor").glob("*.tgz")}
    assert {name for name in _direct()} <= {name for name in _direct() if tarball(name, _direct()[name]) in wanted}
    assert sorted(set(wanted) - set(held)) == [], "missing: run frontend/vendor.sh"
    assert sorted(set(held) - set(wanted)) == [], "not in the lock: run frontend/vendor.sh"
    wrong = [name for name, path in held.items()
             if "sha512-" + base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode() != wanted[name]]
    assert wrong == []


def test_the_workflow_page_s_preview_lets_a_finger_scroll_the_page():
    """The owner, 7. 12. (a phone): on a workflow's page, scrolling down over its preview did nothing: the canvas
    kept a finger for its pinch only (touch-action: pinch-zoom). The preview (still) moves nothing itself, so a finger
    scrolls the page over it, and two fingers still zoom it."""
    root = Path(__file__).resolve().parents[1] / "frontend" / "src"
    css = (root / "editor.css").read_text(encoding="utf-8")
    flow = (root / "canvas" / "FlowView.vue").read_text(encoding="utf-8")
    assert "'flow-still': still" in flow
    still = css.index(".flow-still, .flow-still * { touch-action: pan-x pan-y pinch-zoom !important; }")
    assert still > css.index(".flow-fingers, .flow-fingers * {")  # later: it wins over the fingers' rule
