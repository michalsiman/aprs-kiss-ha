"""Where the US weather alert areas are: counties ("ALC043") and forecast zones ("ALZ019"), their names and
outlines (built from the NWS shapefiles by tools/build_nws_areas.py; the file's form is described there).

Read once, when first asked. Used to judge how far an alert is (nwsalert.py: its areas, not its sender) and
to draw it on the map.

A copy comes with the app (nws_areas.json.gz next to this file, under a megabyte). While alerts with areas
arrive, `fetch` downloads a fresh one into the app's data folder when the copy in use is a month old – the
NWS redraws its zones a few times a year – and the downloaded one is used from then on. With no copy at
all, alerts are judged as before (shown while their sender's position is not known).
"""

from __future__ import annotations

import gzip
import io
import json
import math
import pathlib
import ssl
import threading
import time
import urllib.request
from typing import Any

from .multiline import contains

EARTH_KM = 6371.0
URL = "https://raw.githubusercontent.com/michalsiman/aprs-kiss-app/main/src/aprs_kiss_core/nws_areas.json.gz"
CACHE_NAME = "nws_areas.json.gz"
BUNDLED = pathlib.Path(__file__).with_name(CACHE_NAME)  # the copy that comes with the app
REFRESH_EVERY = 30 * 24 * 3600
RETRY_AFTER = 3600  # a failed download: not again within the hour
TIMEOUT = 30
MAX_BYTES = 20_000_000  # what a download may unpack to


def read(path: pathlib.Path) -> dict[str, Any]:
    """The file's contents (gzipped or not); raises ValueError when it is not an areas file."""
    raw = path.read_bytes()
    return _parse(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def _parse(body: bytes) -> dict[str, Any]:
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("areas"), dict) or not data["areas"]:
        raise ValueError("not a file of weather alert areas")
    return data


def due(folder: pathlib.Path, now: float | None = None, bundled: pathlib.Path | None = None) -> bool:
    """The copy in use (the downloaded one in `folder`, else the app's own) is a month old, or there is none."""
    now = time.time() if now is None else now
    for path in (folder / CACHE_NAME, BUNDLED if bundled is None else bundled):
        try:
            return now - path.stat().st_mtime >= REFRESH_EVERY
        except OSError:
            continue
    return True


def _tls() -> ssl.SSLContext:
    try:
        import certifi  # noqa: PLC0415

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def fetch(folder: pathlib.Path, user_agent: str = "aprs-kiss", url: str = URL) -> None:
    """Download the areas into `folder` (checked first: a broken download leaves the old copy). Blocking: run
    it in a thread. Raises OSError (no internet, …) or ValueError (not an areas file)."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_tls()) as resp:  # noqa: S310 - fixed https URL
        body = resp.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("too big")
    with gzip.GzipFile(fileobj=io.BytesIO(body)) as unpacked:
        plain = unpacked.read(MAX_BYTES + 1)
    if len(plain) > MAX_BYTES:
        raise ValueError("too big")
    _parse(plain)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (CACHE_NAME + ".tmp")
    tmp.write_bytes(body)
    tmp.replace(folder / CACHE_NAME)


def decode(ring: list[int], scale: int) -> list[tuple[float, float]]:
    """[lat0, lon0, dlat1, dlon1, …] in 1/scale of a degree → [(lat, lon), …]."""
    lat, lon = ring[0], ring[1]
    points = [(lat / scale, lon / scale)]
    for i in range(2, len(ring) - 1, 2):
        lat, lon = lat + ring[i], lon + ring[i + 1]
        points.append((lat / scale, lon / scale))
    return points


def km_to_ring(ring: list[tuple[float, float]], lat: float, lon: float) -> float:
    """How far the place is from the ring's nearest edge (flat around the place: fine for a few hundred km)."""
    k = math.cos(math.radians(lat))
    xy = [((b - lon) * k, a - lat) for a, b in ring]
    best = math.inf
    for (x1, y1), (x2, y2) in zip(xy, xy[1:] + xy[:1]):
        dx, dy = x2 - x1, y2 - y1
        t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
        best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return math.radians(best) * EARTH_KM


class Areas:
    """The areas of one file; an empty set when there is no file (or it is broken)."""

    def __init__(self, path: pathlib.Path | str | None, fallback: pathlib.Path | str | None = None) -> None:
        """`path`: the downloaded copy; `fallback`: the one read while there is none (the app's own)."""
        self.path = pathlib.Path(path) if path else None
        self.fallback = pathlib.Path(fallback) if fallback else None
        self._data: dict[str, Any] | None = None
        self._rings: dict[str, list[list[tuple[float, float]]]] = {}
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        with self._lock:
            if self._data is None:
                try:
                    path = self.path if self.path and self.path.exists() else self.fallback
                    data = read(path) if path else {}
                except (OSError, ValueError, EOFError):
                    data = {}
                self._data = {"scale": int(data.get("scale") or 1000), "areas": data.get("areas") or {},
                              "source": data.get("source", "")}
            return self._data

    def reload(self) -> None:
        """Read the file again when next asked (a fresh copy was downloaded)."""
        with self._lock:
            self._data = None
        self._rings = {}

    @property
    def loaded(self) -> bool:
        """Read already (asking for an area before would read the file in the asker's thread)."""
        return self._data is not None

    @property
    def source(self) -> str:
        return self._load()["source"]

    def __len__(self) -> int:
        return len(self._load()["areas"])

    def __contains__(self, code: str) -> bool:
        return code in self._load()["areas"]

    def name(self, code: str) -> str:
        entry = self._load()["areas"].get(code)
        return entry[0] if entry else ""

    def center(self, code: str) -> tuple[float, float] | None:
        entry = self._load()["areas"].get(code)
        return (entry[1], entry[2]) if entry else None

    def rings(self, code: str) -> list[list[tuple[float, float]]]:
        """The area's outlines as [(lat, lon), …] (several: islands); [] when not known."""
        if code not in self._rings:
            data = self._load()
            entry = data["areas"].get(code)
            self._rings[code] = [decode(r, data["scale"]) for r in entry[3]] if entry else []
        return self._rings[code]

    def km_to(self, codes: list[str], lat: float, lon: float) -> float | None:
        """How far the nearest of these areas is (0: we are in one); None when none of them is known."""
        best = None
        for code in codes:
            for ring in self.rings(code):
                if contains(ring, lat, lon):
                    return 0.0
                km = km_to_ring(ring, lat, lon)
                best = km if best is None else min(best, km)
        return None if best is None else round(best, 1)
