"""Received positions sent on purpose less exact (position ambiguity, APRS12c ch. 6): how large the circle is that says
"somewhere here", and where it is drawn when several stations send the same rounded-off position."""

from __future__ import annotations

import math
import zlib

# level (digits left out) -> the circle's radius: 0.1, 1, 10 or 60 nautical miles
RADIUS_M = {1: 185.2, 2: 1852.0, 3: 18520.0, 4: 111120.0}
# several at one place: each circle this part of its radius away from it at most. The position is the middle of the
# square the station is in, whose corners are 0.71 of the radius away: the circle still holds the whole square.
SHIFT = 0.25


def radius_m(level) -> float:
    """The circle's radius in metres; 0 for an exact position (or a level that does not exist)."""
    return RADIUS_M.get(level, 0.0) if isinstance(level, int) else 0.0


def radius_px(level, lat: float, zoom: float) -> float:
    """The radius on the map at this zoom, in pixels."""
    return radius_m(level) * 256 * 2 ** zoom / (40075016.7 * max(0.01, math.cos(math.radians(lat))))


def shifted(call: str, lat: float, lon: float, level) -> tuple[float, float]:
    """The middle of this station's circle when others have theirs at the same place: a little to one side, always the
    same one for the same callsign, so that every circle can be seen."""
    seed = zlib.crc32(call.encode("utf-8", "replace"))
    angle = math.radians(seed % 360)
    off = radius_m(level) * SHIFT * (0.4 + 0.6 * (seed // 360 % 100) / 99) / 111320  # degrees north
    return (max(-90.0, min(90.0, lat + off * math.cos(angle))),
            lon + off * math.sin(angle) / max(0.05, math.cos(math.radians(lat))))
