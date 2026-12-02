"""Routes and tracks from other programs on the map: GPX, KML and KMZ files (a race's course, a friend's walk),
kept in a folder of their own; and our own way out as GPX, for others to follow.

A file becomes a Route: its lines (tracks and routes, each a list of (lat, lon)) and its named points (GPX
waypoints, KML placemarks). The Library keeps the files with an index (name, colour, shown or not).
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import diskguard
from xml.etree import ElementTree as ET  # noqa: N817

from .tracker import distance_m

COLORS = ("#7B1FA2", "#1565C0", "#E65100", "#2E7D32", "#C2185B", "#00838F", "#5D4037", "#283593")
MAX_DRAWN = 2500  # points of one line drawn on the map at most (the whole line is kept for following)
MAX_KMZ_BYTES = 20 * 1024 * 1024  # cap decompressed KML inside a KMZ archive


class RouteError(ValueError):
    """Not a GPX/KML/KMZ file, or nothing on a map in it."""


@dataclass
class Route:
    name: str
    lines: list[list[tuple[float, float]]] = field(default_factory=list)  # tracks and routes
    points: list[tuple[float, float, str]] = field(default_factory=list)  # waypoints, placemarks

    def length_m(self) -> float:
        return sum(line_length(line) for line in self.lines)

    def joined(self) -> list[tuple[float, float]]:
        """All its lines as one, in the file's order: the way to follow."""
        out: list[tuple[float, float]] = []
        for line in self.lines:
            out.extend(line)
        return out


def line_length(line: list[tuple[float, float]]) -> float:
    return sum(distance_m(*a, *b) for a, b in zip(line, line[1:]))


def thinned(line: list[tuple[float, float]], limit: int = MAX_DRAWN) -> list[tuple[float, float]]:
    """At most `limit` points of a line, for drawing (its ends kept)."""
    if len(line) <= limit:
        return line
    step = len(line) / (limit - 1)
    return [line[int(i * step)] for i in range(limit - 1)] + [line[-1]]


# ─── reading ─────────────────────────────────────────────────────────────

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(el, name: str):
    return [c for c in el if _local(c.tag) == name]


def _text(el, name: str) -> str:
    for c in el:
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def _latlon(lat: str | None, lon: str | None) -> tuple[float, float] | None:
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    return (la, lo) if -90 <= la <= 90 and -180 <= lo <= 180 else None


def _gpx(root) -> Route:
    route = Route(_text(_children(root, "metadata")[0], "name") if _children(root, "metadata") else "")
    for el in root.iter():
        kind = _local(el.tag)
        if kind in ("trkseg", "rte"):
            pts = [_latlon(p.get("lat"), p.get("lon")) for p in el if _local(p.tag) in ("trkpt", "rtept")]
            line = [p for p in pts if p]
            if len(line) >= 2:
                route.lines.append(line)
        elif kind == "wpt":
            p = _latlon(el.get("lat"), el.get("lon"))
            if p:
                route.points.append((*p, _text(el, "name")))
        elif kind == "trk" and not route.name:
            route.name = _text(el, "name")
    return route


_SPACE = re.compile(r"\s+")


def _coords(text: str) -> list[tuple[float, float]]:
    """KML coordinates: "lon,lat[,alt] lon,lat[,alt] …"."""
    out = []
    for item in _SPACE.split((text or "").strip()):
        bits = item.split(",")
        if len(bits) >= 2:
            p = _latlon(bits[1], bits[0])
            if p:
                out.append(p)
    return out


