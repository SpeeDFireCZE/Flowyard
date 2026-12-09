# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhook calls that run nothing, in the log (plan 75; the owner, 9. 12. 2026: a call inside a cluster never reached
the flow and left no trace): one line a call that a webhook address refused, with why in words and the caller's
address; never its body, query, headers or a token (paths are chosen by people, tokens ride in headers). The same
address, method and answer at most once a minute, the calls in between counted on its next line; at most
LINES_A_MINUTE lines a minute in all, the others counted; KEYS addresses remembered at most (the oldest forgotten), so
a scan of paths costs a bounded memory and log."""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict

log = logging.getLogger("flowyard.web.webhooks")

EVERY = 60.0  # seconds between two lines of one address, method and answer
LINES_A_MINUTE = 30
# a path nobody holds or listens on has lines of its own, so a scan never hides a real refusal (security review of
# 1.1.2, M6)
UNKNOWN_A_MINUTE = 10
KEYS = 1000
PATH_MOST = 120
PREFIX = {"production": "/webhook/", "uat": "/webhook-uat/", "test": "/webhook-test/"}


class Misses:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.seen: OrderedDict[tuple[str, str, str, int], list[float]] = OrderedDict()  # [last line at, held back]
        # by known (an address somebody holds) and unknown: (its minute's start, lines said in it, lines held back)
        self.minute = {True: (0.0, 0, 0), False: (0.0, 0, 0)}

    def note(self, environment: str, path: str, method: str, code: int, why: str, client: str, now: float, *,
             known: bool = True) -> bool:
        """Log the miss unless one of the caps holds it back; whether it was said."""
        shown = _printable(path if len(path) <= PATH_MOST else path[:PATH_MOST] + "…")
        key = (environment, shown, method, code)  # the cut path: a long one costs no memory (M6)
        with self.lock:
            last = self.seen.get(key)
            if last is not None and now - last[0] < EVERY:
                last[1] += 1
                return False
            start, said, held_lines = self.minute[known]
            if now - start >= EVERY:
                start, said = now, 0
            if said >= (LINES_A_MINUTE if known else UNKNOWN_A_MINUTE):
                self.minute[known] = (start, said, held_lines + 1)
                return False
            self.minute[known] = (start, said + 1, 0)
            held = int(last[1]) if last else 0
            self.seen[key] = [now, 0]
            self.seen.move_to_end(key)
            while len(self.seen) > KEYS:
                self.seen.popitem(last=False)
        more = ((f" (and {held} more since the last line)" if held else "")
                + (f" ({held_lines} lines held back before)" if held_lines else ""))
        log.warning("webhook call ran nothing: %s %s %s%s -> %s: %s; from %s%s", environment, method,
                    PREFIX.get(environment, "/"), shown, code, why, client or "an unknown address", more)
        return True


def _printable(text: str) -> str:
    """A character that is not printable (a control or a direction mark) as its escape: a caller's path never fakes a
    line or turns the log's text around (security review of 1.1.2, M7)."""
    return "".join(one if one.isprintable() else one.encode("unicode_escape").decode("ascii") for one in text)


def of(app_state: object) -> Misses:
    """The app's (each app its own: a test's app starts with none remembered)."""
    found = getattr(app_state, "webhook_misses", None)
    if found is None:
        found = Misses()
        setattr(app_state, "webhook_misses", found)
    return found
