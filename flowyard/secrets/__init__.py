# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials kept in a vault (spec 2026-11-29-flowyard-secret-stores-design.md; plans 24 and 46): the keys of projects
and workflows (keys.py), the connections to the vaults (connections.py) and their clients (infisical, vault, aws, azure
over base.py), how a credential names its secrets there (placing.py) and what a run reads (values.py)."""
