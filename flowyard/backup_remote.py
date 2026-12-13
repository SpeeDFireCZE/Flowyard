# SPDX-License-Identifier: AGPL-3.0-or-later
"""The backups in the place the admin chose (plan 77; the owner, 11. 12. 2026: one place, no copy left here): which
place (Settings → Tasks and backups: S3, Azure Blob or WebDAV; none: the folder as before), sending a backup there
(encrypted with the backups' password when there is one), keeping the newest there, listing them and fetching one
back (decrypted). The backup's .json, which holds no secret, goes as it is, last, so a backup is listed once whole.
The secrets are kept encrypted (instance_settings.set_secret) and never shown back."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from . import audit, instance_settings
from .backup_places import KINDS, Place, Remote, crypt
from .backups import NAME, NOT_A_BACKUP, Backup, RestoreRefused, files_path, read
from .i18n_keys import N_

PLACE_KEY = "backups.place"
SECRET_PREFIX = "backups.place."
PASSWORD_KEY = "backups.password"
FIELDS = {"s3": ("s3_endpoint", "s3_region", "s3_bucket", "s3_prefix", "s3_access_key", "s3_path_style"),
          "azure": ("azure_account", "azure_container", "azure_prefix", "azure_endpoint"),
          "webdav": ("webdav_address", "webdav_user")}
SECRETS = {"s3": ("s3_secret_key",), "azure": ("azure_key", "azure_sas"), "webdav": ("webdav_password",)}
ALL_SECRETS = (*(name for names in SECRETS.values() for name in names), "backups_password")
REQUIRED = {"s3": ("s3_bucket", "s3_access_key", "s3_secret_key"), "azure": ("azure_account", "azure_container"),
            "webdav": ("webdav_address", "webdav_user", "webdav_password")}
FILL_IN = N_("Fill this in.")
KEY_OR_SAS = N_("Give the account's key or a SAS token.")
AN_ADDRESS = N_("An address of http:// or https://.")
NOT_ENCRYPTED = N_("This backup is not encrypted, though the backups have a password: it is refused. To restore one of "
                   "before the password, remove the password first.")
NOT_PRUNED = N_("The backup {name} was sent, but the older ones there could not be deleted: {why}")  # review, M2
KEPT_HERE = N_("The backup {name} could not be sent and stays in the data folder: {why}")
LABELS = {"s3": "S3", "azure": "Azure Blob", "webdav": "WebDAV"}
NAMED_BY = {"s3": "s3_bucket", "azure": "azure_container", "webdav": "webdav_address"}  # what the label shows of it
ADDRESSES = {"azure": "azure_endpoint", "webdav": "webdav_address"}  # http(s) only; S3's endpoint may be a bare host
# Where a place's secrets go: a kept secret is for the place it was entered for; another place asks for it again
# (security audit of 12. 12.: Test and save with a new address and the secret left empty sent the kept one there)
TARGETS = {"s3": ("s3_endpoint", "s3_bucket"), "azure": ("azure_account", "azure_endpoint"),
           "webdav": ("webdav_address",)}


class PlaceInvalid(Exception):
    def __init__(self, problems: dict[str, str]) -> None:
        super().__init__("place invalid")
        self.problems = problems


def stored(db: Session) -> dict[str, Any]:
    try:
        found = json.loads(instance_settings.get(db, PLACE_KEY) or "{}")
    except ValueError:
        found = {}
    return found if isinstance(found, dict) and found.get("kind") in KINDS else {"kind": "folder"}


def _setting(name: str) -> str:
    """The instance setting a secret of the form is kept under."""
    return PASSWORD_KEY if name == "backups_password" else SECRET_PREFIX + name


def _secrets(db: Session, box: Any, kind: str) -> dict[str, str]:
    return {name: instance_settings.get_secret(db, _setting(name), box) or "" for name in SECRETS.get(kind, ())}


def has_secrets(db: Session) -> set[str]:
    """The secrets kept (the page says "kept", never what)."""
    from .models import Setting

    return {name for name in ALL_SECRETS if db.get(Setting, _setting(name)) is not None}


def build(kind: str, values: dict[str, Any]) -> Place | None:
    """The place of these values; None for the folder."""
    if kind == "s3":
        from .backup_places.s3 import S3

        return S3(values.get("s3_endpoint", ""), values.get("s3_region", ""), values["s3_bucket"],
                  values.get("s3_prefix", ""), values["s3_access_key"], values["s3_secret_key"],
                  path_style=bool(values.get("s3_path_style")))
    if kind == "azure":
        from .backup_places.azure import Azure

        return Azure(values["azure_account"], values["azure_container"], values.get("azure_prefix", ""),
                     key=values.get("azure_key", ""), sas=values.get("azure_sas", ""),
                     endpoint=values.get("azure_endpoint", ""))
    if kind == "webdav":
        from .backup_places.webdav import WebDav

        return WebDav(values["webdav_address"], values["webdav_user"], values["webdav_password"])
    return None


def place_of(db: Session, box: Any) -> Place | None:
    chosen = stored(db)
    if chosen["kind"] == "folder":
        return None
    return build(chosen["kind"], {**chosen, **_secrets(db, box, chosen["kind"])})


def password(db: Session, box: Any) -> str:
    return instance_settings.get_secret(db, PASSWORD_KEY, box) or ""


def label(db: Session) -> str:
    chosen = stored(db)
    if chosen["kind"] not in LABELS:
        return ""
    return f"{LABELS[chosen['kind']]}: {chosen.get(NAMED_BY[chosen['kind']], '')}"


def _cleared(typed: dict[str, str], kind: str) -> set[str]:
    """The kept secrets to drop (code review of 1.2.0, M3): those ticked Remove, and Azure's other way in when one is
    typed (a key kept would win over a new SAS token)."""
    dropped = {name for name in ALL_SECRETS if typed.get(f"clear_{name}") == "1"}
    if kind == "azure":
        key, sas = typed.get("azure_key", "").strip(), typed.get("azure_sas", "").strip()
        dropped |= {"azure_key"} if sas and not key else {"azure_sas"} if key and not sas else set()
    return dropped


def _values(db: Session, box: Any, typed: dict[str, str]) -> tuple[str, dict[str, Any]]:
    """The typed place, a secret left empty taking the one kept (unless dropped); PlaceInvalid with each field's
    problem."""
    kind = typed["kind"] if typed.get("kind") in KINDS else "folder"
    values: dict[str, Any] = {name: typed.get(name, "").strip() for name in FIELDS.get(kind, ())}
    if kind == "s3":
        values["s3_path_style"] = typed.get("s3_path_style") == "1"
    kept, dropped = _secrets(db, box, kind), _cleared(typed, kind)
    values.update({name: typed.get(name, "").strip() or ("" if name in dropped else kept.get(name, ""))
                   for name in SECRETS.get(kind, ())})
    problems = {name: FILL_IN for name in REQUIRED.get(kind, ()) if not values.get(name)}
    before = stored(db)
    moved = before.get("kind") != kind or any(before.get(name, "") != values.get(name, "")
                                              for name in TARGETS.get(kind, ()))
    if moved:
        problems.update({name: instance_settings.SECRET_AGAIN for name in SECRETS.get(kind, ())
                         if kept.get(name) and name not in dropped and not typed.get(name, "").strip()})
    if kind == "azure" and not (values.get("azure_key") or values.get("azure_sas")):
        problems["azure_key"] = KEY_OR_SAS
    address = values.get(ADDRESSES.get(kind, ""), "")
    if address and not address.startswith(("http://", "https://")):
        problems[ADDRESSES[kind]] = AN_ADDRESS
    if problems:
        raise PlaceInvalid(problems)
    return kind, values


def save(db: Session, box: Any, typed: dict[str, str], *, actor: Any, ip: str | None) -> None:
    kind, values = _values(db, box, typed)
    plain = {"kind": kind, **{name: values[name] for name in FIELDS.get(kind, ())}}
    instance_settings.set(db, PLACE_KEY, json.dumps(plain))
    changed = []
    dropped = _cleared(typed, kind)
    for name in (*SECRETS.get(kind, ()), "backups_password"):  # a secret left empty keeps the one kept
        if typed.get(name, "").strip():
            instance_settings.set_secret(db, _setting(name), typed[name].strip(), box)
            changed.append(name)
        elif name in dropped and instance_settings.remove(db, _setting(name)):
            changed.append(name)
    if actor is not None:  # what changed, never a secret's value (nor a name the audit takes for one)
        said = {name: value for name, value in plain.items() if not any(mark in name for mark in audit.SECRET_MARKERS)}
        audit.record(db, "backups.place_changed", actor=actor, ip=ip, details={**said, "changed": changed})


def try_typed(db: Session, box: Any, typed: dict[str, str]) -> None:
    """Settings' Test: the typed place takes, lists and deletes a small file (PlaceInvalid, PlaceFailed)."""
    from .backup_places import test

    kind, values = _values(db, box, typed)
    place = build(kind, values)
    if place is not None:
        test(place)


