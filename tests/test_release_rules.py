# SPDX-License-Identifier: AGPL-3.0-or-later
"""Releases as the owner's Jellyscope cuts them (the owner, 5. 12. 2026): the public branch moves at a release
only, a release is the annotated tag X.Y.Z (no "v"; an older "vX.Y.Z" is read too), its notes are the CHANGELOG's
section. So an update installs the tag of the release the page showed (the audit of 5. 12., operations I2): never
the tip of the branch, never a tag that is not on the branch, nothing when no newer release is known."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from flowyard import __version__, instance_settings, update_steps, updates
from flowyard.models import AuditEvent
from tests.test_updates import _git, db, olivia, pip, publish, repo  # noqa: F401 - fixtures

ROOT = Path(__file__).resolve().parents[1]


def release(seed, version, *, name=None, **files):
    """A commit on the server's main with the annotated tag of a release; its commit."""
    commit = publish(seed, tag=None, **(files or {"app.py": f"VERSION = '{version}'\n"}))
    tag = name or version
    _git("tag", "-a", tag, "-m", f"{version} – a release of the test", cwd=seed)
    _git("push", "origin", tag, cwd=seed)
    return commit


def shown(db, version):  # noqa: F811
    instance_settings.set(db, updates.LATEST_KEY, version)


def test_the_update_installs_the_release_shown_not_the_tip_of_the_branch(db, settings, olivia, repo, pip):  # noqa: F811
    here, seed = repo
    released = release(seed, "9.1.0")
    tip = publish(seed, tag=None, **{"app.py": "VERSION = 'not released yet'\n"})
    shown(db, "9.1.0")
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert result.ok, result.message
    assert _git("rev-parse", "HEAD", cwd=here) == released != tip
    details = db.query(AuditEvent).filter_by(action="update.installed").one().details
    assert details["to"] == released and details["version"] == "9.1.0"


def test_an_older_tag_with_v_is_read_too(db, settings, olivia, repo, pip):  # noqa: F811
    here, seed = repo
    released = release(seed, "9.2.0", name="v9.2.0")
    shown(db, "9.2.0")
    assert updates.update(db, settings, actor=olivia, ip=None, root=here).ok
    assert _git("rev-parse", "HEAD", cwd=here) == released


def test_a_release_without_its_tag_on_the_branch_changes_nothing(db, settings, olivia, repo, pip):  # noqa: F811
    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    publish(seed, tag=None, **{"app.py": "VERSION = 2\n"})  # the branch moved, no tag
    shown(db, "9.3.0")
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert (result.ok, result.message, result.values) == (False, updates.NO_RELEASE_TAG, {"version": "9.3.0"})
    assert _git("rev-parse", "HEAD", cwd=here) == before
    # a tag of that name beside the branch (a commit the branch never had) is not the release either
    _git("checkout", "-q", "-b", "aside", cwd=seed)
    (seed / "app.py").write_text("VERSION = 'aside'\n")
    _git("commit", "-q", "-am", "aside", cwd=seed)
    _git("tag", "-a", "9.3.0", "-m", "9.3.0 – beside the branch", cwd=seed)
    _git("push", "origin", "9.3.0", cwd=seed)
    _git("checkout", "-q", "main", cwd=seed)
    assert updates.update(db, settings, actor=olivia, ip=None, root=here).message == updates.NO_RELEASE_TAG
    assert _git("rev-parse", "HEAD", cwd=here) == before


@pytest.mark.parametrize("known", [None, __version__, "0.0.1"])
def test_without_a_newer_release_nothing_is_installed(db, settings, olivia, repo, pip, known):  # noqa: F811
    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    release(seed, "9.4.0")
    if known is None:
        instance_settings.remove(db, updates.LATEST_KEY)
    else:
        shown(db, known)
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert (result.ok, result.message) == (False, updates.NOTHING_NEWER)
    assert _git("rev-parse", "HEAD", cwd=here) == before


@pytest.mark.parametrize("version", ["9.1.0 --upload-pack=x", "-9.1.0", "9.1.0\n", "../9.1.0", ""])
def test_a_version_that_is_no_tag_s_name_is_never_given_to_git(repo, version, monkeypatch):  # noqa: F811
    here, _seed = repo
    asked = []
    real = update_steps.git
    monkeypatch.setattr(update_steps, "git", lambda root, *args, **more: asked.append(args) or real(root, *args, **more))
    assert update_steps.fetch_release(here, version) is None and asked == []


def test_the_page_of_a_release_is_named_by_its_tag_without_v():
    page = updates._page_of("owner/flowyard", updates.Release("1.2.3", "", "", ""))
    assert page == "https://github.com/owner/flowyard/releases/tag/1.2.3"


def test_the_rules_of_a_release_are_written_where_they_are_looked_for():
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "## Releases" in contributing
    for said in ("git tag -a", "`flowyard/__init__.py`", "CHANGELOG.md", "### ✨ Features", "### 🐛 Fixes",
                 "**Full Changelog**"):
        assert said in contributing, said
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## Unreleased$", changelog, re.MULTILINE)
