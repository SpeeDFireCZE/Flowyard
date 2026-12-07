# SPDX-License-Identifier: AGPL-3.0-or-later
"""The review of the GUI, 4. 12.: every step has an icon of its own in the editor (frontend/src/canvas/stepIcons.js),
so a new step gets one too."""
from __future__ import annotations

import re
from pathlib import Path

from flowyard import nodes

ICONS = Path(__file__).resolve().parents[1] / "frontend" / "src" / "canvas" / "stepIcons.js"


def test_every_step_has_an_icon_of_its_own():
    text = ICONS.read_text()
    block = text[text.index("STEP_ICONS = {"):text.index("};", text.index("STEP_ICONS = {"))]
    listed = set(re.findall(r"^\s*(\w+):", block, flags=re.M))
    assert set(nodes.REGISTRY) - listed == set()
