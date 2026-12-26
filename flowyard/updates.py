# SPDX-License-Identifier: AGPL-3.0-or-later
"""New releases and updating Flowyard in place (design of the log and updates, A1-A5, A7).

Adapted from the owner's Jellyscope (jellyscope/updates.py, same author).

- check() asks GitHub for the releases of the repository in the settings (update.repository,
  SpeeDFireCZE/flowyard by default) and stores what it found: the newest version and the notes of
  every release newer than the one running. A repository that does not exist yet (404) or lists
  none is "No release yet.", not an error. The pages read state(), which never touches the network.
  The owner checks by a button; a daily check in the process is off until switched on.
- why_no_update() says why an update cannot run here: our Docker image (a new image is the
  update), a folder that did not come from git, a copy that follows no branch, a folder Flowyard
  may not write. None: it can.
- update() downloads exactly the commit it verified, after checking that it will run here, then
  installs its packages; when they fail it puts the code back. One at a time (UPDATE_LOCK). It
  does not restart: the route asks for that (flowyard.restart). The database is migrated by the new
  version when it starts (FLOWYARD_AUTO_MIGRATE).
"""
from __future__ import annotations

import dataclasses
import json
import logging
import re
import threading
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session

from . import __version__, audit, backups, instance_settings, update_steps
from .config import Settings
from .db import Database
from .i18n import translate_with
from .i18n_keys import N_
from .models import User, utcnow
from .projects import FieldProblem, Invalid

log = logging.getLogger("flowyard.updates")

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY_KEY = "update.repository"
DAILY_KEY = "update.check_daily"
LAST_CHECK_KEY = "update.last_check"
LATEST_KEY = "update.latest_version"
LATEST_URL_KEY = "update.latest_url"
RELEASES_KEY = "update.releases"
LAST_ERROR_KEY = "update.last_error"
DEFAULT_REPOSITORY = "SpeeDFireCZE/flowyard"
RELEASES_API = "https://api.github.com/repos/{repository}/releases?per_page=30"
CHECK_TIMEOUT_SECONDS = 20
MAX_RELEASES = 20
MAX_NOTES = 20_000
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_VERSION = re.compile(r"^v?(\d+(?:\.\d+){0,3})(?:[.-]?(dev|alpha|a|beta|b|rc|c|post)[.-]?(\d*))?(.*)$", re.I)
# A development or pre-release one comes before its release, a post-release after it.
_STAGES = {"dev": 0, "alpha": 1, "a": 1, "beta": 2, "b": 2, "rc": 3, "c": 3, "": 4, "post": 5}

NO_RELEASE = N_("No release yet.")
CURRENT = N_("You have the latest version.")
NEW_VERSION = N_("Version {version} is available.")
CHECK_FAILED = N_("The check failed: {error}")
REPOSITORY_FORMAT = N_("Enter the repository as owner/name, e.g. SpeeDFireCZE/flowyard.")
# The image from Docker Hub (1.0.0) has no git: there the update is a pull. Flowyard cannot tell which of the two it
# runs in, so it names both (as Jellyscope).
IN_DOCKER = N_("In a container the update is a new image: docker compose pull && docker compose up -d (the image from "
               "Docker Hub), or git pull && docker compose up -d --build (built from the source).")
NO_GIT = N_("Updating from the browser works only where Flowyard came from git.")
NO_GIT_COMMAND = N_("Updating from the browser needs git, which is not installed here.")
NO_BRANCH = N_("This copy does not follow a branch, so it cannot update itself.")
UNSAFE_REMOTE = N_("This copy gets its code over http or git://, which anybody on the way can change, so it does not "
                   "update itself. Point its git remote at an https or ssh address.")
NOT_WRITABLE = N_("Flowyard may not write into its own folder or its packages here, so it cannot update itself.")
RUNNING = N_("An update is already running.")
LOCAL_CHANGES = N_("There are local changes in the Flowyard folder. The update would lose them, so it did not run.")
UNKNOWN_TARGET = N_("Could not find out what the update would download. Try again in a moment.")
NOTHING_NEWER = N_("No newer release is known. Check for updates first.")
NO_RELEASE_TAG = N_("The release {version} could not be downloaded: its tag is not on the branch this copy follows, "
                    "or the repository did not answer. Nothing was changed.")
