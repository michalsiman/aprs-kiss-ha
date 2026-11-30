"""You seem to be driving, with the tracker off: the phone app offers to switch it on.

From the GPS fixes: a speed of DRIVE_KMH or more for DRIVE_SECONDS, or (a phone that gives no speed)
DRIVE_METRES covered within DRIVE_WINDOW. A walk across the room or a jumpy fix does not count.
After asking, not again for SNOOZE_SECONDS (an hour), stops on the way or not. "Not today" is kept by the app.
"""

from __future__ import annotations

from collections import deque

from .tracker import distance_m

DRIVE_KMH = 10.0
DRIVE_SECONDS = 60
DRIVE_METRES = 400
DRIVE_WINDOW = 180
STANDING_KMH = 3.0
SNOOZE_SECONDS = 3600


class DriveDetector:
    def __init__(self, asked_at: float | None = None) -> None:
        self.moving_since: float | None = None
        self.asked_at = asked_at  # the last question, also from an earlier detector (tracker switched on and off)
        self.points: deque[tuple[float, float, float]] = deque()

    def update(self, now: float, lat: float, lon: float, speed_kmh: float | None) -> bool:
        """A new fix; True when it is time to ask."""
        self.points.append((now, lat, lon))
        while self.points and now - self.points[0][0] > DRIVE_WINDOW:
            self.points.popleft()
        first = self.points[0]
        covered = distance_m(first[1], first[2], lat, lon) if len(self.points) > 1 else 0.0
        fast = speed_kmh is not None and speed_kmh >= DRIVE_KMH
        standing = (speed_kmh is not None and speed_kmh < STANDING_KMH) or (speed_kmh is None and covered < 50
                                                                           and now - first[0] >= 60)
        if fast or covered >= DRIVE_METRES:
            if self.moving_since is None:
                self.moving_since = now
        elif standing:
            self.moving_since = None
        if self.asked_at is not None and now - self.asked_at < SNOOZE_SECONDS:
            return False
        driving = (self.moving_since is not None and now - self.moving_since >= DRIVE_SECONDS) or covered >= DRIVE_METRES
        if driving:
            self.asked_at = now
            return True
        return False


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
