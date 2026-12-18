"""APRS area objects (APRS12c ch. 11, "Area Objects"; aprs.org/aprs11/areaobjects.txt): an object or item with
the symbol `\\l` draws a circle, line, ellipse, triangle or box on the map, open or filled, in one of 16 colours.

The 7-byte data extension `Tyy/Cxx` follows the symbol code:

    ;SEARCH   *092345z4903.50N\\07201.75Wl710/310       a high intensity cyan filled ellipse, yy = xx = 10
    ;SEARCH   *092345z4903.50N\\07201.75Wl8101310       a low intensity violet filled triangle ('/C' → '13')
    ;FLIGHTPTH*092345z4903.50N\\07201.75Wl610/310{100}  a line with a corridor 100 miles either side

- T: the shape (TYPES), 0-9;
- /C: the colour (COLORS), '/0'…'/9', and for 10-15 the slash gives way to '1': '10'…'15';
- yy, xx: the latitude and longitude offsets, each sqrt(degrees × 1500) as two digits
  (offset in degrees = value² / 1500: 1 → 0.0007°, about 70 m; 99 → 6.5°);
- a line (types 1 and 6) may carry its corridor in the comment, right after the extension: '{100}', the width in
  miles either side of the line.

Where it is drawn (the spec's corrected text, areaobjects.txt: the position sent is the LOWER reference point):
- a circle or ellipse: around the position, the offsets its radii (a circle is round: its latitude radius);
- a box: the position is its lower right corner, the box reaching up by yy and left by xx;
- a triangle: isosceles, upright; the position is its lower right corner, the apex up by yy and left by xx;
- a line, type 1: drawn down and to the right from its upper end, which is up and left of the position;
  type 6: drawn down and to the left, its upper end up and right of the position.
(Xastir draws its lines the other way round: type 1 up and right from the position.)

Signposts (`\\m`, the same chapter) are not here.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

SYMBOL = "\\l"
SCALE = 1500  # offset in degrees = value² / SCALE (the spec once said 100: corrected to 1500)
MAX_VALUE = 99
MAX_CORRIDOR = 999  # miles; three digits are plenty (the spec's example: 100)
MILE_M = 1609.344
EARTH_M = 6371008.8
DEG_M = math.pi * EARTH_M / 180  # metres in one degree of latitude

# T: (shape, filled)
TYPES = {
    0: ("circle", False), 1: ("line_right", False), 2: ("ellipse", False), 3: ("triangle", False),
    4: ("box", False), 5: ("circle", True), 6: ("line_left", False), 7: ("ellipse", True),
    8: ("triangle", True), 9: ("box", True),
}
SHAPES = ("circle", "ellipse", "box", "triangle", "line_right", "line_left")
FILLABLE = ("circle", "ellipse", "box", "triangle")
# C: (name, high intensity, colour as Xastir draws it)
COLORS = (
    ("black", True, "#000000"), ("blue", True, "#0000ff"), ("green", True, "#00ff00"),
    ("cyan", True, "#00cdcd"), ("red", True, "#ff0000"), ("violet", True, "#ff00ff"),
    ("yellow", True, "#ffff00"), ("gray", True, "#595959"),
    ("black", False, "#454545"), ("blue", False, "#00008b"), ("green", False, "#008b00"),
    ("cyan", False, "#008b8b"), ("red", False, "#8b0000"), ("violet", False, "#8b008b"),
    ("yellow", False, "#8b8b00"), ("gray", False, "#878787"),
)
_EXT = re.compile(r" ?([0-9])([0-9]{2})(/[0-9]|1[0-5])([0-9]{2})")
_CORRIDOR = re.compile(r"\{([0-9]{1,4})\}")
# an uncompressed object or item position with the area symbol, up to the symbol code
_POSITION = re.compile(r"[0-9 ]{4}\.[0-9 ]{2}[NS]\\[0-9 ]{5}\.[0-9 ]{2}[EW]l")


@dataclass
class Area:
    type: int  # T, 0-9
    color: int  # C, 0-15
    yy: int  # sqrt(latitude offset × 1500)
    xx: int  # sqrt(longitude offset × 1500)
    corridor: int | None = None  # a line's corridor, miles either side

    @property
    def shape(self) -> str:
        return TYPES[self.type][0]

    @property
    def filled(self) -> bool:
        return TYPES[self.type][1]

    @property
    def is_line(self) -> bool:
        return self.type in (1, 6)

    @property
    def dlat(self) -> float:
        return self.yy * self.yy / SCALE

    @property
    def dlon(self) -> float:
        return self.xx * self.xx / SCALE

    @property
    def hex(self) -> str:
        return COLORS[self.color][2]

    def ext(self) -> str:
        """The 7 bytes after the symbol, and a line's corridor: '710/310', '8101310', '610/310{100}'."""
        color = f"/{self.color}" if self.color < 10 else f"1{self.color - 10}"
        out = f"{self.type}{self.yy:02d}{color}{self.xx:02d}"
        if self.is_line and self.corridor:
            out += f"{{{self.corridor}}}"
        return out

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.type, "color": self.color, "yy": self.yy, "xx": self.xx, "corridor": self.corridor}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> Area | None:
        if not isinstance(d, dict):
            return None
        try:
            a = cls(int(d["type"]), int(d["color"]), int(d["yy"]), int(d["xx"]),
                    int(d["corridor"]) if d.get("corridor") else None)
        except (KeyError, TypeError, ValueError):
            return None
        return a if a.type in TYPES and 0 <= a.color < len(COLORS) and 0 <= a.yy <= MAX_VALUE \
            and 0 <= a.xx <= MAX_VALUE else None