def _parts(backup: Backup) -> list[Path]:
    files = files_path(backup.path)
    return [backup.path, files] if files.exists() else [backup.path]


def send(place: Place, backup: Backup, secret: str) -> None:
    """The backup's files sent (encrypted with `secret` when there is one), its .json last."""
    with tempfile.TemporaryDirectory(prefix="flowyard-send-", dir=backup.path.parent) as work:
        for path in _parts(backup):
            sealed = path
            if secret:
                sealed = Path(work) / path.name
                crypt.encrypt(path, sealed, secret)
            place.put(sealed, path.name)
    place.put(backup.meta_path, backup.meta_path.name)


def _backups(files: list[Remote]) -> list[str]:
    """The names of the whole backups there (their .json too), the newest first; files of others left alone."""
    names = {one.name for one in files}
    return sorted((name for name in names if NAME.fullmatch(name) and f"{name}.json" in names), reverse=True)


def keep(place: Place, count: int) -> int:
    files = place.files()
    names = {one.name for one in files}
    old = _backups(files)[count:]
    for name in old:
        for part in (name, f"{name}.files.tar", f"{name}.json"):
            if part in names:
                place.delete(part)
    return len(old)


def listing(place: Place) -> list[dict[str, Any]]:
    """The backups there, the newest first: name, size and when (from the file)."""
    files = place.files()
    by_name = {one.name: one for one in files}
    return [{"name": name, "size": by_name[name].size, "modified": by_name[name].modified}
            for name in _backups(files)]


