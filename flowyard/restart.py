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
from typing import Any

log = logging.getLogger("flowyard.restart")


def _restart(app: Any, delay: float) -> None:
    time.sleep(delay)
    log.info("Flowyard restarts")
    try:
        app.state.database.dispose()
    except Exception:  # noqa: BLE001 - the restart goes on; the new process opens its own connections
        log.warning("the database connections could not be closed before the restart", exc_info=True)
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