def parse_ext(text: str | None, corridor: bool = True) -> tuple[Area, str] | None:
    """The area extension at the start of `text` (what follows the symbol code; one space before it is let by),
    and the rest of the text: the comment, without a line's corridor. None when it is not there."""
    m = _EXT.match(text or "")
    if not m:
        return None
    t, yy, c, xx = m.groups()
    color = int(c[1]) if c[0] == "/" else 10 + int(c[1])
    a = Area(int(t), color, int(yy), int(xx))
    rest = text[m.end():]
    if corridor and a.is_line:
        cm = _CORRIDOR.match(rest)
        if cm:
            a.corridor = int(cm.group(1)) or None
            rest = rest[cm.end():]
    return a, rest


def from_info(info: str) -> tuple[Area, str] | None:
    """The area of an object or item report's information field (uncompressed position, symbol '\\l'), with
    its comment. None for any other report."""
    if not info or info[0] not in ";)":
        return None
    m = _POSITION.search(info)
    if not m:
        return None
    return parse_ext(info[m.end():])


def encode(shape: str, color: int, filled: bool, dlat: float, dlon: float,
           corridor: int | None = None) -> Area:
    """The area for a shape with its offsets in degrees (rounded to what the two digits can say, at least 1).
    ValueError for a wrong shape, colour or size."""
    if shape not in SHAPES:
        raise ValueError("Unknown shape")
    if not 0 <= int(color) < len(COLORS):
        raise ValueError("Unknown colour")
    if shape not in FILLABLE:
        filled = False
    t = next(k for k, v in TYPES.items() if v == (shape, bool(filled)))
    yy, xx = value(dlat), value(dlon)
    if corridor is not None and not 0 <= corridor <= MAX_CORRIDOR:
        raise ValueError("Corridor out of range")
    return Area(t, int(color), yy, xx, int(corridor) if corridor and shape in ("line_right", "line_left") else None)


def value(deg: float) -> int:
    """An offset in degrees as the two digits (sqrt(deg × 1500)); ValueError when too large."""
    deg = abs(deg)
    v = round(math.sqrt(deg * SCALE))
    if v > MAX_VALUE:
        raise ValueError("Too large")
    return max(1, v)


def max_degrees() -> float:
    return MAX_VALUE * MAX_VALUE / SCALE


def from_size(shape: str, lat: float, height_m: float, width_m: float) -> tuple[float, float]:
    """The offsets in degrees for a size in metres: a circle's radius (`height_m`; its longitude offset the same
    distance, so that maps that draw it as an ellipse in degrees show it round), an ellipse's radii, a box's or
    triangle's height and width (a triangle's base is twice the width), a line's extent north-south and
    east-west."""
    coslat = max(0.01, math.cos(math.radians(lat)))
    dlat = height_m / DEG_M
    dlon = (height_m if shape == "circle" else width_m) / (DEG_M * coslat)
    return dlat, dlon