def fetch(place: Place, name: str, into: Path, secret: str) -> Backup:
    """The backup brought back into `into`, decrypted; RestoreRefused when it is none of ours, or, with a backups'
    password, not encrypted (somebody who may write there but has not the password cannot put one in; security review
    of 1.2.0)."""
    there = {one.name for one in place.files()}
    if not NAME.fullmatch(name) or name not in there or f"{name}.json" not in there:
        raise RestoreRefused(NOT_A_BACKUP)
    into.mkdir(parents=True, exist_ok=True, mode=0o700)
    for part in (name, f"{name}.files.tar"):
        if part not in there:
            continue
        got = _inside(into, f"{part}.got")
        kept = _inside(into, part)
        place.get(part, got)
        if crypt.is_encrypted(got):
            crypt.decrypt(got, kept, secret)
            got.unlink()
        elif secret:
            got.unlink()
            raise RestoreRefused(NOT_ENCRYPTED)
        else:
            got.replace(kept)
    place.get(f"{name}.json", _inside(into, f"{name}.json"))
    return read(_inside(into, name))


def _inside(folder: Path, name: str) -> Path:
    """`name` in `folder`, never out of it (NAME already allows no / nor ..; this says so where a path is made, as
    GitHub's code scanning reads it)."""
    root = os.path.realpath(folder)
    found = os.path.realpath(os.path.join(root, name))
    if not found.startswith(root + os.sep):
        raise RestoreRefused(NOT_A_BACKUP)
    return Path(found)