MERGE_FAILED = N_("The new version could not be downloaded: {output}")
BACKUP_FAILED = N_("The backup before the update failed, so the update did not run: {error}")
UPDATED = N_("Downloaded. Flowyard restarts now.")

UPDATE_LOCK = threading.Lock()


@dataclasses.dataclass(frozen=True)
class Release:
    version: str
    url: str
    published_at: str
    body: str


@dataclasses.dataclass(frozen=True)
class CheckResult:
    status: str  # "new", "current", "none" or "error"
    message: str
    values: dict[str, str] = dataclasses.field(default_factory=dict)
    version: str | None = None


@dataclasses.dataclass(frozen=True)
class UpdateState:
    running: str
    repository: str
    check_daily: bool
    latest: str | None
    latest_url: str | None
    is_newer: bool
    releases: list[Release]
    more_version: str
    last_check: datetime | None
    last_error: str | None


@dataclasses.dataclass(frozen=True)
class UpdateResult:
    ok: bool
    message: str
    values: dict[str, str] = dataclasses.field(default_factory=dict)


# --- versions ------------------------------------------------------------------------------------

def version_key(text: Any) -> tuple[int, ...] | None:
    """A version to compare: its numbers (four places), its stage (dev < a < b < rc < the release
    < post) and the stage's number: 0.1.0.dev0 < 0.1.0a1 < 0.1.0rc2 < 0.1.0 < 0.1.0.post1. Anything
    else after the numbers counts as before the release. None: no version."""
    match = _VERSION.match(str(text or "").strip())
    if not match:
        return None
    numbers = [int(part) for part in match[1].split(".")]
    stage = _STAGES[(match[2] or "").lower()] if not match[4] else 0
    return (*numbers, *[0] * (4 - len(numbers)), stage, int(match[3] or 0))


def is_newer(found: Any, running: Any) -> bool:
    found_key, running_key = version_key(found), version_key(running)
    return found_key is not None and running_key is not None and found_key > running_key


# --- the check -----------------------------------------------------------------------------------

def repository(db: Session) -> str:
    return instance_settings.get(db, REPOSITORY_KEY) or DEFAULT_REPOSITORY


def _releases_of(listed: Any, running: str) -> tuple[list[Release], str, Release | None]:
    """The releases newer than `running`, newest first by number (a fix of an older line may come
    later), at most MAX_RELEASES and MAX_NOTES characters of notes (the newest always, cut); the
    newest version left out ("" when none was); and the newest release of all."""
    found: dict[str, Release] = {}
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict) or item.get("draft") or item.get("prerelease"):
            continue
        version = str(item.get("tag_name") or "").lstrip("vV")
        if version_key(version) is None or version in found:
            continue
        url = str(item.get("html_url") or "")
        found[version] = Release(version, url if url.startswith("https://github.com/") else "",
                                 str(item.get("published_at") or ""), str(item.get("body") or ""))
    ordered = sorted(found.values(), key=lambda release: version_key(release.version) or (), reverse=True)
    newer = [release for release in ordered if is_newer(release.version, running)]
    kept: list[Release] = []
    total = 0
    for release in newer[:MAX_RELEASES]:
        if kept and total + len(release.body) > MAX_NOTES:
            break
        kept.append(release if kept else dataclasses.replace(release, body=release.body[:MAX_NOTES]))
        total += len(kept[-1].body)
    more = newer[len(kept)].version if len(kept) < len(newer) else ""
    return kept, more, ordered[0] if ordered else None


def _page_of(repository_name: str, release: Release) -> str:
    # a release is tagged X.Y.Z, without "v" (as the owner's Jellyscope; GitHub's own address comes first)
    return release.url or f"https://github.com/{repository_name}/releases/tag/{release.version}"


def _store(db: Session, newest: Release | None, kept: list[Release], more: str, repository_name: str) -> None:
    instance_settings.set(db, LAST_CHECK_KEY, utcnow().isoformat())
    instance_settings.remove(db, LAST_ERROR_KEY)
    if newest is None:
        for key in (LATEST_KEY, LATEST_URL_KEY, RELEASES_KEY):
            instance_settings.remove(db, key)
        return
    instance_settings.set(db, LATEST_KEY, newest.version)
    instance_settings.set(db, LATEST_URL_KEY, _page_of(repository_name, newest))
    releases = [{**dataclasses.asdict(release), "url": _page_of(repository_name, release)} for release in kept]
    instance_settings.set(db, RELEASES_KEY, json.dumps({"releases": releases, "more": more}, ensure_ascii=False))


