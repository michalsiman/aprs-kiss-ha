"""Navigation inside the app: an arrow and a distance to a target, not a way along the roads.

A target is a place (a point on the map, a waypoint), a station (it moves: its last position each time) or a way
to follow (an imported route, or where a station went). For a place: how far, which way (from north, and turned to
where we go when we move), how long at our speed. For a way: how far off it we are, how much of it is left and which
way along it to go on. The Navigator says when we arrive, leave the way and come back to it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .tracker import distance_m

ARRIVE_METRES = 30  # this near a place: arrived
OFF_METRES = 50  # further than this from a way: off it…
BACK_METRES = 30  # …and back on it this near (between the two nothing changes: no flapping)
AHEAD_METRES = 60  # which way along a way: towards its point this far ahead of us
MOVING_KMH = 3.0  # slower: standing, the GPS's course means nothing
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Degrees from north, from the first point to the second."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360


def compass(degrees: float) -> str:
    return COMPASS[round(degrees / 45) % 8]


def turn(target_bearing: float, course: float) -> float:
    """Where the target is from where we go: -180…180 (0 ahead, 90 to the right)."""
    return (target_bearing - course + 180) % 360 - 180


def eta(metres: float, speed_kmh: float | None) -> float | None:
    """Seconds to go at this speed; None when standing."""
    if not speed_kmh or speed_kmh < MOVING_KMH:
        return None
    return metres / (speed_kmh / 3.6)


# ─── on a way ────────────────────────────────────────────────────────────

def _xy(lat0: float, lat: float, lon: float) -> tuple[float, float]:
    """Metres on a flat map around lat0 (good enough along a way of a few hundred kilometres)."""
    return math.radians(lon) * 6371000 * math.cos(math.radians(lat0)), math.radians(lat) * 6371000


@dataclass
class OnWay:
    off: float  # metres from the way
    done: float  # metres of the way behind the nearest point
    total: float  # its whole length
    at: tuple[float, float]  # the nearest point of the way
    ahead: tuple[float, float]  # a point some way further on: where to go on

    @property
    def left(self) -> float:
        return max(0.0, self.total - self.done)


class Way:
    """A line to follow, measured once (lengths of its pieces) for quick look-ups."""

    def __init__(self, points: list[tuple[float, float]]) -> None:
        self.points = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]
        self.cum = [0.0]
        for a, b in zip(self.points, self.points[1:]):
            self.cum.append(self.cum[-1] + distance_m(*a, *b))

    @property
    def total(self) -> float:
        return self.cum[-1]

    def locate(self, lat: float, lon: float) -> OnWay | None:
        pts = self.points
        if len(pts) < 2:
            return None
        hx, hy = _xy(lat, lat, lon)
        best = None
        for i, (a, b) in enumerate(zip(pts, pts[1:])):
            ax, ay = _xy(lat, *a)
            bx, by = _xy(lat, *b)
            dx, dy = bx - ax, by - ay
            seg = dx * dx + dy * dy
            t = 0.0 if seg == 0 else max(0.0, min(1.0, ((hx - ax) * dx + (hy - ay) * dy) / seg))
            px, py = ax + t * dx, ay + t * dy
            d = math.hypot(hx - px, hy - py)
            if best is None or d < best[0]:
                best = (d, i, t)
        d, i, t = best
        a, b = pts[i], pts[i + 1]
        at = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        done = self.cum[i] + (self.cum[i + 1] - self.cum[i]) * t
        return OnWay(off=d, done=done, total=self.total, at=at, ahead=self.point_at(done + AHEAD_METRES))

    def point_at(self, metres: float) -> tuple[float, float]:
        """The point this far along the way (its end past the end)."""
        if metres >= self.total:
            return self.points[-1]
        for i in range(1, len(self.cum)):
            if self.cum[i] >= metres:
                piece = self.cum[i] - self.cum[i - 1]
                t = 0.0 if piece == 0 else (metres - self.cum[i - 1]) / piece
                a, b = self.points[i - 1], self.points[i]
                return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        return self.points[-1]


# ─── the navigator: one target at a time ────────────────────────────────

@dataclass
class Status:
    metres: float  # to the place, or (on a way) what is left of it
    bearing: float  # which way to go (from north)
    turn: float | None  # …from where we go (None while standing)
    eta: float | None  # seconds at our speed
    off: float | None = None  # on a way: how far off it we are
    event: str = ""  # "arrived", "off" (left the way), "back" (on it again), "end" (the way's end reached)
    goal: tuple[float, float] | None = None  # the point the arrow points at


class Navigator:
    def __init__(self) -> None:
        self.arrived = False
        self.off_way = False
        self.ended = False

    def reset(self) -> None:
        self.arrived = self.off_way = self.ended = False

    def to_place(self, here: tuple[float, float], there: tuple[float, float], course: float | None,
                 speed_kmh: float | None) -> Status:
        metres = distance_m(*here, *there)
        b = bearing(*here, *there)
        moving = speed_kmh is not None and speed_kmh >= MOVING_KMH and course is not None
        status = Status(metres, b, turn(b, course) if moving else None, eta(metres, speed_kmh), goal=there)
        if metres <= ARRIVE_METRES and not self.arrived:
            self.arrived, status.event = True, "arrived"
        elif metres > ARRIVE_METRES * 3:
            self.arrived = False  # gone away again: the next arrival is told again
        return status

    def on_way(self, here: tuple[float, float], way: Way, course: float | None, speed_kmh: float | None) -> Status | None:
        where = way.locate(*here)
        if where is None:
            return None
        # off the way: towards its nearest point; on it: along it
        goal = where.at if where.off > OFF_METRES else where.ahead
        b = bearing(*here, *goal)
        moving = speed_kmh is not None and speed_kmh >= MOVING_KMH and course is not None
        left = where.left + (where.off if where.off > OFF_METRES else 0)
        status = Status(left, b, turn(b, course) if moving else None, eta(left, speed_kmh), off=where.off, goal=goal)
        if where.off > OFF_METRES and not self.off_way:
            self.off_way, status.event = True, "off"
        elif where.off <= BACK_METRES and self.off_way:
            self.off_way, status.event = False, "back"
        if where.left <= ARRIVE_METRES and where.off <= OFF_METRES and not self.ended:
            self.ended, status.event = True, "end"
        return status