def _kml(root) -> Route:
    route = Route("")
    for doc in root.iter():
        if _local(doc.tag) == "Document":
            route.name = _text(doc, "name")
            break
    for mark in root.iter():
        if _local(mark.tag) != "Placemark":
            continue
        name = _text(mark, "name")
        for el in mark.iter():
            kind = _local(el.tag)
            if kind in ("LineString", "LinearRing"):
                line = _coords(_text(el, "coordinates"))
                if len(line) >= 2:
                    route.lines.append(line)
            elif kind == "Track":  # gx:Track: <gx:coord>lon lat alt</gx:coord>
                line = []
                for c in el:
                    if _local(c.tag) == "coord":
                        bits = (c.text or "").split()
                        p = _latlon(bits[1], bits[0]) if len(bits) >= 2 else None
                        if p:
                            line.append(p)
                if len(line) >= 2:
                    route.lines.append(line)
            elif kind == "Point":
                pts = _coords(_text(el, "coordinates"))
                if pts:
                    route.points.append((*pts[0], name))
    return route


def parse(data: bytes, filename: str = "") -> Route:
    """A GPX, KML or KMZ file's lines and points; RouteError when it holds none."""
    if data[:2] == b"PK":  # KMZ: a ZIP with a KML inside (doc.kml or the first .kml)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = [n for n in z.namelist() if n.lower().endswith(".kml")]
                if not names:
                    raise RouteError("no KML in the KMZ")
                target = next((n for n in names if n.lower() == "doc.kml"), names[0])
                with z.open(target) as f:
                    data = f.read(MAX_KMZ_BYTES + 1)
                if len(data) > MAX_KMZ_BYTES:
                    raise RouteError("the KMZ is too big")
        except (zipfile.BadZipFile, EOFError, zlib.error) as err:
            raise RouteError("a broken KMZ") from err
    try:
        root = ET.fromstring(data)
    except ET.ParseError as err:
        raise RouteError("not a GPX or KML file") from err
    kind = _local(root.tag).lower()
    if kind == "gpx":
        route = _gpx(root)
    elif kind == "kml":
        route = _kml(root)
    else:
        raise RouteError("not a GPX or KML file")
    if not route.lines and not route.points:
        raise RouteError("nothing to show on a map")
    stem = Path(filename).stem if filename else ""
    route.name = route.name or stem or "Route"
    return route


# ─── writing our own way ────────────────────────────────────────────────

def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def to_gpx(name: str, track: list, creator: str = "APRS & Packet") -> bytes:
    """Our way as a GPX track: `track` is [(time, lat, lon), …] (the engine's own track)."""
    pts = []
    for t, lat, lon, *_ in track:
        stamp = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pts.append(f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}"><time>{stamp}</time></trkpt>')
    body = "\n".join(pts)
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<gpx version="1.1" creator="{_esc(creator)}" xmlns="http://www.topografix.com/GPX/1/1">\n'
            f'  <metadata><name>{_esc(name)}</name></metadata>\n'
            f'  <trk><name>{_esc(name)}</name>\n    <trkseg>\n{body}\n    </trkseg>\n  </trk>\n</gpx>\n').encode()


# ─── the library: imported files, each shown or not, in a colour ───────

