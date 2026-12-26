"""The tracker: our position sent again and again while it runs, from the GPS.

Two ways to decide when:

- a fixed interval (every N minutes);
- smart beaconing ("SmartBeaconing", HamHUD; the same in APRSdroid, Yaesu/Kenwood radios and the
  LoRa APRS trackers): standing still, once in a long while; moving, more often the faster you go,
  between a slow and a fast rate; and at once when you turn a corner ("corner pegging"), so the track
  on the map follows the road.

Speeds are km/h, times seconds, angles degrees. The profiles are the usual ones of the LoRa APRS
trackers (walking, bike, car) and stay as they are; the user may add travel types of their own.

Stored in Config.tracker_types as JSON, {id: values}, the ids "own1", "own2" … (none: an empty string): the
values, a name and `base`, the one of PROFILES it comes from – what the profiles using it fall back to when it is
removed. An older version of the app uses "car" for a type it does not know.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import count
from typing import Any

MODES = ("fixed", "smart")
FIXED_MINUTES = (1, 2, 3, 5, 10, 15, 30)
STILL_MINUTES = (10, 15, 20, 30, 60)


@dataclass(frozen=True)
class Profile:
    slow_speed: float  # below it we are standing (walking about counts as standing for a car)
    slow_rate: float  # moving slowly: at least this often
    fast_speed: float  # at and above it: the fast rate
    fast_rate: float
    turn_min: float  # corner pegging: the smallest turn that counts…
    turn_slope: float  # …plus this divided by the speed (a slow turn needs more angle)
    turn_time: float  # and not more often than this
    name: str = ""  # the user's own types only…
    base: str = ""  # …and which of PROFILES each comes from


PROFILES = {
    "walk": Profile(slow_speed=2, slow_rate=300, fast_speed=10, fast_rate=120, turn_min=25, turn_slope=80, turn_time=30),
    "bike": Profile(slow_speed=4, slow_rate=240, fast_speed=40, fast_rate=60, turn_min=12, turn_slope=60, turn_time=20),
    "car": Profile(slow_speed=8, slow_rate=180, fast_speed=90, fast_rate=60, turn_min=10, turn_slope=80, turn_time=15),
}

# The values that can be set, each from–to. The shortest times are the shortest of PROFILES (a minute between
# positions, as the fixed interval's; 15 s between turns of 10 degrees or more), so that no setting can send
# more often than the app always could.
LIMITS = {"slow_speed": (1, 200), "fast_speed": (2, 1000), "slow_rate": (60, 7200), "fast_rate": (60, 7200),
          "turn_min": (10, 120), "turn_slope": (0, 1000), "turn_time": (15, 600)}
SPEEDS = ("slow_speed", "fast_speed", "turn_slope")  # shown in the user's units (the slope: degrees × speed)
TYPE_NAME_MAX = 30


def problem(p: Profile) -> tuple[str, str] | None:
    """What is wrong with these values: (which one, "range" / "speeds" / "rates"), or None."""
    for key, (low, high) in LIMITS.items():
        if not low <= getattr(p, key) <= high:
            return key, "range"
    if p.fast_speed <= p.slow_speed:
        return "fast_speed", "speeds"
    if p.fast_rate > p.slow_rate:
        return "fast_rate", "rates"
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return value


def _safe(raw: dict[str, Any], default: Profile) -> Profile:
    """Stored values made usable: each within its limits, no two against each other."""
    values = {}
    for key, (low, high) in LIMITS.items():
        value = _number(raw.get(key))
        values[key] = getattr(default, key) if value is None else min(high, max(low, value))
    if values["fast_speed"] <= values["slow_speed"]:
        values["slow_speed"], values["fast_speed"] = default.slow_speed, default.fast_speed
    values["slow_rate"] = max(values["slow_rate"], values["fast_rate"])  # rather less often than more
    return replace(default, **values)


def load_types(text: str) -> dict[str, Profile]:
    """The travel types: walk, bike and car, then the user's own. Never fails: what cannot be read is left out or
    as in the type it comes from."""
    return dict(_load_types(text or ""))


def _raw_types(text: str) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(text) if text else {}
    except ValueError:
        raw = {}
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


@lru_cache(maxsize=8)  # the tracker asks every 2 seconds
def _load_types(text: str) -> dict[str, Profile]:
    out = dict(PROFILES)
    for key, values in _raw_types(text).items():
        if re.fullmatch(r"own[1-9]\d{0,5}", key):
            name = values.get("name")
            name = name.strip()[:TYPE_NAME_MAX].strip() if isinstance(name, str) else ""
            base = values.get("base")
            base = base if isinstance(base, str) and base in PROFILES else "car"
            out[key] = replace(_safe(values, PROFILES[base]), name=name or key, base=base)
    return out


def dump_types(types: dict[str, Profile]) -> str:
    """As stored: the user's own ones ("" without any)."""
    out: dict[str, dict[str, Any]] = {}
    for key, p in types.items():
        if key not in PROFILES:
            values = {"name": p.name, "base": p.base, **{k: getattr(p, k) for k in LIMITS}}
            out[key] = {k: int(v) if isinstance(v, float) and v.is_integer() else v for k, v in values.items()}
    return json.dumps(out, ensure_ascii=False) if out else ""


