# SPDX-License-Identifier: AGPL-3.0-or-later
"""The editor installs and builds from frontend/vendor/ alone (design 0.1, U6; review of plan 09,
I6): a copy of frontend/ without node_modules, an npm registry that does not answer, install.sh,
then the build. Needs Node.js; runs once, with the SQLite pass of the suite."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


@pytest.mark.skipif(shutil.which("npm") is None, reason="Node.js is not installed")
def test_the_editor_builds_without_the_registry(tmp_path, request):
    if request.config.getoption("--db") != "sqlite":
        pytest.skip("once per suite: the SQLite pass")
    copy = tmp_path / "frontend"
    shutil.copytree(FRONTEND, copy, ignore=shutil.ignore_patterns("node_modules"))
    (copy / "vite.config.js").write_text((copy / "vite.config.js").read_text(encoding="utf-8")
                                         .replace("../flowyard/static/editor", str(tmp_path / "built")), encoding="utf-8")
    env = {**os.environ, "npm_config_registry": "http://127.0.0.1:9/", "npm_config_cache": str(tmp_path / "unused")}
    installed = subprocess.run(["bash", str(copy / "install.sh")], env=env, capture_output=True, text=True, timeout=300)
    assert installed.returncode == 0, installed.stderr[-2000:]
    built = subprocess.run(["npm", "run", "build", "--prefix", str(copy)], env=env, capture_output=True, text=True,
                           timeout=300)
    assert built.returncode == 0, built.stderr[-2000:]
    assert (tmp_path / "built" / ".vite" / "manifest.json").is_file()
    notices = (tmp_path / "built" / ".vite" / "license.md").read_text(encoding="utf-8")  # NOTICE sends there
    assert all(one in notices for one in ("vue", "@vueuse/core", "d3-ease", "Copyright", "Robert Penner"))


@pytest.mark.parametrize(("version", "goes_on"), [
    ("v18.19.1", False), (None, False), ("v20.19.2", True), ("v24.1.0", True)], ids=["Ubuntu 24.04's own", "none", "Debian 13's", "24"])
def test_a_node_too_old_for_the_editor_is_said_first(tmp_path, version, goes_on):
    """Ubuntu 24.04's own Node.js is 18: pages of npm's warnings, and then a build that broke on a missing export."""
    copy, tools = tmp_path / "frontend", tmp_path / "bin"
    copy.mkdir()
    tools.mkdir()
    shutil.copy(FRONTEND / "install.sh", copy)
    for tool in ("bash", "env", "dirname", "mktemp", "rm"):
        (tools / tool).symlink_to(shutil.which(tool))
    for name, says in (("node", version), ("npm", "npm was asked")):
        if says:
            (tools / name).write_text(f"#!{tools}/bash\necho {says}\n", encoding="utf-8")
            (tools / name).chmod(0o755)
    asked = subprocess.run(["bash", str(copy / "install.sh")], env={"PATH": str(tools)}, capture_output=True, text=True, timeout=60)
    assert (asked.returncode == 0, "npm was asked" in asked.stdout) == (goes_on, goes_on), asked.stderr
    assert goes_on or ("Node.js 24" in asked.stderr and (version or "none") in asked.stderr and "README" in asked.stderr)
