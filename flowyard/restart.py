# SPDX-License-Identifier: AGPL-3.0-or-later
"""Restarting Flowyard from Settings (design of the log and updates, A6): the process replaces
itself with a new one of the same command (os.execv), so it needs no service manager, and keeps
its process id (systemd, a container's PID 1 or supervisord see no stop).

Adapted from the owner's Jellyscope (jellyscope/web/settings/updates.py _schedule_restart, same
author). The answer that asked for it goes out first (a short wait); the database's connections are
closed by hand, since nothing after exec would close them. Python's sockets are not inherited, so
the new process can listen on the port again. When exec fails the process ends (os._exit): a
service manager or a container's restart policy starts it again.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger("flowyard.restart")


def end_all(*stops: Callable[[], Any]) -> None:
    """What the server runs ended, one after another, whatever becomes of the others: with the database away the first
    that asked it left out the runs' time to finish, the notices and the log that wait."""
    for stop in stops:
        try:
            stop()
        except Exception:  # noqa: BLE001
            log.warning("%s did not end in order", getattr(stop, "__qualname__", stop), exc_info=True)


def _restart(app: Any, delay: float) -> None:
    """What nothing after exec would do: the places being looked at given back, the log that waits sent on."""
    time.sleep(delay)
    log.info("Flowyard restarts")
    end_all(*(one.stop for one in app.state.pollers), app.state.logs.stop, app.state.database.dispose)
    for handler in logging.getLogger().handlers:
        handler.flush()
    try:
        os.execv(sys.executable, [sys.executable, *sys.argv])
    except OSError:
        log.exception("Flowyard could not restart itself; it stops")
        os._exit(1)


def schedule(app: Any, delay: float = 1.0) -> None:
    """Restart the process in `delay` seconds (in a thread of its own)."""
    threading.Thread(target=_restart, args=(app, delay), name="flowyard-restart", daemon=True).start()
