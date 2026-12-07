# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings of the instance (admins): the page and its sections, each a module that
registers what its tab shows (page.section) and holds the routes of its forms."""
from fastapi import APIRouter

from . import (api, database, email, groups, interface, log, notifications, page, runs, secret_stores,
               sign_in, tasks, trash, updates, users)

router = APIRouter()
for module in (page, interface, users, groups, sign_in, email, notifications, api, secret_stores, runs,
               tasks, database, log, updates, trash):
    router.include_router(module.router)
