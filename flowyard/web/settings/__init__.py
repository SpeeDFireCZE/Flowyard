# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings of the instance (admins): the page and its sections, each a module that
registers what its tab shows (page.section) and holds the routes of its forms."""
from fastapi import APIRouter

from . import (api, audit_log, database, email, files, groups, interface, log, log_rotation, log_shipping, notifications, page, runs,
               secret_stores, sign_in, tasks, trash, updates, users)

router = APIRouter()
for module in (page, interface, users, groups, sign_in, email, notifications, api, secret_stores, runs, files,
               tasks, database, log, audit_log, log_rotation, log_shipping, updates, trash):
    router.include_router(module.router)
