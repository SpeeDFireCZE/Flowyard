# SPDX-License-Identifier: AGPL-3.0-or-later
"""Updates (design of the log and updates, A1, A4, A5, A7): the check of GitHub's releases, what
the pages read from it without the network, why an update cannot run here, and the update itself
against a git repository of the test's own (a bare "server" and a clone that follows its branch).
pip never runs for real: the steps' pip is replaced, everything else (git) is real."""
from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from flowyard import instance_settings, update_steps, updates
from flowyard.models import AuditEvent
from tests._speed import slower

GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "init.defaultBranch=main"]


def release(version, *, body="Notes", draft=False, prerelease=False, url=None, published="2026-11-20T10:00:00Z"):
    return {"tag_name": f"v{version}", "draft": draft, "prerelease": prerelease, "body": body,
            "html_url": url or f"https://github.com/SpeeDFireCZE/flowyard/releases/tag/v{version}",
            "published_at": published}


def github(answer, status=200):
    seen = []

    def handler(request):
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(status, json=answer)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen



@pytest.fixture(autouse=True)
def _running_an_early_version(monkeypatch):
    """The fake releases of these tests (0.2.0, 0.3.0…) are newer than the version running here: 0.1.0, whatever
    Flowyard's own version is (1.0.0 and later)."""
    monkeypatch.setattr(updates, "__version__", "0.1.0")

@pytest.fixture
def db(client):
    with client.app.state.database.session() as session:
        yield session


@pytest.fixture
def olivia(db, owner):
    return db.merge(owner[0])


# --- versions ------------------------------------------------------------------------------------

@pytest.mark.parametrize(("found", "running", "newer"), [
    ("0.1.0", "0.1.0.dev0", True), ("0.1.0", "0.1.0", False), ("0.1.10", "0.1.9", True),
    ("v1.0.0", "0.9.9", True), ("0.1.0rc1", "0.1.0", False), ("1.0.0", "1.0.0.1", False), ("latest", "0.1.0", False),
])
def test_versions_compare_as_numbers(found, running, newer):
    assert updates.is_newer(found, running) is newer


# --- the check -----------------------------------------------------------------------------------

def test_a_repository_that_does_not_exist_yet_means_no_release(db, olivia):
    http, seen = github({"message": "Not Found"}, status=404)
    result = updates.check(db, actor=olivia, client=http)
    assert (result.status, result.message) == ("none", "No release yet.")
    assert str(seen[0].url) == "https://api.github.com/repos/SpeeDFireCZE/flowyard/releases?per_page=30"
    state = updates.state(db)
    assert state.latest is None and state.last_check is not None and not state.is_newer


def test_a_new_release_is_stored_with_the_notes_of_every_skipped_one(db, olivia):
    http, _seen = github([release("0.2.0", body="## Two"), release("0.1.1", body="One"),
                          release("0.3.0", draft=True), release("0.2.5", prerelease=True), release("0.0.9")])
    result = updates.check(db, actor=olivia, client=http)
    assert (result.status, result.version) == ("new", "0.2.0")
    state = updates.state(db)
    assert state.latest == "0.2.0" and state.is_newer
    assert [r.version for r in state.releases] == ["0.2.0", "0.1.1"]
    assert db.query(AuditEvent).filter_by(action="update.checked").count() == 1


def test_the_newest_is_found_by_number_not_by_order(db, olivia):
    http, _seen = github([release("0.1.9"), release("0.1.10"), release("0.1.2")])
    assert updates.check(db, actor=olivia, client=http).version == "0.1.10"


def test_a_failed_check_keeps_what_was_known(db, olivia):
    updates.check(db, actor=olivia, client=github([release("0.2.0")])[0])
    result = updates.check(db, actor=olivia, client=github(httpx.ConnectTimeout("too slow"))[0])
    assert result.status == "error"
    state = updates.state(db)
    assert state.latest == "0.2.0" and state.last_error


def test_the_notes_are_limited(db, olivia):
    many = [release(f"0.{n}.0", body="x" * 3000) for n in range(1, 30)]
    updates.check(db, actor=olivia, client=github(many)[0])
    state = updates.state(db)
    assert len(state.releases) <= updates.MAX_RELEASES
    assert sum(len(r.body) for r in state.releases) <= updates.MAX_NOTES
    assert state.releases[0].version == "0.29.0" and state.more_version


def test_a_link_outside_github_is_not_followed(db, olivia):
    updates.check(db, actor=olivia, client=github([release("0.2.0", url="https://evil.example/x")])[0])
    assert updates.state(db).releases[0].url.startswith("https://github.com/SpeeDFireCZE/flowyard/")