def free_id(taken: Iterable[str]) -> str:
    """An id for one more own type."""
    taken = set(taken)
    return next(key for n in count(1) if (key := f"own{n}") not in taken)


def free_name(name: str, taken: Iterable[str], start: int = 1) -> str:
    """This name, or with a number when another type has it ("By car 2"); start=2: always with a number."""
    taken = {t.casefold() for t in taken}
    for n in count(start):
        end = f" {n}" if n > 1 else ""
        new = name[:TYPE_NAME_MAX - len(end)].rstrip() + end
        if new.casefold() not in taken:
            return new
    raise AssertionError  # count never ends


def _turn(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, a)))


@dataclass
class Tracker:
    mode: str = "fixed"
    fixed_minutes: float = 2
    profile: str = "car"
    still_minutes: float = 60
    types: dict[str, Profile] = field(default_factory=lambda: PROFILES)  # with the user's own (load_types)
    last_time: float | None = None  # when our position went out
    last_course: float | None = None
    last_position: tuple[float, float] | None = None

    @property
    def travel(self) -> Profile:
        """The values in use."""
        return self.types.get(self.profile) or self.types["car"]

    def rate(self, speed: float | None) -> float:
        """Seconds between beacons at this speed (no corner)."""
        if self.mode != "smart":
            return max(1.0, self.fixed_minutes) * 60
        p = self.travel
        if not speed or speed < p.slow_speed:
            return max(p.slow_rate, self.still_minutes * 60)  # standing still
        if speed >= p.fast_speed:
            return p.fast_rate
        return min(p.slow_rate, p.fast_rate * p.fast_speed / speed)

    def why(self, now: float, speed: float | None, course: float | None,
            position: tuple[float, float] | None = None) -> str | None:
        """Why to send now ("start", "time", "turn", "moved"), or None to wait."""
        if self.last_time is None:
            return "start"
        since = now - self.last_time
        if self.mode == "smart":
            p = self.travel
            moving = bool(speed and speed >= p.slow_speed)
            if moving and course is not None and self.last_course is not None and since >= p.turn_time:
                if _turn(course, self.last_course) > p.turn_min + p.turn_slope / speed:
                    return "turn"
            if (not moving and position and self.last_position and since >= p.slow_rate
                    and distance_m(*position, *self.last_position) > 500):
                return "moved"  # it said "standing" but we are far from the last report (no speed from the GPS)
        if since >= self.rate(speed):
            return "time"
        return None

    def sent(self, now: float, course: float | None, position: tuple[float, float] | None) -> None:
        self.last_time, self.last_course, self.last_position = now, course, position

    def next_in(self, now: float, speed: float | None) -> float:
        if self.last_time is None:
            return 0.0
        return max(0.0, self.rate(speed) - (now - self.last_time))


def course_speed(course: float | None, speed_kmh: float | None) -> str:
    """APRS course/speed data extension "CSE/SPD" (degrees, knots), or "" when standing."""
    if speed_kmh is None or speed_kmh < 1 or course is None:
        return ""
    cse = round(course) % 360 or 360  # 000 means "unknown", north is 360
    return f"{cse:03d}/{min(999, round(speed_kmh / 1.852)):03d}"
