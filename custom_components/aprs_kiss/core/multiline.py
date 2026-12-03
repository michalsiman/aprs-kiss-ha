"""APRS multiline objects: the outline of an area in an object's comment (issue #27).

The US weather servers (WXSVR, SPCSVR) send NWS warnings and watches as APRS objects whose comment ends in

    }<line type><object type><scale><lat,lon offset pairs…>{<sequence>

    ;SPCS1528z*262100z3500.00NS07730.00WWSvr TStormWatch #174 }e0]FgcBS6:W{QFSAA

- line type: a lower-case letter, the colour and the dashes (LINE_STYLES);
- object type: a digit, 0 a closed polygon, 1 a line;
- scale: one character c, offsets in units of 10 ** ((ord(c) - 33) / 20) / 10000 degrees (`]` 0.1°, `I` 0.01°);
- up to 23 pairs of characters, each ord(c) - 78 (-44 … +44) units from the object's position: latitude first,
  positive to the north; then longitude, positive to the WEST (as Xastir reads it: db.c, extract_multipoints).

The protocol: Peter Loveall AE5PL, aprs-is.net/wx/multilineprotocol.aspx; Xastir draws it the same way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_POINTS = 23
# letter: (colour, pattern) – solid, dashed, double-dashed; what the weather servers use each for
LINE_STYLES = {
    "a": ("red", "solid"), "b": ("red", "dashed"), "c": ("red", "double"),            # tornado warning, watch
    "d": ("yellow", "solid"), "e": ("yellow", "dashed"), "f": ("yellow", "double"),   # severe t-storm warning, watch
    "g": ("blue", "solid"), "h": ("blue", "dashed"), "i": ("blue", "double"),         # test
    "j": ("green", "solid"), "k": ("green", "dashed"), "l": ("green", "double"),      # mesoscale discussion
}
_PART = re.compile(r" ?\}([a-z])(\d)([!-|])((?:[\"-z][\"-z]){1,23})\{(.{0,5})")


@dataclass
class Shape:
    style: str  # the line-type letter
    closed: bool  # a polygon (type 0), else a line
    points: list[tuple[float, float]] = field(default_factory=list)
    text: str = ""  # the comment without the multiline part
    sequence: str = ""

    @property
    def color(self) -> str:
        return LINE_STYLES.get(self.style, ("red", "solid"))[0]

    @property
    def pattern(self) -> str:
        return LINE_STYLES.get(self.style, ("red", "solid"))[1]

    def as_dict(self) -> dict:
        return {"style": self.style, "closed": self.closed, "points": [list(p) for p in self.points],
                "sequence": self.sequence}


def scale(ch: str) -> float:
    return 10 ** ((ord(ch) - 33) / 20) / 10000


def parse(comment: str | None, lat: float, lon: float) -> Shape | None:
    """The outline in an object's comment, around its position; None when the comment has none."""
    if not comment or "}" not in comment:
        return None
    m = _PART.search(comment)
    if not m:
        return None
    style, kind, unit, pairs, seq = m.groups()
    step = scale(unit)
    points = []
    for i in range(0, len(pairs), 2):
        dlat, dlon = ord(pairs[i]) - 78, ord(pairs[i + 1]) - 78
        if not (-44 <= dlat <= 44 and -44 <= dlon <= 44):
            return None
        plat, plon = lat + dlat * step, lon - dlon * step
        if not -90 <= plat <= 90:
            return None
        points.append((round(plat, 5), round((plon + 180) % 360 - 180, 5)))
    if len(points) < 2:
        return None
    text = (comment[:m.start()] + comment[m.end():]).strip()
    return Shape(style, kind == "0", points, text, seq)


def contains(points: list[tuple[float, float]], lat: float, lon: float) -> bool:
    """Is the place inside the polygon (ray casting; small areas, no wrapping at 180°)."""
    inside = False
    n = len(points)
    for i in range(n):
        (y1, x1), (y2, x2) = points[i], points[(i + 1) % n]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside
