"""Weather radar over the map: where the latest picture of the rain comes from.

Two free tile services, no key needed:

- the Iowa Environmental Mesonet (IEM) NEXRAD mosaic for the United States: all 140-odd NWS radars,
  a new picture every 5 minutes, sharp up close (https://mesonet.agron.iastate.edu/ogc/);
- LibreWXR for the rest of the world: in Europe the EUMETNET OPERA composite (the radars of most European
  countries, Czechia among them), elsewhere other national composites; to zoom 12, free for any use with
  credit (CC BY 4.0, https://github.com/JoshuaKimsey/LibreWXR). Its API is RainViewer's, so the address of a
  picture comes from weather-maps.json the same way.

The map picks the one for where it looks. Each picture has its own tile address, so a new one is
loaded and never mistaken for the one before; the time of the picture goes in the map's credit line.
"""

from __future__ import annotations

import json
import ssl
import urllib.request
from dataclasses import dataclass
from datetime import datetime

IEM_META = "https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0q_0.json"
IEM_TILES = "https://mesonet.agron.iastate.edu/cache/tile.py/1.0.0/nexrad-n0q-900913/{z}/{x}/{y}.png"
LIBREWXR_META = "https://api.librewxr.net/public/weather-maps.json"
# size 256, colour scheme 6 (NEXRAD Level III: the same colours as the US mosaic), smoothed, snow shown
LIBREWXR_TILES = "{host}{path}/256/{{z}}/{{x}}/{{y}}/6/1_1.png"
LIBREWXR_MAX_ZOOM = 12
LIBREWXR_CREDIT = "LibreWXR, EUMETNET OPERA"

# The NEXRAD mosaic's area (west, south, east, north): the lower 48 states. Alaska, Hawaii and
# Puerto Rico are outside it and get LibreWXR.
US_BOUNDS = (-126.0, 23.0, -65.0, 51.0)

REFRESH_SECONDS = 300  # ask for a newer picture this often while the radar is shown
STALE_SECONDS = 1800  # a picture older than this is not shown: it would pass for the weather now
TIMEOUT = 10


@dataclass(frozen=True)
class Frame:
    """One radar picture: its tile address, when it was taken (Unix time) and who made it."""

    source: str  # "iem" or "librewxr"
    url: str
    time: float
    credit: str
    max_native_zoom: int = 19
    bounds: tuple[float, float, float, float] | None = None  # (west, south, east, north), None = the world

    def stale(self, now: float) -> bool:
        return now - self.time > STALE_SECONDS


def source_for(lat: float, lon: float) -> str:
    """The service for a place: the NEXRAD mosaic inside its area, LibreWXR elsewhere."""
    w, s, e, n = US_BOUNDS
    return "iem" if s <= lat <= n and w <= lon <= e else "librewxr"


def iem_frame(meta: dict) -> Frame:
    """The latest NEXRAD mosaic from IEM's n0q_0.json: {"meta": {"valid": "2026-12-01T12:10:00Z", ...}}."""
    valid = datetime.strptime(meta["meta"]["valid"], "%Y-%m-%dT%H:%M:%SZ")
    stamp = (valid - datetime(1970, 1, 1)).total_seconds()
    # the address stays the latest picture; the time in it makes each one a new address for the map's cache
    return Frame("iem", f"{IEM_TILES}?v={int(stamp)}", stamp, "IEM NEXRAD", bounds=US_BOUNDS)


def librewxr_frame(meta: dict) -> Frame:
    """The newest past picture from LibreWXR's weather-maps.json (RainViewer's format):
    {"host": …, "radar": {"past": [{"time", "path"}]}}."""
    past = [f for f in (meta.get("radar") or {}).get("past") or [] if f.get("path") and f.get("time")]
    if not meta.get("host") or not past:
        raise ValueError("no radar frames")
    newest = max(past, key=lambda f: f["time"])
    host = str(meta["host"])
    if not host.startswith("https://"):
        raise ValueError("radar host is not https")
    url = LIBREWXR_TILES.format(host=host.rstrip("/"), path=newest["path"])
    return Frame("librewxr", url, float(newest["time"]), LIBREWXR_CREDIT, max_native_zoom=LIBREWXR_MAX_ZOOM)


def _tls() -> ssl.SSLContext:
    """Certificate checking that also works on Android and iOS, where Python finds no system CA list."""
    try:
        import certifi  # noqa: PLC0415

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def fetch(source: str, user_agent: str) -> Frame:
    """The latest picture of a service (blocking: run it in a thread). Raises OSError or ValueError."""
    url = IEM_META if source == "iem" else LIBREWXR_META
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_tls()) as resp:  # noqa: S310 - fixed https URL
        meta = json.loads(resp.read().decode("utf-8"))
    try:
        return iem_frame(meta) if source == "iem" else librewxr_frame(meta)
    except (KeyError, TypeError, AttributeError) as err:
        raise ValueError(f"unexpected radar data: {err}") from err
