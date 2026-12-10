"""Dead reckoning: where a moving station likely is now, from its last position, course and speed.

Drawn the way Xastir draws it: a dotted line from the last position to a faded symbol where the station would be,
and an arc through that point, centred on the last position, that widens as time goes (90° every 5 minutes, half
on each side of the course) – the further from the last known point, the less sure the guess. After DR_SECONDS
without a new position nothing is drawn.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .maptags import MOVING_KMH

DR_SECONDS = 10 * 60  # how long after the last position the estimate is shown (one day: a setting)
ARC_DEG_PER_SECOND = 90 / (5 * 60)  # as in Xastir: a quarter circle every 5 minutes
ARC_STEP_DEG = 3.0  # the arc as a line: a point every 3°
EARTH_KM = 6371.0


@dataclass(frozen=True)
class Estimate:
    start: tuple[float, float]  # the last position heard
    end: tuple[float, float]  # where the station would be now
    km: float  # how far from the last position
    course: float  # degrees from north
    span: float  # how wide the arc of uncertainty is, degrees (up to 360)
    age: float  # seconds since the last position

    def arc(self) -> list[tuple[float, float]]:
        """The arc of uncertainty: through the estimate, centred on the last position, span/2 each side."""
        if self.span <= 0 or self.km <= 0:
            return []
        half = self.span / 2
        steps = max(2, math.ceil(self.span / ARC_STEP_DEG))
        return [destination(*self.start, self.course - half + self.span * i / steps, self.km) for i in range(steps + 1)]


def fix(packet: dict[str, Any], now: float) -> list[float] | None:
    """What a position report gives dead reckoning: [time, latitude, longitude, km/h, course], or None when it
    cannot be used – standing, no course (APRS 0 is unknown, 360 north), an ambiguous position, a weather
    report (its course and speed are the wind)."""
    lat, lon = packet.get("latitude"), packet.get("longitude")
    speed, course = packet.get("speed"), packet.get("course")
    if lat is None or lon is None or packet.get("weather") or packet.get("posambiguity"):
        return None
    if not isinstance(speed, (int, float)) or not isinstance(course, (int, float)):
        return None
    if speed < MOVING_KMH or not 0 < course <= 360:
        return None
    return [now, float(lat), float(lon), float(speed), float(course) % 360]


def estimate(entry: dict[str, Any], now: float, limit: float = DR_SECONDS) -> Estimate | None:
    """The estimate for a station heard (its "dr", see fix()), or None: none, too old, or in the future."""
    dr = entry.get("dr")
    if not isinstance(dr, (list, tuple)) or len(dr) < 5:
        return None
    t, lat, lon, speed, course = (float(x) for x in dr[:5])
    age = now - t
    if not 0 <= age <= limit:
        return None
    km = speed * age / 3600
    return Estimate((lat, lon), destination(lat, lon, course, km), km, course,
                    min(360.0, age * ARC_DEG_PER_SECOND), age)


def destination(lat: float, lon: float, bearing: float, km: float) -> tuple[float, float]:
    """The point km away on a great circle, starting at bearing degrees from north."""
    if km <= 0:
        return lat, lon
    d = km / EARTH_KM
    b = math.radians(bearing)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180
