# SPDX-License-Identifier: AGPL-3.0-or-later
"""The bar chart of insights (design of runs, B8), drawn on the server as SVG: no JavaScript, and the
colours come from classes in the style sheets (CSP style-src 'self').

One bar a bucket (an hour or a day), from the baseline up: the successful production runs, then the
failed ones. They wear the app's states (--ok, --danger): both pass the contrast against both
surfaces, but their separation for a red-green colour blindness is in the 6-8 floor band, so the
failed part is hatched as well, the two parts have a 2 px gap, a legend names them, and the numbers
are a table under the chart too. Bars at most 24 px wide with a 4 px rounded top; every bucket has a
hit area of the whole height with a native SVG tooltip.

Adapted from the prototype (spike/flowyard_spike/web/chart.py, same author): the geometry; the
series, the time zone of the labels and the hatching are new."""
from __future__ import annotations

import math
from typing import Any
from zoneinfo import ZoneInfo

from .. import i18n
from ..i18n_keys import N_
from ..insights import Bucket

WIDTH = 960
HEIGHT = 260
LEFT, RIGHT, TOP, BOTTOM = 46, 12, 14, 34
MAX_BAR = 24.0
GAP = 2.0
RADIUS = 4.0
MAX_LABELS = 8
SERIES = (("succeeded", "bar-ok", N_("Succeeded#count")), ("failed", "bar-failed", N_("Failed#count")))
TOOLTIP = N_("{when}: succeeded {succeeded}, failed {failed}")


def nice_ceiling(value: float) -> int:
    """The smallest 1/2/5 x 10^n that is >= value (at least 1)."""
    if value <= 1:
        return 1
    exponent = math.floor(math.log10(value))
    for step in (1, 2, 5, 10):
        candidate = step * 10 ** exponent
        if candidate >= value:
            return int(candidate)
    return int(10 ** (exponent + 1))


def tick_step(y_max: int) -> int:
    """The smallest 1/2/5 x 10^n step that gives at most five intervals up to y_max."""
    exponent = 0
    while True:
        for base in (1, 2, 5):
            step = base * 10 ** exponent
            if y_max / step <= 5:
                return step
        exponent += 1


def when(bucket: Bucket, kind: str, zone: ZoneInfo) -> str:
    """The bucket as the table and the tooltip name it, in the zone."""
    if kind == "day":
        return f"{bucket.day:%Y-%m-%d}"
    return f"{bucket.start.astimezone(zone):%Y-%m-%d %H:%M}"


def _label(bucket: Bucket, kind: str, zone: ZoneInfo, before: Bucket | None) -> str:
    """The first label and the first one of a new year (days) or day (hours) say it in full
    (review of plan 14, M6): labels skip buckets, so a change may fall between two of them."""
    if kind == "day":
        new_year = before is None or before.day.year != bucket.day.year
        return f"{bucket.day:%Y-%m-%d}" if new_year else f"{bucket.day:%m-%d}"
    local = bucket.start.astimezone(zone)
    new_day = before is None or before.start.astimezone(zone).date() != local.date()
    return f"{local:%m-%d %H:%M}" if new_day else f"{local:%H:%M}"


def _top_rounded_path(x: float, y: float, w: float, h: float) -> str:
    r = min(RADIUS, w / 2, h)
    return (f"M{x:.2f},{y + h:.2f} V{y + r:.2f} Q{x:.2f},{y:.2f} {x + r:.2f},{y:.2f} "
            f"H{x + w - r:.2f} Q{x + w:.2f},{y:.2f} {x + w:.2f},{y + r:.2f} V{y + h:.2f} Z")


def bar_chart(buckets: list[Bucket], kind: str, zone: ZoneInfo) -> dict[str, Any]:
    """What templates/insights.html draws: the bars with their parts and tooltips, the axis' ticks,
    the labels under it, the legend's series."""
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    baseline = TOP + plot_h
    count = max(1, len(buckets))
    slot = plot_w / count
    bar_w = min(MAX_BAR, max(1.0, slot * 0.7 if slot > 4 else slot - 0.5))
    peak = max((bucket.succeeded + bucket.failed for bucket in buckets), default=0)
    y_max = nice_ceiling(peak)
    scale = plot_h / y_max
    bars = []
    for index, bucket in enumerate(buckets):
        slot_x = LEFT + index * slot
        x = slot_x + (slot - bar_w) / 2
        values = [(getattr(bucket, key), css) for key, css, _label_ in SERIES if getattr(bucket, key)]
        parts, y = [], baseline
        for position, (value, css) in enumerate(values):
            top = y - value * scale
            bottom = y - (GAP if position and value * scale > GAP + 0.5 else 0)  # the gap under a part
            height = max(0.5, bottom - top)
            part = {"css": css, "x": round(x, 2), "y": round(top, 2), "w": round(bar_w, 2), "h": round(height, 2)}
            if position == len(values) - 1 and height > 1 and bar_w >= 3:
                part["path"] = _top_rounded_path(x, top, bar_w, height)
            parts.append(part)
            y = top
        bars.append({"slot_x": round(slot_x, 2), "slot_w": round(slot, 2), "parts": parts,
                     "title": i18n.translate_with(TOOLTIP, None, when=when(bucket, kind, zone),
                                                  succeeded=bucket.succeeded, failed=bucket.failed)})
    every = max(1, math.ceil(len(buckets) / MAX_LABELS))
    labels = [{"x": round(LEFT + index * slot + slot / 2, 2),
                "text": _label(bucket, kind, zone, buckets[index - every] if index else None)}
              for index, bucket in enumerate(buckets) if index % every == 0]
    return {"width": WIDTH, "height": HEIGHT, "left": LEFT, "right": WIDTH - RIGHT, "baseline": round(baseline, 2),
            "ticks": [{"value": tick, "y": round(baseline - tick * scale, 2)}
                      for tick in range(0, y_max + 1, tick_step(y_max))],
            "bars": bars, "labels": labels, "peak": peak,
            "series": [{"css": css, "label": label} for _key, css, label in SERIES]}