def test_a_broken_stored_list_is_no_error(db):
    instance_settings.set(db, updates.RELEASES_KEY, "{not json")
    instance_settings.set(db, updates.LATEST_KEY, "9.9.9")
    assert updates.state(db).releases == []


def test_the_repository_can_be_changed_and_is_checked(db, olivia):
    updates.check(db, actor=olivia, client=github([release("0.2.0")])[0])
    assert updates.set_repository(db, olivia, "someone/flowyard-fork", ip=None) is True
    assert updates.state(db).latest is None  # what the old repository said is gone
    http, seen = github([])
    assert updates.check(db, actor=olivia, client=http).status == "none"
    assert "/repos/someone/flowyard-fork/releases" in str(seen[0].url)
    for bad in ("", "no-slash", "a/b/c", "a b/c", "../etc", "x/" + "y" * 200):
        with pytest.raises(updates.Invalid):
            updates.set_repository(db, olivia, bad, ip=None)


def test_the_daily_check_is_off_until_switched_on(db, olivia):
    """When it runs is Settings → Tasks' (plan 43, tests/test_update_task.py)."""
    assert updates.state(db).check_daily is False
    assert updates.set_daily(db, olivia, True, ip=None) is True
    assert updates.state(db).check_daily is True


# --- why an update cannot run here ---------------------------------------------------------------

