# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small IMAP server for the tests (plan 23): LOGIN, AUTHENTICATE PLAIN, LIST (plan 67), SELECT and EXAMINE, UID SEARCH,
UID FETCH (UID, RFC822.SIZE, FLAGS, BODY.PEEK[]), UID STORE, UID MOVE, UID COPY, EXPUNGE and UID EXPUNGE,
STARTTLS or TLS from the start (a context of tests/fakes/tls.py), NOOP, LOGOUT. Mail lives in
`Mailbox.folders`: a folder's UIDVALIDITY and its mails (uid, flags, bytes). Like real servers it names MOVE
and UIDPLUS only after sign-in (`Mailbox.move`, `uidplus`); `refuse` answers a command NO; `drip` waits that
long before each line it sends; `bigger` sends a literal that many bytes longer than the mail's size; `endless` names a verb
it never stops answering."""
from __future__ import annotations

import re
import socketserver
import threading
from dataclasses import dataclass, field

USER, PASSWORD = "ada", "pa55"


@dataclass
class Folder:
    validity: int = 7
    next_uid: int = 1
    mails: list[list] = field(default_factory=list)  # [uid, set of flags, bytes]

    def add(self, raw: bytes, flags: set[str] | None = None) -> int:
        uid = self.next_uid
        self.next_uid += 1
        self.mails.append([uid, set(flags or ()), raw])
        return uid


@dataclass
class Mailbox:
    folders: dict[str, Folder] = field(default_factory=lambda: {"INBOX": Folder(), "Done": Folder(validity=9)})
    log: list[str] = field(default_factory=list)  # the commands it was sent (LOGIN without its password)
    move: bool = True
    uidplus: bool = True
    auth_plain: bool = True
    password: str = PASSWORD
    refuse: dict[str, str] = field(default_factory=dict)  # a verb (e.g. "UID FETCH") -> the text of its NO
    bad: set[str] = field(default_factory=set)  # the verbs refused with BAD, at which imaplib raises
    drip: float = 0.0
    bigger: int = 0
    endless: str = ""  # a verb it answers with lines that never end


def _uids(spec: str, folder: Folder) -> list[int]:
    """The UIDs of a set such as 4, 4:7, 5:*, 3,8 that the folder has."""
    found: set[int] = set()
    have = [mail[0] for mail in folder.mails]
    top = max(have, default=0)
    for part in spec.split(","):
        if ":" in part:
            low, high = part.split(":")
            low_n = top if low == "*" else int(low)
            high_n = top if high == "*" else int(high)
            low_n, high_n = min(low_n, high_n), max(low_n, high_n)
            found |= {uid for uid in have if low_n <= uid <= high_n}
        elif part == "*":
            found |= {top} if top else set()
        else:
            found |= {int(part)} & set(have)
    return sorted(found)


class _Handler(socketserver.StreamRequestHandler):
    mailbox: Mailbox
    tls = None
    from_start = False

    def setup(self) -> None:
        if self.tls is not None and self.from_start:
            self.request = self.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def say(self, line: str | bytes) -> None:
        if self.mailbox.drip:
            import time

            time.sleep(self.mailbox.drip)
        self.wfile.write((line if isinstance(line, bytes) else line.encode()) + b"\r\n")

    def capabilities(self, signed_in: bool) -> str:
        found = ["IMAP4rev1"]
        if self.tls is not None and not self.from_start and not signed_in:
            found.append("STARTTLS")
        if self.mailbox.auth_plain and not signed_in:
            found.append("AUTH=PLAIN")
        if signed_in:
            found += (["MOVE"] if self.mailbox.move else []) + (["UIDPLUS"] if self.mailbox.uidplus else [])
        return " ".join(found)

    def handle(self) -> None:
        self.say("* OK fake IMAP ready")
        selected: Folder | None = None
        signed_in = False
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            tag, _, rest = line.partition(" ")
            verb, _, args = rest.partition(" ")
            verb = verb.upper()
            if verb == "UID":
                sub, _, args = args.partition(" ")
                verb = f"UID {sub.upper()}"
            self.mailbox.log.append(verb if verb in ("LOGIN", "AUTHENTICATE") else f"{verb} {args}".strip())
            if verb in self.mailbox.refuse:
                self.say(f"{tag} {'BAD' if verb in self.mailbox.bad else 'NO'} {self.mailbox.refuse[verb]}")
                continue
            while verb == self.mailbox.endless:
                self.wfile.write(b'* LIST (\\HasNoChildren) "/" one\r\n' * 1000)
            if verb == "CAPABILITY":
                self.say(f"* CAPABILITY {self.capabilities(signed_in)}")
                self.say(f"{tag} OK done")
            elif verb == "AUTHENTICATE" and args.upper() == "PLAIN" and self.mailbox.auth_plain:
                import base64

                self.say("+ ")
                given = base64.b64decode(self.rfile.readline().strip() or b"=").split(b"\0")
                signed_in = len(given) == 3 and (given[1].decode("utf-8", "replace"), given[2].decode("utf-8", "replace")) \
                    == (USER, self.mailbox.password)
                self.say(f"{tag} OK signed in" if signed_in else f"{tag} NO [AUTHENTICATIONFAILED] wrong user or password")
            elif verb == "STARTTLS":
                self.say(f"{tag} OK begin TLS")
                self.wfile.flush()
                self.request = self.tls.wrap_socket(self.request, server_side=True)
                self.rfile, self.wfile = self.request.makefile("rb"), self.request.makefile("wb", buffering=0)
            elif verb == "LOGIN":
                given = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', args)
                user, password = (re.sub(r"\\(.)", r"\1", "".join(one)) for one in given) if len(given) == 2 else ("", "")
                signed_in = (user, password) == (USER, self.mailbox.password)
                self.say(f"{tag} OK signed in" if signed_in else f"{tag} NO [AUTHENTICATIONFAILED] wrong user or password")
            elif not signed_in and verb not in ("NOOP", "LOGOUT"):
                self.say(f"{tag} BAD sign in first")
            elif verb in ("SELECT", "EXAMINE"):
                name = args.strip().strip('"')
                selected = self.mailbox.folders.get(name)
                if selected is None:
                    self.say(f"{tag} NO no such folder")
                    continue
                self.say(f"* {len(selected.mails)} EXISTS")
                self.say(f"* OK [UIDVALIDITY {selected.validity}] ok")
                self.say(f"* OK [UIDNEXT {selected.next_uid}] ok")
                self.say(f"{tag} OK [READ-WRITE] selected")
            elif verb == "UID SEARCH":
                spec = args.split()[-1] if args.upper().startswith("UID ") else "1:*"
                found = _uids(spec, selected) if selected else []
                self.say("* SEARCH" + "".join(f" {uid}" for uid in found))
                self.say(f"{tag} OK searched")
            elif verb == "UID FETCH":
                spec, _, what = args.partition(" ")
                for uid in _uids(spec, selected):
                    position, mail = next((n, m) for n, m in enumerate(selected.mails, 1) if m[0] == uid)
                    parts = [f"UID {uid}"]
                    if "RFC822.SIZE" in what.upper():
                        parts.append(f"RFC822.SIZE {len(mail[2])}")
                    if "FLAGS" in what.upper():
                        parts.append(f"FLAGS ({' '.join(sorted(mail[1]))})")
                    if "BODY" in what.upper():
                        content = mail[2] + b"x" * self.mailbox.bigger
                        head = f"* {position} FETCH ({' '.join(parts)} BODY[] {{{len(content)}}}".encode()
                        self.say(head)
                        self.wfile.write(content + b")\r\n")
                    else:
                        self.say(f"* {position} FETCH ({' '.join(parts)})")
                self.say(f"{tag} OK fetched")
            elif verb == "UID STORE":
                spec, _, change = args.partition(" ")
                flags = set(re.findall(r"\\\w+", change))
                for uid in _uids(spec, selected):
                    mail = next(m for m in selected.mails if m[0] == uid)
                    mail[1] = mail[1] | flags if "+" in change else mail[1] - flags
                self.say(f"{tag} OK stored")
            elif verb in ("UID MOVE", "UID COPY"):
                spec, _, target_name = args.partition(" ")
                target = self.mailbox.folders.get(target_name.strip().strip('"'))
                if target is None:
                    self.say(f"{tag} NO [TRYCREATE] no such folder")
                    continue
                for uid in _uids(spec, selected):
                    mail = next(m for m in selected.mails if m[0] == uid)
                    target.add(mail[2], mail[1] - {"\\Deleted"})
                    if verb == "UID MOVE":
                        selected.mails.remove(mail)
                self.say(f"{tag} OK done")
            elif verb == "EXPUNGE":
                selected.mails[:] = [m for m in selected.mails if "\\Deleted" not in m[1]]
                self.say(f"{tag} OK expunged")
            elif verb == "UID EXPUNGE" and self.mailbox.uidplus:
                chosen = set(_uids(args.strip(), selected))
                selected.mails[:] = [m for m in selected.mails if not (m[0] in chosen and "\\Deleted" in m[1])]
                self.say(f"{tag} OK expunged")
            elif verb == "LIST":  # plan 67: the folders, as a server names them (modified UTF-7, "/" between levels)
                from flowyard.runs.mailboxes import mailbox_name  # a name beyond ASCII in modified UTF-7

                for name in self.mailbox.folders:
                    self.say(f'* LIST (\\HasNoChildren) "/" {mailbox_name(name)}')
                self.say(f"{tag} OK done")
            elif verb == "LOGOUT":
                self.say("* BYE see you")
                self.say(f"{tag} OK bye")
                return
            else:
                self.say(f"{tag} OK")


def start(mailbox: Mailbox, tls=None, from_start: bool = False) -> tuple[socketserver.ThreadingTCPServer, int]:
    handler = type("Handler", (_Handler,), {"mailbox": mailbox, "tls": tls, "from_start": from_start})
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]
