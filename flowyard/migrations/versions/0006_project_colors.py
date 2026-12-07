# SPDX-License-Identifier: AGPL-3.0-or-later
"""any colour for a project

A project's colour becomes any RGB colour, stored as #rrggbb in lowercase, instead of one of six
names. Each name becomes the colour its square had in the dark theme (the --project-<name>-fg
tokens of before), so nothing changes there; whatever else stands in the column (no page could
store it) becomes a code too, or the grey of the personal projects. Going back gives every code
the nearest of the six names: a grey (too little colour to have a hue) is grey, any other the
name of the nearest hue. The column stays as it is, VARCHAR(20); only its values change, the
same way on SQLite and PostgreSQL.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-27 12:00:00.000000
"""
from __future__ import annotations

import colorsys
import re

import sqlalchemy as sa
from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

# The colours as written here, frozen: later changes of the code do not change this step.
NAMED = {'grey': '#a39fad', 'yellow': '#f0c25e', 'blue': '#7db2ff', 'violet': '#c2a2ff', 'green': '#5fd0ae',
         'red': '#f07a7a'}
GREY = NAMED['grey']
CODE = re.compile(r'#(?:[0-9a-f]{3}|[0-9a-f]{6})', re.ASCII | re.IGNORECASE)
# Below this chroma (largest channel minus smallest, 0-1) a colour counts as grey.
MIN_CHROMA = 0.08


def _code(value: str) -> str:
    """What 0006 stores for a value of the column."""
    if value in NAMED:
        return NAMED[value]
    value = value.strip()
    if not CODE.fullmatch(value):
        return GREY
    digits = value[1:].lower()
    return '#' + (''.join(digit * 2 for digit in digits) if len(digits) == 3 else digits)


def _channels(code: str) -> tuple[float, float, float]:
    return tuple(int(code[index:index + 2], 16) / 255 for index in (1, 3, 5))  # type: ignore[return-value]


def _hue_distance(first: float, second: float) -> float:
    distance = abs(first - second) % 1
    return min(distance, 1 - distance)


def _name(value: str) -> str:
    """The nearest of the six names for a stored colour."""
    code = _code(value)
    rgb = _channels(code)
    if max(rgb) - min(rgb) < MIN_CHROMA:
        return 'grey'
    hue = colorsys.rgb_to_hls(*rgb)[0]
    hues = {name: colorsys.rgb_to_hls(*_channels(named))[0] for name, named in NAMED.items() if name != 'grey'}
    return min(hues, key=lambda name: _hue_distance(hue, hues[name]))


def _recolour(change) -> None:
    """Every distinct value of projects.color to change(value), one UPDATE per value that changes."""
    connection = op.get_bind()
    projects = sa.table('projects', sa.column('color', sa.String()))
    for (value,) in connection.execute(sa.select(projects.c.color).distinct()).all():
        new = change(value)
        if new != value:
            connection.execute(projects.update().where(projects.c.color == value).values(color=new))


def upgrade() -> None:
    _recolour(_code)


def downgrade() -> None:
    _recolour(_name)
