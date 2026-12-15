"""What a station's tag on the map says under its callsign, as the user chose (Settings › Appearance › Station tags): speed and
direction, altitude, weather, how long ago it was heard; and which way a moving station goes (the arrow at its
symbol). Only what the station itself sent is shown."""

from __future__ import annotations

from . import units

FIELDS = ("speed", "altitude", "weather", "age")  # in the order the tag shows them
DEFAULT = "weather"  # as before: a weather station's temperature
ARROWS = "↑↗→↘↓↙←↖"
MOVING_KMH = 3.0  # slower: standing (a GPS drifts a little)
MOVING_SECONDS = 30 * 60  # older: no longer known to move


def chosen(text: str | None) -> set[str]:
    return {f for f in (text or "").replace(" ", "").split(",") if f in FIELDS}


def joined(fields: set[str]) -> str:
    return ",".join(f for f in FIELDS if f in fields)


def course_of(entry: dict, now: float) -> float | None:
    """Where a station heard moving lately goes (degrees from north), or None: standing, no course (APRS 0 means
    unknown, 360 is north) or heard long ago."""
    speed, course = entry.get("speed"), entry.get("course")
    if not isinstance(speed, (int, float)) or not isinstance(course, (int, float)):
        return None
    if speed < MOVING_KMH or not 0 < course <= 360 or now - entry.get("last_heard", 0) > MOVING_SECONDS:
        return None
    return float(course) % 360


def arrow(course: float) -> str:
    return ARROWS[round(course / 45) % 8]


def age_text(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // 1440} d"


def line(entry: dict, fields: set[str], now: float) -> str | None:
    """The tag's second line: the chosen things the station sent, "45 km/h ↗ · 350 m · 4.8 °C · 12 min"."""
    u = units.current
    bits = []
    if "speed" in fields:
        course = course_of(entry, now)
        if course is not None:
            bits.append(f"{u.speed(entry['speed'])} {arrow(course)}")
    if "altitude" in fields and isinstance(entry.get("altitude"), (int, float)):
        bits.append(u.length(entry["altitude"]))
    if "weather" in fields:
        wx = entry.get("weather")
        temp = wx.get("temperature") if isinstance(wx, dict) else None
        if isinstance(temp, (int, float)):
            bits.append(u.temperature_text(temp))
    if "age" in fields and entry.get("last_heard"):
        bits.append(age_text(now - entry["last_heard"]))
    return " · ".join(bits) or None
