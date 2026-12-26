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