def _fetch(repository_name: str, client: httpx.Client | None) -> Any:
    """The releases as GitHub lists them; none where there is no such repository."""
    with nullcontext(client) if client is not None else httpx.Client(timeout=CHECK_TIMEOUT_SECONDS,
                                                                     follow_redirects=False) as asking:
        response = asking.get(RELEASES_API.format(repository=repository_name),
                              headers={"Accept": "application/vnd.github+json", "User-Agent": "Flowyard"})
        if response.status_code == 404:
            return []
        response.raise_for_status()
        return response.json()


def check(db: Session, *, actor: User | None, client: httpx.Client | None = None, ip: str | None = None
          ) -> CheckResult:
    """Ask GitHub for the releases now and store what was found (A1); audit update.checked."""
    repository_name = repository(db)
    try:
        listed = _fetch(repository_name, client)
    except (httpx.HTTPError, ValueError) as error:
        log.warning("the check for a new version failed: %s", error)
        said = str(error)[:300] or type(error).__name__
        instance_settings.set(db, LAST_ERROR_KEY, said)
        result = CheckResult("error", CHECK_FAILED, {"error": said})
    else:
        kept, more, newest = _releases_of(listed, __version__)
        _store(db, newest, kept, more, repository_name)
        if newest is None:
            result = CheckResult("none", NO_RELEASE)
        elif is_newer(newest.version, __version__):
            log.info("a new version %s is available (running %s)", newest.version, __version__)
            result = CheckResult("new", NEW_VERSION, {"version": newest.version}, newest.version)
        else:
            result = CheckResult("current", CURRENT, version=newest.version)
    audit.record(db, "update.checked", actor=actor, target_type="instance", target_id="update",
                 details={"status": result.status, "version": result.version}, ip=ip)
    return result


def _stored_releases(db: Session) -> tuple[list[Release], str]:
    """What the last check stored; a broken text is no release, never an error (every page reads it)."""
    try:
        data = json.loads(instance_settings.get(db, RELEASES_KEY) or "{}")
    except (ValueError, RecursionError):
        return [], ""
    if not isinstance(data, dict) or not isinstance(data.get("releases"), list):
        return [], ""
    releases = [Release(**{field: str(item.get(field) or "") for field in ("version", "url", "published_at", "body")})
                for item in data["releases"] if isinstance(item, dict)]
    more = data.get("more")
    return [r for r in releases if is_newer(r.version, __version__)], more if isinstance(more, str) else ""


