"""You seem to be driving, with the tracker off: the phone app offers to switch it on.

A phone lying at home is not a still GPS: indoors its position comes from Wi-Fi and masts, hundreds of metres off,
it jumps when the phone is picked up, and a single fix may claim a speed. So driving is only a journey made of
several fixes: DRIVE_METRES (FAST_METRES when the GPS itself gives DRIVE_KMH or more for DRIVE_SECONDS) within
DRIVE_WINDOW, beyond the error of its fixes and not covered in one jump.
After asking, not again for SNOOZE_SECONDS (an hour), stops on the way or not. "Not today" is kept by the app.
"""

from __future__ import annotations

from collections import deque
from typing import NamedTuple

from .tracker import distance_m

DRIVE_KMH = 10.0
DRIVE_SECONDS = 60
DRIVE_METRES = 400
FAST_METRES = 150
DRIVE_WINDOW = 180
DRIVE_FIXES = 4  # a journey is at least this many fixes
STEP_SECONDS = 10
STEP_METRES = 8.0  # …and most of them further on (a mast, Wi-Fi, then the GPS is two jumps, not a journey)
JUMP_PART = 0.7  # one step covering more of the way than this is a jump, not a journey
WORST_ACCURACY = 100.0  # metres: a fix less exact than this says nothing about moving
STANDING_KMH = 3.0
SNOOZE_SECONDS = 3600
STILL_SECONDS = 600  # a question put off (the app was in the background) is asked only this long after driving


class _Point(NamedTuple):
    time: float
    lat: float
    lon: float
    error: float
    speed: float | None


class DriveDetector:
    def __init__(self, asked_at: float | None = None) -> None:
        self.asked_at = asked_at  # the last question, also from an earlier detector (tracker switched on and off)
        self.drove_at: float | None = None  # the last fix that looked like driving
        self.points: deque[_Point] = deque()

    def update(self, now: float, lat: float, lon: float, speed_kmh: float | None,
               accuracy_m: float | None = None) -> bool:
        """A fix received at `now` (the same one again changes nothing); True when it is time to ask."""
        if self.points and now <= self.points[-1].time:
            return False
        if accuracy_m is not None and accuracy_m > WORST_ACCURACY:
            return False
        self.points.append(_Point(now, lat, lon, accuracy_m or 0.0, speed_kmh))
        while now - self.points[0].time > DRIVE_WINDOW:
            self.points.popleft()
        if not self._driving():
            return False
        self.drove_at = now
        if self.asked_at is not None and now - self.asked_at < SNOOZE_SECONDS:
            return False
        self.asked_at = now
        return True

    def _driving(self) -> bool:
        points = list(self.points)
        if len(points) < DRIVE_FIXES or points[-1].time - points[0].time < DRIVE_SECONDS:
            return False
        return self._journey(points, DRIVE_METRES) or self._journey(self._fast(points), FAST_METRES)

    @staticmethod
    def _fast(points: list[_Point]) -> list[_Point]:
        """The latest fixes from the first one at speed on, with no stop among them; [] when that is too short."""
        run: list[_Point] = []
        for p in points:
            if p.speed is None or p.speed < STANDING_KMH:
                run = []
            elif run or p.speed >= DRIVE_KMH:
                run.append(p)
        return run if run and run[-1].time - run[0].time >= DRIVE_SECONDS else []

    @staticmethod
    def _journey(points: list[_Point], metres: float) -> bool:
        if len(points) < DRIVE_FIXES:
            return False
        first, last = points[0], points[-1]
        covered = distance_m(first.lat, first.lon, last.lat, last.lon)
        if covered < metres + first.error + last.error:
            return False
        apart = [first]  # some phones report every second: compare fixes a while apart
        for p in points[1:]:
            if p.time - apart[-1].time >= STEP_SECONDS:
                apart.append(p)
        steps = [distance_m(a.lat, a.lon, b.lat, b.lon) for a, b in zip(apart, apart[1:])]
        return max(steps, default=covered) <= JUMP_PART * covered and sum(step >= STEP_METRES for step in steps) >= DRIVE_FIXES - 1

    def still_driving(self, now: float) -> bool:
        """Driving a moment ago: a question put off till the app is opened still makes sense."""
        return self.drove_at is not None and now - self.drove_at <= STILL_SECONDS


# ─── the other way: the tracker on, standing for long – offer to switch it off ─────

STAND_SECONDS = 90 * 60  # standing this long with the tracker on: ask
STAND_METRES = 200  # this far from the middle of the stop still counts as standing (a GPS wanders 100 m and more)
LEAVE_SECONDS = 60  # gone on only when this long outside: one wild fix does not end the stop


class StandDetector:
    """You have stood still for STAND_SECONDS with the tracker on: the app offers to switch it off.

    By the distance from the middle of the stop (the average of its fixes, so a wild first fix does not stay its
    centre), not by the GPS's speed (it jumps about while standing). The stop ends when the fixes stay further than
    STAND_METRES for LEAVE_SECONDS. Asked once a stop: after "keep it on" not again until you have moved on and
    stopped again for as long."""

    def __init__(self) -> None:
        self.centre: tuple[float, float] | None = None  # the middle of this stop
        self.count = 0  # its fixes, for the average
        self.since: float | None = None
        self.away_since: float | None = None  # outside the stop since
        self.asked = False  # already asked during this stop

    def _start(self, now: float, lat: float, lon: float) -> None:
        self.centre, self.count, self.since, self.away_since, self.asked = (lat, lon), 1, now, None, False

    def update(self, now: float, lat: float, lon: float) -> bool:
        """A new fix; True when it is time to ask."""
        if self.centre is None:
            self._start(now, lat, lon)
            return False
        if distance_m(*self.centre, lat, lon) > STAND_METRES:
            if self.away_since is None:
                self.away_since = now
            if now - self.away_since >= LEAVE_SECONDS:
                self._start(now, lat, lon)  # gone on: a new stop begins here
            return False
        self.away_since = None
        n = min(self.count, 500)  # the average of the recent fixes, about
        self.centre = ((self.centre[0] * n + lat) / (n + 1), (self.centre[1] * n + lon) / (n + 1))
        self.count += 1
        if self.asked or now - self.since < STAND_SECONDS:
            return False
        self.asked = True
        return True

    def standing_for(self, now: float) -> float:
        return now - self.since if self.since is not None else 0.0
