# SPDX-License-Identifier: AGPL-3.0-or-later
"""The colour of a project: any RGB colour, stored as #rrggbb (lowercase), and a colour of its own
for a new team project.

What a colour may be is decided here (normalize: #rgb or #rrggbb in any case); flowyard.projects
refuses anything else at the field "color". A new project is offered the colour whose hue lies in
the middle of the largest gap between the hues of the team projects one sees (suggest), with the
same lightness and chroma every time, so twelve projects made one after another still differ by
more than 20 degrees and nobody has to pick to get a colour that does not repeat. The hue is that
of OKLCH (Oklab in polar form, Björn Ottosson's published conversion, as in CSS Color 4): equal
steps of it look equally far apart, whereas HSL gives the greens a third of its circle, so its
steps there look alike. How a colour is drawn in each theme (lighter or darker for contrast, the
tile tinted toward the panel) is the web layer's: flowyard.web.project_colors."""
from __future__ import annotations

import math
import re
from collections.abc import Iterable

from .models.projects import PERSONAL_COLOR

# The colour of every personal project (and the default of the column): the muted grey of the
# dark theme.
PERSONAL = PERSONAL_COLOR
HEX = re.compile(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", re.ASCII | re.IGNORECASE)
# Below this OKLCH chroma a colour is a grey (the personal projects' one has 0.02): its hue is
# noise, so it keeps nothing apart.
MIN_CHROMA = 0.03
# The hue of the first suggestion (a blue), when no team project has a colour with a hue yet.
FIRST_HUE = 250.0
# The suggestions' OKLCH lightness and chroma, those of the named colours of before (#7db2ff is
# 0.76 and 0.12): a clear colour that the dark theme shows as it is and the light theme darkens
# (flowyard.web.project_colors). Where the screen cannot show a hue that strongly, less chroma.
SUGGESTED_LIGHTNESS = 0.76
SUGGESTED_CHROMA = 0.12
# Halvings of the chroma while looking for the strongest one the screen can show.
CHROMA_STEPS = 16


def normalize(value: str) -> str | None:
    """The colour as stored (#rrggbb, lowercase) for "#rgb" or "#rrggbb" in any case and with
    spaces around it; None for anything else."""
    value = value.strip()
    if not HEX.fullmatch(value):
        return None
    digits = value[1:].lower()
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    return f"#{digits}"


def channels(color: str) -> tuple[float, float, float]:
    """Red, green and blue of a stored colour (#rrggbb), each 0-1."""
    return tuple(int(color[index:index + 2], 16) / 255 for index in (1, 3, 5))  # type: ignore[return-value]


def from_channels(red: float, green: float, blue: float) -> str:
    """#rrggbb of three channels 0-1 (rounded to the nearest step, clamped)."""
    return "#" + "".join(f"{round(min(1.0, max(0.0, value)) * 255):02x}" for value in (red, green, blue))


def _linear(value: float) -> float:
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _encoded(value: float) -> float:
    return value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055


def oklch(color: str) -> tuple[float, float, float]:
    """Lightness (0-1), chroma and hue (degrees) of a stored colour in OKLCH."""
    red, green, blue = (_linear(value) for value in channels(color))
    long, middle, short = (math.cbrt(value) for value in (
        0.4122214708 * red + 0.5363325363 * green + 0.0514459929 * blue,
        0.2119034982 * red + 0.6806995451 * green + 0.1073969566 * blue,
        0.0883024619 * red + 0.2817188376 * green + 0.6299787005 * blue))
    lightness = 0.2104542553 * long + 0.7936177850 * middle - 0.0040720468 * short
    a = 1.9779984951 * long - 2.4285922050 * middle + 0.4505937099 * short
    b = 0.0259040371 * long + 0.7827717662 * middle - 0.8086757660 * short
    return lightness, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360


def _linear_channels(lightness: float, chroma: float, hue_degrees: float) -> tuple[float, float, float]:
    """The linear red, green and blue of an OKLCH colour (outside 0-1 where the screen cannot show it)."""
    a, b = chroma * math.cos(math.radians(hue_degrees)), chroma * math.sin(math.radians(hue_degrees))
    long, middle, short = (value ** 3 for value in (lightness + 0.3963377774 * a + 0.2158037573 * b,
                                                    lightness - 0.1055613458 * a - 0.0638541728 * b,
                                                    lightness - 0.0894841775 * a - 1.2914855480 * b))
    return (4.0767416621 * long - 3.3077115913 * middle + 0.2309699292 * short,
            -1.2684380046 * long + 2.6097574011 * middle - 0.3413193965 * short,
            -0.0041960863 * long - 0.7034186147 * middle + 1.7076147010 * short)


def from_oklch(lightness: float, chroma: float, hue_degrees: float) -> str:
    """#rrggbb of an OKLCH colour, with as much of `chroma` as the screen can show at that
    lightness and hue."""
    def shown(value: float) -> bool:
        return all(-1e-6 <= channel <= 1 + 1e-6 for channel in _linear_channels(lightness, value, hue_degrees))

    if not shown(chroma):
        low, high = 0.0, chroma
        for _ in range(CHROMA_STEPS):
            middle = (low + high) / 2
            low, high = (middle, high) if shown(middle) else (low, middle)
        chroma = low
    return from_channels(*(_encoded(min(1.0, max(0.0, channel)))
                           for channel in _linear_channels(lightness, chroma, hue_degrees)))


def hue(color: str) -> float | None:
    """The OKLCH hue of a stored colour in degrees (0-360); None for a grey (see MIN_CHROMA)."""
    _lightness, chroma, found = oklch(color)
    return None if chroma < MIN_CHROMA else found


def next_hue(hues: Iterable[float]) -> float:
    """The hue in the middle of the largest gap between `hues` on the colour circle (equal gaps:
    the first going round from 0); FIRST_HUE without any."""
    taken = sorted(value % 360 for value in hues)
    if not taken:
        return FIRST_HUE
    best_start, best_gap = taken[-1], taken[0] + 360 - taken[-1]
    for start, end in zip(taken, taken[1:]):
        if end - start > best_gap or (end - start == best_gap and start < best_start):
            best_start, best_gap = start, end - start
    return (best_start + best_gap / 2) % 360


def suggest(colors: Iterable[str]) -> str:
    """A colour (#rrggbb) whose hue keeps as far as it can from the hues of `colors` (stored
    colours; greys and anything that is no colour are left out)."""
    hues = [found for color in colors if (stored := normalize(color)) and (found := hue(stored)) is not None]
    return from_oklch(SUGGESTED_LIGHTNESS, SUGGESTED_CHROMA, next_hue(hues))
