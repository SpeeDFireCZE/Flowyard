# SPDX-License-Identifier: AGPL-3.0-or-later
"""The suite's own setup (the owner, 7. 12.): the files run on PostgreSQL too are files the suite has, and
./run_tests.sh runs only them there unless --full."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import DATABASE_MODULES

pytestmark = pytest.mark.guard
ROOT = Path(__file__).resolve().parents[1]


def test_every_database_module_is_a_file_of_the_suite():
    assert {module for module in DATABASE_MODULES if not (ROOT / "tests" / f"{module}.py").exists()} == set()


def test_the_walk_through_never_takes_the_shell_s_own_instance():
    """FLOWYARD_DATABASE_URL of the shell led its server to somebody's own database: migrated, its runs taken."""
    script = (ROOT / "tests" / "browser" / "run_live.sh").read_text(encoding="utf-8")
    taken_away = script.index("compgen -v FLOWYARD_")
    assert taken_away < script.index("export FLOWYARD_DATA_DIR") < script.index("run.py >")


def test_run_tests_runs_the_database_tests_on_postgresql_and_all_with_full():
    script = (ROOT / "run_tests.sh").read_text(encoding="utf-8")
    assert "only=(-m database)" in script and '"--full"' in script
