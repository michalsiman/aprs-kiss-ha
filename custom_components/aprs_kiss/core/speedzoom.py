"""The map's zoom by our speed: while the tracker runs and the map follows us, closer in on foot, further out on
a motorway.

A few whole zoom levels, not a smooth curve: each change loads new map tiles and draws the markers again, and
tiles are sharp only at whole levels. A level changes only when the speed is clearly past its edge (EDGE_MARGIN)
and stays there for a while, longer for zooming in than out, so GPS noise and a bend do nothing. Standing still
(a traffic light) keeps the zoom, until we have stood for STILL_SECONDS.
"""

from __future__ import annotations

from .gps import GpsFix
from .tracker import distance_m

# About as close as car navigation apps: a screen shows roughly a minute of road ahead (OsmAnd, Organic Maps)
EDGES_KMH = (30.0, 60.0, 100.0)  # on foot, by bike, slowly | in a town | on a road | on a motorway
ZOOMS = (17.0, 16.0, 15.0, 14.0)
START_ZOOM = 15.0  # no speed known yet
EDGE_MARGIN = 0.1  # this much (a tenth) past an edge before the level may change
OUT_SECONDS = 6.0  # faster for this long: further out
IN_SECONDS = 20.0  # slower for this long: closer in
STILL_KMH = 3.0  # slower is standing: a GPS standing still shows a little speed too
STILL_SECONDS = 120.0  # standing this long: not a traffic light, closest in
STILL_METERS = 100.0  # moved further than this with no speed known: not standing, we just do not know
SPEED_MAX_AGE = 12.0  # an older fix says nothing about the speed now (phones send none while standing)
GAP_SECONDS = 30.0  # not asked for this long (the app was off screen): the speed's level at once


def speed_now(fix: GpsFix, now: float) -> float | None:
    """The fix's speed (km/h) while it is fresh; None: standing, or not known (phones do not tell which)."""
    return fix.speed_kmh if now - fix.time <= SPEED_MAX_AGE else None


def level(speed_kmh: float, current: int | None = None) -> int:
    """The index into ZOOMS for a speed; from the current one only when clearly past its edge."""
    margin = 0.0 if current is None else EDGE_MARGIN
    at = 0 if current is None else current
    while at < len(EDGES_KMH) and speed_kmh > EDGES_KMH[at] * (1 + margin):
        at += 1
    while at > 0 and speed_kmh < EDGES_KMH[at - 1] * (1 - margin):
        at -= 1
    return at


class SpeedZoom:
    """Asked about once a second with the speed and the place, answers with the zoom to use."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._level: int | None = None
        self._asked: float | None = None
        self._changing: tuple[int, float] | None = None  # -1 closer or 1 further out, and since when
        self._still: tuple[float, float, float] | None = None  # standing since when, and where

    @property
    def zoom(self) -> float:
        return START_ZOOM if self._level is None else ZOOMS[self._level]

    def update(self, now: float, speed_kmh: float | None, lat: float, lon: float) -> float:
        """now: any clock in seconds that only goes forward."""
        if self._asked is not None and now - self._asked > GAP_SECONDS:
            self._changing = self._still = None
            fresh = True
        else:
            fresh = self._level is None
        self._asked = now
        if speed_kmh is None or speed_kmh < STILL_KMH:
            self._changing = None
            if self._still is None or distance_m(*self._still[1:], lat, lon) > STILL_METERS:
                self._still = (now, lat, lon)
            elif now - self._still[0] >= STILL_SECONDS:
                self._level = 0
            return self.zoom
        self._still = None
        if fresh:
            self._level = level(speed_kmh)
            return self.zoom
        wanted = level(speed_kmh, self._level)
        if wanted == self._level:
            self._changing = None
            return self.zoom
        way = 1 if wanted > self._level else -1
        if self._changing is None or self._changing[0] != way:
            self._changing = (way, now)
        elif now - self._changing[1] >= (OUT_SECONDS if way > 0 else IN_SECONDS):
            self._level, self._changing = wanted, None
        return self.zoom
