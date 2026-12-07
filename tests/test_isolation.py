# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests are isolated from the developer's environment: no FLOWYARD_* variable from the shell
reaches them, HOME is a temporary folder, and a run that creates ~/.flowyard for real fails."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REAL_HOME

pytestmark = pytest.mark.guard

LEAKING_TEST = """\
from conftest import REAL_HOME


def test_writes_to_the_real_home():
    (REAL_HOME / ".flowyard").mkdir()
"""

HARMLESS_TEST = """\
def test_touches_nothing():
    pass
"""


def test_no_flowyard_variable_leaks_into_tests():
    leaked = [k for k in os.environ if k.startswith("FLOWYARD_") and not k.startswith("FLOWYARD_TEST_")]
    assert leaked == []


def test_home_is_a_temporary_folder():
    assert Path.home() != REAL_HOME


def _run_inner_suite(tmp_path, test_source: str, *, flowyard_exists: bool) -> subprocess.CompletedProcess:
    """Run a one-test suite with this conftest in a subprocess whose "real" home is a temporary folder."""
    suite, home = tmp_path / "suite", tmp_path / "home"
    suite.mkdir()
    home.mkdir()
    if flowyard_exists:
        (home / ".flowyard").mkdir()
    shutil.copy(Path(__file__).with_name("conftest.py"), suite / "conftest.py")
    (suite / "test_inner.py").write_text(test_source, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp", str(tmp_path / "inner-tmp"),
         str(suite)],
        cwd=suite, env={**os.environ, "HOME": str(home)}, capture_output=True, text=True, timeout=120)


def test_a_run_that_creates_the_real_flowyard_folder_fails(tmp_path):
    result = _run_inner_suite(tmp_path, LEAKING_TEST, flowyard_exists=False)
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    assert any(line.startswith("a test created ~/.flowyard") for line in result.stdout.splitlines()), result.stdout


def test_an_existing_flowyard_folder_does_not_fail_the_run(tmp_path):
    result = _run_inner_suite(tmp_path, HARMLESS_TEST, flowyard_exists=True)
    assert result.returncode == pytest.ExitCode.OK, result.stdout + result.stderr