class Library:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self._cache: dict[str, Route] = {}
        self.items: list[dict] = []
        try:
            self.items = [i for i in json.loads((self.folder / "index.json").read_text()) if isinstance(i, dict)]
        except (OSError, ValueError):
            self.items = []
        self.items = [i for i in self.items
                      if (path := self._file_path(i.get("file", ""))) is not None and path.is_file()]

    def _file_path(self, name: object) -> Path | None:
        if not isinstance(name, str) or not name:
            return None
        root = self.folder.resolve()
        try:
            path = (root / name).resolve()
        except OSError:
            return None
        if path == root or not path.is_relative_to(root):
            return None
        return path

    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "index.json").write_text(json.dumps(self.items, ensure_ascii=False, indent=1))

    def add(self, filename: str, data: bytes) -> dict:
        """Keep a file (checked first: RouteError when it is no route); it is shown at once."""
        route = parse(data, filename)
        rid = uuid.uuid4().hex[:12]
        suffix = Path(filename).suffix.lower() if Path(filename).suffix.lower() in (".gpx", ".kml", ".kmz") else ".gpx"
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{rid}{suffix}").write_bytes(data)
        used = {i.get("color") for i in self.items}
        color = next((c for c in COLORS if c not in used), COLORS[len(self.items) % len(COLORS)])
        item = {"id": rid, "name": route.name, "file": f"{rid}{suffix}", "color": color, "shown": True,
                "length_m": round(route.length_m()), "points": len(route.points)}
        self.items.append(item)
        self._cache[rid] = route
        self._save()
        return item

    def get(self, rid: str) -> dict | None:
        return next((i for i in self.items if i["id"] == rid), None)

    def route(self, rid: str) -> Route | None:
        if rid not in self._cache:
            item = self.get(rid)
            if not item:
                return None
            path = self._file_path(item.get("file", ""))
            if path is None:
                return None
            try:
                self._cache[rid] = parse(path.read_bytes(), item["name"])
            except (OSError, RouteError):
                return None
        return self._cache[rid]

    def update(self, rid: str, **changes) -> None:
        item = self.get(rid)
        if item:
            item.update({k: v for k, v in changes.items() if k in ("name", "color", "shown")})
            self._save()

    def remove(self, rid: str) -> None:
        item = self.get(rid)
        if not item:
            return
        self.items.remove(item)
        self._cache.pop(rid, None)
        path = self._file_path(item.get("file", ""))
        if path is not None:
            try:
                path.unlink()
            except OSError:
                pass
        self._save()

    def shown(self) -> list[tuple[dict, Route]]:
        out = []
        for item in self.items:
            if item.get("shown"):
                route = self.route(item["id"])
                if route:
                    out.append((item, route))
        return out


# ─── our own way, recorded: for "Save my way as GPX" ────────────────────

RECORD_METRES = 15  # a new point only after moving this far (no pile of points while standing)
RECORD_DAYS = 7  # older points are dropped when the file is read
RECORD_MAX_BYTES = 2_000_000  # … and when it grows past this
RECORD_MAX_POINTS = 50_000  # never more points than this (some 1.5 MB)


class WayRecorder:
    """Where we went (our GPS), appended to a small text file: "time,lat,lon" a line. Kept a week."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.last: tuple[float, float] | None = None
        self._added = 0

    def add(self, t: float, lat: float, lon: float) -> bool:
        if self.last and distance_m(*self.last, lat, lon) < RECORD_METRES:
            return False
        self.last = (lat, lon)
        try:
            if diskguard.low(self.path.parent):
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="ascii") as f:
                f.write(f"{t:.0f},{lat:.6f},{lon:.6f}\n")
            self._added += 1
            if self._added % 500 == 0 or self.path.stat().st_size > RECORD_MAX_BYTES:
                self.read(now=t)  # drops what is older than a week (also when nobody looks at it)
        except OSError:
            return False
        return True

    def read(self, since: float = 0.0, now: float | None = None) -> list[tuple[float, float, float]]:
        import time  # noqa: PLC0415

        now = now or time.time()
        keep_from = now - RECORD_DAYS * 86400
        out, kept = [], []
        try:
            lines = self.path.read_text(encoding="ascii").splitlines()
        except OSError:
            return []
        for line in lines:
            try:
                t, lat, lon = (float(x) for x in line.split(","))
            except ValueError:
                continue
            if t >= keep_from:
                kept.append(line)
                if t >= since:
                    out.append((t, lat, lon))
        if len(kept) > RECORD_MAX_POINTS:  # a week of driving all day: only the newest
            kept = kept[-RECORD_MAX_POINTS:]
            out = [p for p in out if p[0] >= float(kept[0].split(",")[0])]
        if len(kept) < len(lines):  # old points dropped for good
            try:
                self.path.write_text("".join(x + "\n" for x in kept), encoding="ascii")
            except OSError:
                pass
        return out

    def clear(self) -> None:
        self.last = None
        try:
            self.path.unlink()
        except OSError:
            pass