def _git(*args, cwd):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A bare "server" and a clone following its main branch, with the files an update reads."""
    server, here = tmp_path / "server.git", tmp_path / "flowyard"
    _git("init", "--bare", str(server), cwd=tmp_path)
    seed = tmp_path / "seed"
    _git("init", str(seed), cwd=tmp_path)
    (seed / "requirements.txt").write_text("-c constraints.txt\nfastapi==1.0\n")
    (seed / "constraints.txt").write_text("starlette==1.0\n")
    (seed / "python-minimum").write_text("3.12\n")
    (seed / "app.py").write_text("VERSION = 1\n")
    _git("add", ".", cwd=seed)
    _git("commit", "-m", "one", cwd=seed)
    _git("remote", "add", "origin", str(server), cwd=seed)
    _git("push", "origin", "main", cwd=seed)
    _git("clone", str(server), str(here), cwd=tmp_path)
    return here, seed


RELEASED = "9.9.9"  # the release the tests' page shows (the pip fixture stores it as the newest one)


def publish(seed, tag=RELEASED, **files):
    """A new commit on the server's main, and (unless tag is None) the release's annotated tag moved to it: an
    update installs the tag of the release shown (tests/test_release_rules.py)."""
    for name, content in files.items():
        (seed / name).parent.mkdir(exist_ok=True)
        (seed / name).write_text(content)
    _git("add", ".", cwd=seed)
    _git("commit", "-m", "next", cwd=seed)
    _git("push", "origin", "main", cwd=seed)
    if tag is not None:
        _git("tag", "-f", "-a", tag, "-m", f"{tag} – a release of the tests", cwd=seed)
        _git("push", "-f", "origin", tag, cwd=seed)
    return _git("rev-parse", "HEAD", cwd=seed)


def test_no_update_in_our_docker_image(settings, repo):
    here, _seed = repo
    reason = updates.why_no_update(dataclasses.replace(settings, in_docker=True), root=here)
    assert reason == ("In a container the update is a new image: docker compose pull && docker compose up -d (the image "
                      "from Docker Hub), or git pull && docker compose up -d --build (built from the source).")  # as Jellyscope


def test_no_update_without_git(settings, tmp_path):
    assert updates.why_no_update(settings, root=tmp_path) == \
        "Updating from the browser works only where Flowyard came from git."


def test_no_update_for_a_copy_that_follows_no_branch(settings, repo):
    here, _seed = repo
    _git("checkout", "--detach", cwd=here)
    assert updates.why_no_update(settings, root=here) == "This copy does not follow a branch, so it cannot update itself."


def test_no_update_where_the_folder_is_not_writable(settings, repo, monkeypatch):
    here, _seed = repo
    real = update_steps.os.access
    monkeypatch.setattr(update_steps.os, "access", lambda path, mode: mode != update_steps.os.W_OK and real(path, mode))
    assert updates.why_no_update(settings, root=here).startswith("Flowyard may not write into its own folder")


def test_an_ordinary_clone_may_update(settings, repo):
    here, _seed = repo
    assert updates.why_no_update(settings, root=here) is None


# --- the update ----------------------------------------------------------------------------------

@pytest.fixture
def pip(monkeypatch, db):
    """pip, replaced: records its arguments and answers as `answer` says (a list, first first). And the release
    publish() tags is the newest one the page knows."""
    instance_settings.set(db, updates.LATEST_KEY, RELEASED)
    calls, answers = [], []

    def fake(*args):
        calls.append(args)
        return answers.pop(0) if answers else update_steps.Outcome(0, "")

    monkeypatch.setattr(update_steps, "pip", fake)
    return calls, answers


def test_the_update_moves_to_the_verified_commit(db, settings, olivia, repo, pip):
    here, seed = repo
    new = publish(seed, **{"app.py": "VERSION = 2\n"})
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert result.ok, result.message
    assert _git("rev-parse", "HEAD", cwd=here) == new
    calls, _answers = pip
    assert calls == [("-r", str(here / "requirements.txt"))]  # no trial: the packages did not change
    assert db.query(AuditEvent).filter_by(action="update.installed").one().details["to"] == new


def test_changed_packages_are_tried_first(db, settings, olivia, repo, pip):
    here, seed = repo
    publish(seed, **{"constraints.txt": "starlette==1.1\n"})
    assert updates.update(db, settings, actor=olivia, ip=None, root=here).ok
    calls, _answers = pip
    assert calls[0][0] == "--dry-run" and calls[1][0] == "-r"


def test_packages_that_cannot_be_installed_stop_it_before_the_download(db, settings, olivia, repo, pip):
    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    publish(seed, **{"requirements.txt": "-c constraints.txt\nfastapi==99\n"})
    _calls, answers = pip
    answers.append(update_steps.Outcome(1, "ERROR: No matching distribution found for fastapi==99"))
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert not result.ok and "cannot be installed" in result.message
    assert _git("rev-parse", "HEAD", cwd=here) == before


def test_a_failed_install_puts_the_previous_version_back(db, settings, olivia, repo, pip):
    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    publish(seed, **{"app.py": "VERSION = 2\n"})
    _calls, answers = pip
    answers.append(update_steps.Outcome(1, "ERROR: the disk is full"))
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert not result.ok
    assert "previous version was put back" in result.message and "the disk is full" in result.values["output"]
    assert _git("rev-parse", "HEAD", cwd=here) == before
    assert (here / "app.py").read_text() == "VERSION = 1\n"
    assert db.query(AuditEvent).filter_by(action="update.failed").count() == 1


@pytest.fixture
def editor(monkeypatch):
    """The building of the editor, replaced: its folders, and the answers it gives (a list, first first)."""
    built, answers = [], []

    def fake(root):
        built.append(root)
        return answers.pop(0) if answers else update_steps.Outcome(0, "")

    monkeypatch.setattr(update_steps, "build_editor", fake)
    monkeypatch.setattr(update_steps, "npm_installed", lambda: True)
    return built, answers


def test_a_changed_editor_is_built_with_the_new_version(db, settings, olivia, repo, pip, editor):
    """static/editor/ is built, not in git: an update left the old editor to talk to the new server."""
    here, seed = repo
    built, _answers = editor
    publish(seed, **{"frontend/main.js": "// new\n"})
    assert updates.update(db, settings, actor=olivia, ip=None, root=here).ok and built == [here]


def test_an_editor_that_stays_the_same_is_not_built(db, settings, olivia, repo, pip, editor):
    here, seed = repo
    publish(seed, **{"app.py": "VERSION = 2\n"})
    assert updates.update(db, settings, actor=olivia, ip=None, root=here).ok and editor[0] == []


def test_without_node_a_changed_editor_stops_it_before_the_download(db, settings, olivia, repo, pip, editor, monkeypatch):
    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    monkeypatch.setattr(update_steps, "npm_installed", lambda: False)
    publish(seed, **{"frontend/main.js": "// new\n"})
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert not result.ok and "Node.js" in result.message and _git("rev-parse", "HEAD", cwd=here) == before


def test_an_editor_that_cannot_be_built_puts_the_previous_version_back(db, settings, olivia, repo, pip, editor):
    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    _built, answers = editor
    answers.append(update_steps.Outcome(1, "vite: out of memory"))
    publish(seed, **{"frontend/main.js": "// new\n"})
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert not result.ok and "editor" in result.message and "out of memory" in result.values["output"]
    assert _git("rev-parse", "HEAD", cwd=here) == before


@pytest.mark.parametrize(("machine", "libc", "vendored"), [("x86_64", "glibc", True), ("x86_64", "", False), ("aarch64", "glibc", False)])
def test_the_editor_is_built_as_the_readme_says(tmp_path, monkeypatch, machine, libc, vendored):
    """The parts kept beside the code (frontend/vendor) are for Linux x64 with glibc alone: on an Intel Mac or on Alpine no
    update went through."""
    commands, folder = [], str(tmp_path / "frontend")
    monkeypatch.setattr(update_steps, "run", lambda command, **_named: commands.append(command) or update_steps.Outcome(0, ""))
    monkeypatch.setattr(update_steps.platform, "machine", lambda: machine)
    monkeypatch.setattr(update_steps.platform, "libc_ver", lambda: (libc, "2.41" if libc else ""))
    assert update_steps.build_editor(tmp_path).code == 0
    packages = ["bash", f"{folder}/install.sh"] if vendored else [
        "npm", "--prefix", folder, "ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    assert commands == [packages, ["npm", "--prefix", folder, "run", "build"]]


@pytest.mark.parametrize(("output", "shown"), [
    ("npm warn x\n" * 50 + "error during build:\nBuild failed with 1 error:\n[PARSE_ERROR] Expected `,` src/main.js:31:18\n"
     + "    at async CAC.<anonymous> (file:///cli.js:1032:3)\n" * 40, "error during build:\nBuild failed"),
    ("x\n" * 900 + "ERROR: No matching distribution found for fastapi==99", "fastapi==99"),
    ("Error: Cannot find native binding\n" + "    at x\n" * 200, "Error: Cannot find native binding")])
def test_why_an_update_failed_is_shown_not_a_trace(output, shown):
    assert shown in update_steps._why(output) and len(update_steps._why(output)) <= 400


def test_nothing_of_the_database_is_held_while_an_update_works(db, settings, olivia, repo, pip, monkeypatch):
    """For minutes: a PostgreSQL that ends quiet transactions ended it, and the new code stayed under the old server."""
    here, seed = repo
    publish(seed, **{"app.py": "VERSION = 2\n"})
    held, fetch = [], update_steps.fetch_release
    monkeypatch.setattr(update_steps, "fetch_release", lambda *given: held.append(db.in_transaction()) or fetch(*given))
    assert updates.update(db, settings, actor=olivia, ip=None, root=here).ok and held == [False]


def test_local_changes_stop_it(db, settings, olivia, repo, pip):
    here, seed = repo
    publish(seed, **{"app.py": "VERSION = 2\n"})
    (here / "app.py").write_text("VERSION = 'mine'\n")
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert not result.ok and "local changes" in result.message
    _git("add", "app.py", cwd=here)  # staged counts too
    assert "local changes" in updates.update(db, settings, actor=olivia, ip=None, root=here).message


def test_a_newer_python_minimum_stops_it(db, settings, olivia, repo, pip):
    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    publish(seed, **{"python-minimum": f"3.{sys.version_info[1] + 1}\n"})
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert not result.ok and "needs Python" in result.message
    assert _git("rev-parse", "HEAD", cwd=here) == before


def test_two_updates_never_run_at_once(db, settings, olivia, repo, pip):
    here, _seed = repo
    assert updates.UPDATE_LOCK.acquire(blocking=False)
    try:
        result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    finally:
        updates.UPDATE_LOCK.release()
    assert (result.ok, result.message) == (False, "An update is already running.")


def test_only_fixed_commands_run(db, settings, olivia, repo, pip, monkeypatch):
    here, seed = repo
    publish(seed, **{"app.py": "VERSION = 2\n"})
    commands = []
    real = update_steps.run

    def watch(command, **kwargs):
        commands.append(command)
        return real(command, **kwargs)

    monkeypatch.setattr(update_steps, "run", watch)
    updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert commands and all(command[:3] == ["git", "-C", str(here)] for command in commands)


def test_a_command_that_hangs_is_stopped(tmp_path):
    started = time.monotonic()
    outcome = update_steps.run([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, limit=1)
    assert outcome.code != 0 and "did not finish" in outcome.output
    assert time.monotonic() - started < 10 * slower()


def test_the_commands_know_none_of_flowyards_own_settings(tmp_path, monkeypatch):
    """git, pip and npm run what others wrote (a package's build): not beside the encryption key and the database's
    password."""
    monkeypatch.setenv("FLOWYARD_ENCRYPTION_KEY", "k3y")
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", "postgresql+psycopg://f:pa55@db/flowyard")
    monkeypatch.setenv("PGPASSWORD", "pa55")
    monkeypatch.setenv("PIP_INDEX_URL", "https://pypi.example.com/simple")  # the admin's own, for these commands
    said = update_steps.run([sys.executable, "-c", "import os; print(dict(os.environ))"], cwd=tmp_path)
    assert said.code == 0 and "k3y" not in said.output and "pa55" not in said.output and "pypi.example.com" in said.output


def test_git_never_asks_for_a_password():
    assert update_steps.environment()["GIT_TERMINAL_PROMPT"] == "0"


def test_a_stored_list_from_the_check_reads_back(db, olivia):
    updates.check(db, actor=olivia, client=github([release("0.2.0", body="**bold**")])[0])
    stored = json.loads(instance_settings.get(db, updates.RELEASES_KEY))
    assert stored["releases"][0]["version"] == "0.2.0"
    assert updates.state(db).running == updates.__version__


# --- after the final review ----------------------------------------------------------------------

@pytest.mark.parametrize(("found", "running", "newer"), [
    ("0.1.0.post1", "0.1.0", True), ("0.1.0rc2", "0.1.0rc1", True), ("0.1.0a1", "0.1.0.dev0", True),
    ("0.1.0", "0.1.0rc2", True), ("0.1.0b1", "0.1.0a3", True),
])
def test_more_version_forms(found, running, newer):
    assert updates.is_newer(found, running) is newer


def test_without_git_installed_it_says_so(settings, repo, monkeypatch):
    here, _seed = repo
    monkeypatch.setattr(update_steps.shutil, "which", lambda name: None)
    assert updates.why_no_update(settings, root=here) == "Updating from the browser needs git, which is not installed here."


def test_a_command_that_cannot_start_is_a_failure(tmp_path):
    outcome = update_steps.run(["/no/such/program"], cwd=tmp_path)
    assert outcome.code != 0 and "could not be started" in outcome.output


def test_the_check_from_a_button_records_where_from(db, olivia):
    updates.check(db, actor=olivia, client=github([])[0], ip="198.51.100.7")
    assert db.query(AuditEvent).filter_by(action="update.checked").one().ip == "198.51.100.7"


def test_after_a_put_back_the_old_packages_are_installed_again(db, settings, olivia, repo, pip):
    here, seed = repo
    publish(seed, **{"app.py": "VERSION = 2\n"})
    calls, answers = pip
    answers.extend([update_steps.Outcome(1, "ERROR: the disk is full"), update_steps.Outcome(0, "")])
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert "previous version was put back" in result.message
    assert calls == [("-r", str(here / "requirements.txt")), ("-r", str(here / "requirements.txt"))]


def test_old_packages_that_cannot_come_back_are_said(db, settings, olivia, repo, pip):
    here, seed = repo
    publish(seed, **{"app.py": "VERSION = 2\n"})
    _calls, answers = pip
    answers.extend([update_steps.Outcome(1, "ERROR: the disk is full"), update_steps.Outcome(1, "still full")])
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert "pip install -r requirements.txt" in result.message


def test_a_worktree_needs_its_common_git_folder_writable(settings, repo, tmp_path, monkeypatch):
    here, _seed = repo
    tree = tmp_path / "tree"
    _git("worktree", "add", "-b", "deploy", str(tree), cwd=here)
    _git("branch", "--set-upstream-to=origin/main", "deploy", cwd=here)
    common = (here / ".git").resolve()
    real = update_steps.os.access
    monkeypatch.setattr(update_steps.os, "access", lambda path, mode: Path(path).resolve() != common and real(path, mode))
    assert updates.why_no_update(settings, root=tree) == updates.NOT_WRITABLE


def test_an_update_backs_up_first(db, settings, olivia, repo, pip):
    """Plan 31, Task 2."""
    from flowyard import backups

    here, seed = repo
    publish(seed, **{"app.py": "VERSION = 2\n"})
    assert updates.update(db, settings, actor=olivia, ip=None, root=here).ok
    assert [one.meta["kind"] for one in backups.listing(settings.data_dir / "backups")] == ["before-update"]


def test_an_update_whose_backup_fails_is_refused(db, settings, olivia, repo, pip, monkeypatch):
    from flowyard import backups

    here, seed = repo
    before = _git("rev-parse", "HEAD", cwd=here)
    publish(seed, **{"app.py": "VERSION = 2\n"})

    def broken(*_args, **_kwargs):
        raise backups.BackupFailed(backups.UNREADABLE, {"output": "disk full"})

    monkeypatch.setattr(backups, "make", broken)
    result = updates.update(db, settings, actor=olivia, ip=None, root=here)
    assert not result.ok and "backup" in result.message.lower() and "disk full" in str(result.values)
    assert _git("rev-parse", "HEAD", cwd=here) == before
