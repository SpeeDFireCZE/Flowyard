# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbound HTTP of runs (design of runs, B6; design 0.1, 6.8): the SSRF guard (guard.py) and the
one client every step uses (client.py). Nothing else in Flowyard calls the web for a workflow
(tests/test_guards_engine.py)."""