def _moment(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def state(db: Session) -> UpdateState:
    """What the pages show, from the settings only (no network)."""
    latest = instance_settings.get(db, LATEST_KEY)
    releases, more = _stored_releases(db)
    return UpdateState(running=__version__, repository=repository(db),
                       check_daily=instance_settings.get(db, DAILY_KEY) == "1", latest=latest,
                       latest_url=instance_settings.get(db, LATEST_URL_KEY), is_newer=is_newer(latest, __version__),
                       releases=releases, more_version=more,
                       last_check=_moment(instance_settings.get(db, LAST_CHECK_KEY)),
                       last_error=instance_settings.get(db, LAST_ERROR_KEY))


# --- the settings --------------------------------------------------------------------------------

def set_repository(db: Session, actor: User, value: str, *, ip: str | None) -> bool:
    """Check releases of `value` (owner/name) from now on; what the old one said is forgotten.
    Whether it changed; Invalid at the field "repository" for anything else than owner/name."""
    value = (value or "").strip()
    if not _REPOSITORY.fullmatch(value) or ".." in value:
        raise Invalid([FieldProblem("repository", REPOSITORY_FORMAT)])
    previous = repository(db)
    if value == previous:
        return False
    instance_settings.set(db, REPOSITORY_KEY, value)
    for key in (LATEST_KEY, LATEST_URL_KEY, RELEASES_KEY, LAST_CHECK_KEY, LAST_ERROR_KEY):
        instance_settings.remove(db, key)
    audit.record(db, "settings.changed", actor=actor, target_type="settings", target_id=REPOSITORY_KEY,
                 details={"changes": {REPOSITORY_KEY: {"from": previous, "to": value}}}, ip=ip)
    return True


def set_daily(db: Session, actor: User, enabled: bool, *, ip: str | None) -> bool:
    """Switch the daily check on or off; whether it changed."""
    previous = instance_settings.get(db, DAILY_KEY) == "1"
    if previous == enabled:
        return False
    instance_settings.set(db, DAILY_KEY, "1" if enabled else "0")
    audit.record(db, "settings.changed", actor=actor, target_type="settings", target_id=DAILY_KEY,
                 details={"changes": {DAILY_KEY: {"from": previous, "to": enabled}}}, ip=ip)
    return True


# --- the update ----------------------------------------------------------------------------------

def why_no_update(settings: Settings, *, root: Path = ROOT) -> str | None:
    """Why Flowyard cannot update itself here (a message key), or None."""
    if settings.in_docker:
        return IN_DOCKER
    if not (root / ".git").exists():
        return NO_GIT
    if not update_steps.git_installed():
        return NO_GIT_COMMAND
    if not update_steps.follows_a_branch(root):
        return NO_BRANCH
    if update_steps.unsafe_upstream(root):
        return UNSAFE_REMOTE  # audit of 5. 12., operations I2: the code and its packages would come unchecked
    if not update_steps.writable(root):
        return NOT_WRITABLE
    return None


def _failed(db: Session, actor: User, ip: str | None, message: str, values: dict[str, str] | None = None
            ) -> UpdateResult:
    audit.record(db, "update.failed", actor=actor, target_type="instance", target_id="update",
                 details={"reason": message, **(values or {})}, ip=ip)
    log.warning("the update did not run: %s %s", message, values or "")
    return UpdateResult(False, message, values or {})


def _update(db: Session, settings: Settings, actor: User, ip: str | None, root: Path) -> UpdateResult:
    reason = why_no_update(settings, root=root)
    if reason:
        return UpdateResult(False, reason)
    if update_steps.has_local_changes(root):
        return _failed(db, actor, ip, LOCAL_CHANGES)
    wanted = state(db)
    if not wanted.is_newer or wanted.latest is None:  # the page offers an update only of a newer release
        return _failed(db, actor, ip, NOTHING_NEWER)
    db.commit()  # what follows takes minutes: a connection left in a transaction meanwhile may be ended by the server
    running = update_steps.head(root)
    if running is None:
        return _failed(db, actor, ip, UNKNOWN_TARGET)
    verified = update_steps.fetch_release(root, wanted.latest)  # the tag of the release shown, not the branch's tip
    if verified is None:
        return _failed(db, actor, ip, NO_RELEASE_TAG, {"version": wanted.latest})
    refusal = update_steps.check_new_commit(root, verified)
    if refusal is not None:
        return _failed(db, actor, ip, refusal.message, dict(refusal.values))
    try:  # plan 31: the database kept as it is before anything changes; no backup, no update
        with Database(settings.database_url) as database:
            backups.make(settings, database, kind="before-update")
    except Exception as error:  # noqa: BLE001 - BackupFailed, or anything else: said, nothing changed
        said = translate_with(error.key, None, **error.values) if isinstance(error, backups.BackupFailed) else str(error)
        return _failed(db, actor, ip, BACKUP_FAILED, {"error": said[:400]})  # in the reader's language (review M14)
    merged = update_steps.git(root, "merge", "--ff-only", verified)
    if merged.code != 0:
        return _failed(db, actor, ip, MERGE_FAILED, {"output": merged.output.strip()[-400:]})
    refusal = update_steps.install(root, running)
    if refusal is not None:
        return _failed(db, actor, ip, refusal.message, dict(refusal.values))
    audit.record(db, "update.installed", actor=actor, target_type="instance", target_id="update",
                 details={"from_version": __version__, "version": wanted.latest, "from": running, "to": verified},
                 ip=ip)
    log.info("the update to %s is downloaded (from %s)", verified, running)
    return UpdateResult(True, UPDATED)


def update(db: Session, settings: Settings, *, actor: User, ip: str | None, root: Path = ROOT) -> UpdateResult:
    """Download the release the page showed (its tag) and install its packages (A5); one at a time. No restart."""
    if not UPDATE_LOCK.acquire(blocking=False):
        return UpdateResult(False, RUNNING)
    try:
        return _update(db, settings, actor, ip, root)
    finally:
        UPDATE_LOCK.release()
