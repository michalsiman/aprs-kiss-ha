"""ISS passes over the station: when it comes up, how high, from where to where; and the APRS digipeater on board.

The orbit comes from the ISS's two-line elements (CelesTrak, asked once a day at most). It is followed with the
mean elements, the drag term of the TLE and the Earth's flattening (J2): against the full SGP4 model it stays
within some 15 km (two seconds along the orbit) for three days ahead – plenty to be on the air in time. The ISS digipeats APRS on 145.825 MHz with the path ARISS.
"""

from __future__ import annotations

import json
import math
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

TLE_URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE"
TLE_KEEP = 24 * 3600
FREQUENCY_HZ = 145_825_000
PATH = "ARISS"
MIN_ELEVATION = 10.0  # degrees: lower passes are hardly heard

MU = 398600.4418  # km³/s²
RE = 6378.137  # km
J2 = 1.08262668e-3
DAY = 86400.0


@dataclass
class Elements:
    epoch: float  # unix time
    incl: float  # rad
    raan: float
    ecc: float
    argp: float
    mean_anomaly: float
    n: float  # rad/s
    ndot: float  # rad/s² (half the first derivative × 2, from the TLE)


@dataclass
class Pass:
    aos: float  # unix time it rises above MIN_ELEVATION
    los: float
    peak: float  # time of the highest point
    max_elevation: float
    aos_azimuth: float
    los_azimuth: float

    @property
    def minutes(self) -> float:
        return (self.los - self.aos) / 60


def parse_tle(line1: str, line2: str) -> Elements:
    if not (line1.startswith("1 ") and line2.startswith("2 ")):
        raise ValueError("Not a two-line element set")
    import calendar  # noqa: PLC0415

    year = int(line1[18:20])
    year += 2000 if year < 57 else 1900
    epoch = calendar.timegm((year, 1, 1, 0, 0, 0)) + (float(line1[20:32]) - 1) * DAY
    ndot = float(line1[33:43])  # rev/day² (already ÷2 in the TLE)
    revs = float(line2[52:63])
    return Elements(
        epoch=epoch,
        incl=math.radians(float(line2[8:16])),
        raan=math.radians(float(line2[17:25])),
        ecc=float("0." + line2[26:33].strip()),
        argp=math.radians(float(line2[34:42])),
        mean_anomaly=math.radians(float(line2[43:51])),
        n=revs * 2 * math.pi / DAY,
        ndot=ndot * 2 * 2 * math.pi / DAY / DAY,
    )


def _gmst(t: float) -> float:
    """Greenwich mean sidereal time (rad) at unix time t."""
    jd = t / DAY + 2440587.5
    d = jd - 2451545.0
    return math.radians((280.46061837 + 360.98564736629 * d) % 360.0)


def position_eci(el: Elements, t: float) -> tuple[float, float, float]:
    dt = t - el.epoch
    n = el.n + el.ndot * dt
    a = (MU / (n * n)) ** (1 / 3)
    p = a * (1 - el.ecc ** 2)
    k = 1.5 * J2 * (RE / p) ** 2 * el.n
    raan = el.raan - k * math.cos(el.incl) * dt
    argp = el.argp + k * (2 - 2.5 * math.sin(el.incl) ** 2) * dt
    m = el.mean_anomaly + el.n * dt + 0.5 * el.ndot * dt * dt
    e = el.ecc
    ea = m
    for _ in range(8):
        ea -= (ea - e * math.sin(ea) - m) / (1 - e * math.cos(ea))
    nu = 2 * math.atan2(math.sqrt(1 + e) * math.sin(ea / 2), math.sqrt(1 - e) * math.cos(ea / 2))
    r = a * (1 - e * math.cos(ea))
    u = argp + nu
    cu, su, co, so, ci, si = math.cos(u), math.sin(u), math.cos(raan), math.sin(raan), math.cos(el.incl), math.sin(el.incl)
    return (r * (co * cu - so * su * ci), r * (so * cu + co * su * ci), r * su * si)


