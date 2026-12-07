# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of an update (flowyard.updates.update): fixed git and pip commands, each with a time
limit, and the checks made on the new commit before anything is downloaded.

Adapted from the owner's Jellyscope (jellyscope/updates.py, same author), synchronous here: the
route that runs an update is a plain function in FastAPI's thread pool.

- Only fixed argument lists run, never a shell: git -C <root> ..., and <this Python> -m pip
  install. Nothing a person types reaches them.
- git never asks for a password (GIT_TERMINAL_PROMPT=0): nobody is at a terminal to type it.
- A command that runs longer than its limit is killed with whatever it started (git's helper for
  the network would keep the output open): every command runs in a session of its own.
"""
from __future__ import annotations

import dataclasses
import os
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Mapping
from pathlib import Path

from .i18n_keys import N_

GIT_TIMEOUT_SECONDS = 120
PIP_TIMEOUT_SECONDS = 1800
SHA = re.compile(r"[0-9a-f]{7,64}")
PYTHON_MINIMUM_FILE = "python-minimum"
PACKAGE_FILES = ("requirements.txt", "constraints.txt")

NEEDS_PYTHON = N_("The new version needs Python {required} or newer, this server runs {current}. Nothing was "
                  "downloaded, this version keeps running.")
PACKAGES_REFUSED = N_("The packages of the new version cannot be installed on this server, so nothing was "
                      "downloaded and this version keeps running. What pip says: {output}")
PUT_BACK = N_("The packages of the new version could not be installed, so the previous version was put back "
              "and keeps running. What pip says: {output}")
OLD_PACKAGES_NOT_BACK = N_("The packages of the new version could not be installed. The previous version was put "
                          "back, but not all of its packages: run pip install -r requirements.txt in the Flowyard "
                          "folder before the next restart. What pip says: {output}")
NOT_PUT_BACK = N_("The packages of the new version could not be installed, and the previous version could not be "
                  "put back. Before the next restart run in the Flowyard folder: git reset --keep {commit} - What "
                  "pip says: {output}")


@dataclasses.dataclass(frozen=True)
class Outcome:
    code: int
    output: str


@dataclasses.dataclass(frozen=True)
class Refusal:
    """Why a step stops the update: a message key and its values."""
    message: str
    values: Mapping[str, str] = dataclasses.field(default_factory=dict)


def environment() -> dict[str, str]:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def run(command: list[str], *, cwd: Path, limit: float = GIT_TIMEOUT_SECONDS, merge_errors: bool = True) -> Outcome:
    """Run `command` (no shell) for at most `limit` seconds; its exit code and output (stderr in it,
    unless `merge_errors` is False: then only stdout, as for a file's content)."""
    try:
        process = subprocess.Popen(command, cwd=cwd, env=environment(), stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT if merge_errors else subprocess.DEVNULL,
                                   start_new_session=True)
    except OSError as error:  # not installed, not executable
        return Outcome(-1, f"{Path(command[0]).name} could not be started: {error}")
    try:
        output, _ = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        return Outcome(-1, f"{Path(command[0]).name} did not finish within {limit:g} s and was stopped.")
    return Outcome(process.returncode, output.decode("utf-8", "replace"))


def git(root: Path, *args: str, content: bool = False) -> Outcome:
    return run(["git", "-C", str(root), *args], cwd=root, merge_errors=not content)


def pip(*args: str, limit: float) -> Outcome:
    """pip install with the Python Flowyard runs on: one place for the trial and the installation."""
    return run([sys.executable, "-m", "pip", "install", "--quiet", *args], cwd=Path.cwd(), limit=limit)


def git_installed() -> bool:
    return shutil.which("git") is not None


def follows_a_branch(root: Path) -> bool:
    return git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").code == 0


SAFE_SCHEMES = frozenset({"https", "ssh", "git+ssh", "ssh+git", "file"})


def safe_remote(address: str) -> bool:
    """Whether nobody on the way can change what comes from the address: https, ssh (also written user@host:path)
    or a folder of this machine; not http, git:// or ftp."""
    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*::", address):  # git's <transport>::<address>: any helper, also http
        return False
    scheme = re.match(r"([A-Za-z][A-Za-z0-9+.-]*)://", address)
    return scheme is None or scheme.group(1).lower() in SAFE_SCHEMES


def unsafe_upstream(root: Path) -> bool:
    """Whether the followed branch is fetched over an address that is not safe (as git itself rewrites it). A branch
    of this copy has none: safe. An address git cannot tell is taken as unsafe (review of the audit, 7)."""
    branch = git(root, "symbolic-ref", "-q", "HEAD", content=True).output.strip()
    name = git(root, "for-each-ref", "--format=%(upstream:remotename)", branch, content=True).output.strip() \
        if branch else ""
    if not name or name == ".":
        return False
    found = git(root, "remote", "get-url", "--", name, content=True)
    return found.code != 0 or not found.output.strip() or not safe_remote(found.output.strip())


def writable(root: Path) -> bool:
    """May Flowyard write its code (the folder and git's own) and its packages?"""
    folders = [root, Path(sysconfig.get_path("purelib"))]
    # A worktree has a git folder of its own and shares the objects and branches of the common one:
    # an update writes into both.
    for which in ("--git-dir", "--git-common-dir"):
        found = git(root, "rev-parse", "--path-format=absolute", which, content=True)
        if found.code == 0 and found.output.strip():
            folders.append(Path(found.output.strip()))
    return all(os.access(folder, os.W_OK) for folder in folders)


def has_local_changes(root: Path) -> bool:
    return git(root, "diff", "--quiet").code != 0 or git(root, "diff", "--cached", "--quiet").code != 0


TAG_NAME = re.compile(r"[0-9][0-9A-Za-z.]{0,40}")


def fetch_release(root: Path, version: str) -> str | None:
    """Fetch once, with the tags, and name the commit of the release's tag: X.Y.Z as releases are tagged (as the
    owner's Jellyscope; an older vX.Y.Z is read too), and only when it lies on the branch this copy follows. None
    when the fetch fails, there is no such tag, or it is beside the branch. So an update installs the release the
    page showed, never whatever the branch's tip holds (audit of 5. 12., operations I2)."""
    if not TAG_NAME.fullmatch(version):
        return None
    if git(root, "fetch", "--quiet", "--tags").code != 0:
        return None
    for name in (version, f"v{version}"):
        found = git(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{name}^{{commit}}", content=True)
        commit = found.output.strip()
        if found.code == 0 and SHA.fullmatch(commit):
            return commit if git(root, "merge-base", "--is-ancestor", commit, "@{u}").code == 0 else None
    return None


def head(root: Path) -> str | None:
    running = git(root, "rev-parse", "HEAD", content=True).output.strip()
    return running if SHA.fullmatch(running) else None


def _running_python() -> str:
    return "%d.%d" % sys.version_info[:2]


def check_new_commit(root: Path, verified: str) -> Refusal | None:
    """Will the new commit run here? Its Python minimum first, then - when its packages changed - a
    trial installation of them (pip --dry-run). None: yes, or it cannot be told (an old pip)."""
    minimum = git(root, "show", f"{verified}:{PYTHON_MINIMUM_FILE}", content=True)
    required = minimum.output.strip() if minimum.code == 0 else ""
    if re.fullmatch(r"3\.\d{1,2}", required) and tuple(map(int, required.split("."))) > sys.version_info[:2]:
        return Refusal(NEEDS_PYTHON, {"required": required, "current": _running_python()})
    if git(root, "diff", "--quiet", "HEAD", verified, "--", *PACKAGE_FILES).code == 0:
        return None
    with tempfile.TemporaryDirectory() as folder:
        for name in PACKAGE_FILES:
            content = git(root, "show", f"{verified}:{name}", content=True)
            if content.code == 0:
                (Path(folder) / name).write_text(content.output, encoding="utf-8")
        if not (Path(folder) / "requirements.txt").exists():
            return None
        trial = pip("--dry-run", "-r", str(Path(folder) / "requirements.txt"), limit=PIP_TIMEOUT_SECONDS)
    if trial.code == 0 or "no such option: --dry-run" in trial.output:
        return None
    return Refusal(PACKAGES_REFUSED, {"output": trial.output.strip()[-400:]})


def install(root: Path, running: str) -> Refusal | None:
    """Install the packages of the code now in `root`; when that fails, put the code back to
    `running` (left there, the new code would start at the next restart with the old packages)."""
    installed = pip("-r", str(root / "requirements.txt"), limit=PIP_TIMEOUT_SECONDS)
    if installed.code == 0:
        return None
    said = installed.output.strip()[-400:]
    if git(root, "reset", "--keep", running).code != 0:
        return Refusal(NOT_PUT_BACK, {"output": said, "commit": running})
    # pip installs package by package: some of the new version's may be in already.
    if pip("-r", str(root / "requirements.txt"), limit=PIP_TIMEOUT_SECONDS).code != 0:
        return Refusal(OLD_PACKAGES_NOT_BACK, {"output": said})
    return Refusal(PUT_BACK, {"output": said})