def size_of(a: Area, lat: float) -> tuple[float, float]:
    """The other way: (height, width) in metres."""
    coslat = max(0.01, math.cos(math.radians(lat)))
    return a.dlat * DEG_M, a.dlon * DEG_M * coslat


# ─── the map ──────────────────────────────────────────────────────────────

CURVE_POINTS = 48


def geometry(a: Area, lat: float, lon: float) -> dict[str, Any]:
    """What the map draws for the area at (lat, lon): {"points": [(lat, lon), …], "closed": bool, "filled": bool,
    "corridor": [(lat, lon), …] or None, "color": '#rrggbb'}. A closed shape's last point is not repeated."""
    dlat, dlon = a.dlat, a.dlon
    shape = a.shape
    corridor = None
    if shape in ("circle", "ellipse"):
        if shape == "circle":  # round on the ground: the latitude radius both ways
            dlon = dlat / max(0.01, math.cos(math.radians(lat)))
        points = [(lat + dlat * math.sin(2 * math.pi * i / CURVE_POINTS),
                   lon + dlon * math.cos(2 * math.pi * i / CURVE_POINTS)) for i in range(CURVE_POINTS)]
        closed = True
    elif shape == "box":
        points = [(lat, lon), (lat + dlat, lon), (lat + dlat, lon - dlon), (lat, lon - dlon)]
        closed = True
    elif shape == "triangle":
        points = [(lat, lon), (lat + dlat, lon - dlon), (lat, lon - 2 * dlon)]
        closed = True
    else:
        top = (lat + dlat, lon - dlon) if shape == "line_right" else (lat + dlat, lon + dlon)
        points = [top, (lat, lon)]
        closed = False
        if a.corridor:
            corridor = corridor_polygon(top, (lat, lon), a.corridor * MILE_M)
    points = [(round(p[0], 6), round((p[1] + 180) % 360 - 180, 6)) for p in points]
    return {"points": points, "closed": closed, "filled": a.filled, "corridor": corridor, "color": a.hex}


def corridor_polygon(p1: tuple[float, float], p2: tuple[float, float], width_m: float) -> list[tuple[float, float]]:
    """The band `width_m` either side of the line p1-p2 (a flat local approximation)."""
    mid = math.radians((p1[0] + p2[0]) / 2)
    kx = DEG_M * max(0.01, math.cos(mid))
    dx, dy = (p2[1] - p1[1]) * kx, (p2[0] - p1[0]) * DEG_M
    length = math.hypot(dx, dy)
    if length == 0:
        return []
    nx, ny = -dy / length * width_m, dx / length * width_m  # the normal, metres
    olat, olon = ny / DEG_M, nx / kx
    return [(round(p1[0] + olat, 6), round(p1[1] + olon, 6)), (round(p2[0] + olat, 6), round(p2[1] + olon, 6)),
            (round(p2[0] - olat, 6), round(p2[1] - olon, 6)), (round(p1[0] - olat, 6), round(p1[1] - olon, 6))]


def contains(a: Area, lat: float, lon: float, plat: float, plon: float, tolerance_deg: float = 0.0) -> bool:
    """Is (plat, plon) on the area at (lat, lon): inside a closed shape (open or filled, the inside is where a
    tap finds it) or the corridor, or within `tolerance_deg` of a line."""
    from .multiline import contains as inside  # noqa: PLC0415

    g = geometry(a, lat, lon)
    if g["closed"]:
        return inside(g["points"], plat, plon)
    if g["corridor"] and inside(g["corridor"], plat, plon):
        return True
    (y1, x1), (y2, x2) = g["points"]
    coslat = max(0.01, math.cos(math.radians(plat)))
    ax, ay, bx, by, px, py = x1 * coslat, y1, x2 * coslat, y2, plon * coslat, plat
    seg = (bx - ax) ** 2 + (by - ay) ** 2
    k = 0.0 if seg == 0 else max(0.0, min(1.0, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / seg))
    return math.hypot(px - (ax + k * (bx - ax)), py - (ay + k * (by - ay))) <= tolerance_deg