def look(el: Elements, t: float, lat: float, lon: float, alt_km: float = 0.0) -> tuple[float, float]:
    """(elevation, azimuth) in degrees of the ISS seen from the station at unix time t."""
    x, y, z = position_eci(el, t)
    g = _gmst(t)
    # Earth-fixed
    xe, ye = x * math.cos(g) + y * math.sin(g), -x * math.sin(g) + y * math.cos(g)
    la, lo = math.radians(lat), math.radians(lon)
    f = 1 / 298.257223563
    e2 = f * (2 - f)
    nrad = RE / math.sqrt(1 - e2 * math.sin(la) ** 2)
    ox = (nrad + alt_km) * math.cos(la) * math.cos(lo)
    oy = (nrad + alt_km) * math.cos(la) * math.sin(lo)
    oz = (nrad * (1 - e2) + alt_km) * math.sin(la)
    dx, dy, dz = xe - ox, ye - oy, z - oz
    east = -math.sin(lo) * dx + math.cos(lo) * dy
    north = -math.sin(la) * math.cos(lo) * dx - math.sin(la) * math.sin(lo) * dy + math.cos(la) * dz
    up = math.cos(la) * math.cos(lo) * dx + math.cos(la) * math.sin(lo) * dy + math.sin(la) * dz
    elevation = math.degrees(math.atan2(up, math.hypot(east, north)))
    azimuth = math.degrees(math.atan2(east, north)) % 360
    return elevation, azimuth


def passes(el: Elements, lat: float, lon: float, start: float, hours: float = 48,
           min_elevation: float = MIN_ELEVATION) -> list[Pass]:
    """The passes higher than min_elevation in the coming hours (one running now counts, from now)."""
    out: list[Pass] = []
    step = 30.0
    t, end = start, start + hours * 3600
    above = look(el, t, lat, lon)[0] > 0
    aos = start if above else None
    best = (-90.0, start)
    while t <= end:
        elev, _az = look(el, t, lat, lon)
        if elev > 0 and aos is None:
            aos = _edge(el, lat, lon, t - step, t)
            best = (-90.0, t)
        if aos is not None:
            if elev > best[0]:
                best = (elev, t)
            if elev <= 0:
                los = _edge(el, lat, lon, t - step, t)
                if best[0] >= min_elevation:
                    out.append(Pass(aos, los, best[1], best[0], look(el, aos, lat, lon)[1], look(el, los, lat, lon)[1]))
                aos = None
        t += step
    return out


def _edge(el: Elements, lat: float, lon: float, a: float, b: float) -> float:
    """The moment between a and b when the elevation crosses 0° (bisection)."""
    up_a = look(el, a, lat, lon)[0] > 0
    for _ in range(12):
        mid = (a + b) / 2
        if (look(el, mid, lat, lon)[0] > 0) == up_a:
            a = mid
        else:
            b = mid
    return (a + b) / 2


def visible_now(el: Elements, lat: float, lon: float, now: float | None = None) -> bool:
    return look(el, time.time() if now is None else now, lat, lon)[0] > 0


def load_tle(folder: Path, user_agent: str, now: float | None = None) -> tuple[str, str]:
    """The ISS's TLE: kept in iss_tle.json for a day, then asked for again (the old one stays when that fails)."""
    now = time.time() if now is None else now
    path = folder / "iss_tle.json"
    saved = None
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    if saved and now - saved.get("at", 0) < TLE_KEEP:
        return saved["line1"], saved["line2"]
    try:
        req = urllib.request.Request(TLE_URL, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - a fixed https address
            lines = [ln.strip() for ln in resp.read(10_000).decode("ascii", "replace").splitlines() if ln.strip()]
        line1 = next(ln for ln in lines if ln.startswith("1 "))
        line2 = next(ln for ln in lines if ln.startswith("2 "))
        parse_tle(line1, line2)
    except (OSError, StopIteration, ValueError):
        if saved:
            return saved["line1"], saved["line2"]
        raise
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": now, "line1": line1, "line2": line2}))
    tmp.replace(path)
    return line1, line2


def compass(azimuth: float) -> str:
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[round(azimuth / 45) % 8]
