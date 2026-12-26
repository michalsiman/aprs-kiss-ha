"""Maps from APRSdos (Bob Bruninga's APRS for DOS, 1990s): plain DOS text vector maps, `*.MAP`.

  41.0,latitude of origin          eight header lines: value, then any comment after the comma
  110.0,longitude of origin        (degrees; longitude positive WEST, as APRSdos counts it)
  60,pixels per degree             the scale of the point values
  39,centre latitude               (reference only)
  105.5,centre longitude           (reference only)
  200,map range                    (miles)
  0,(reserved)
  *a comment line
  0,0                              a feature starts (and the one before it ends)
  6,state line                     its colour (0-15, the EGA palette) and a name
  59,0                             points: X right (east), Y down (south) from the origin, in pixels
  59,240
  …
  0,-1                             the end of the features; the labels follow
  0,comments
  Colorado,40,105,200              label, latitude, longitude, range (miles) at which it shows
  $VEANC,61.2,149.9,50             "$" + symbol + colour (hex) + text: a label with a symbol

Format from the APRSdos README.MAP (3.12) and MAPMAKIN.TXT (7.0, 7.4a). Only the standard library.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

SUFFIXES = (".map",)

# APRSdos drew with the 16 EGA colours; its conventions (MAPMAKIN 7.x): 3 rivers, 4 state roads, 6 state and
# county lines, 7 back roads, 8 railroads, 10 interstates, 11 major rivers and coasts, 12 major roads, 13 special
# routes (in Europe the motorways), 14 cities, 15 labels
EGA = ("#000000", "#0000AA", "#00AA00", "#00AAAA", "#AA0000", "#AA00AA", "#AA5500", "#AAAAAA",
       "#555555", "#5555FF", "#55FF55", "#55FFFF", "#FF5555", "#FF55FF", "#FFFF55", "#FFFFFF")
# the same on a light map (OpenStreetMap-like): the bright ones darker, or yellow and white would not show
ON_LIGHT = ("#000000", "#0000AA", "#008800", "#008888", "#AA0000", "#880088", "#AA5500", "#777777",
            "#444444", "#3344DD", "#119911", "#0088BB", "#DD2222", "#AA22AA", "#AA7700", "#222222")
WIDTH = {10: 2.2, 12: 1.8, 13: 2.2, 11: 1.6, 4: 1.4}  # the big roads and rivers a little wider; the rest 1.0


class DosMapError(ValueError):
    pass


@dataclass
class Feature:
    color: int
    name: str
    points: list[tuple[float, float]] = field(default_factory=list)  # (lat, lon), longitude east positive


@dataclass
class Label:
    text: str
    lat: float
    lon: float
    range_mi: float  # shown when the map shows about this range or less
    color: int = 15
    symbol: str = ""  # an APRS symbol character ("$" labels), else ""


@dataclass
class DosMap:
    path: Path
    name: str
    features: list[Feature]
    labels: list[Label]
    bounds: tuple[float, float, float, float] | None  # west, south, east, north

    def describe(self) -> str:
        return f"{self.title()} – {self.details()}"

    def title(self) -> str:
        return self.path.name

    def details(self) -> str:
        points = sum(len(f.points) for f in self.features)
        return f"APRSdos, {len(self.features)} lines, {points} points, {len(self.labels)} labels"


def _number(text: str) -> float:
    value = float(text.strip().split()[0]) if text.strip() else 0.0
    if not math.isfinite(value):
        raise ValueError("non-finite")
    return value


def parse(text: str, path: Path | str = "map.map") -> DosMap:
    path = Path(path)
    lines = [line.rstrip("\r\n\x1a") for line in text.splitlines()]
    header: list[float] = []
    i = 0
    while len(header) < 8 and i < len(lines):
        value = lines[i].split(",", 1)[0].strip()
        i += 1
        if len(header) == 7:  # the 8th line is a free comment
            header.append(0.0)
            continue
        if value.startswith("*"):
            continue
        try:
            header.append(_number(value))
        except ValueError:
            raise DosMapError(f"Line {i}: not an APRSdos map header ({value!r})") from None
    if len(header) < 3:
        raise DosMapError("Too short for an APRSdos map")
    lat0, lon0_west, ppd = header[0], header[1], header[2]
    if not (-90 <= lat0 <= 90 and -360 <= lon0_west <= 360 and ppd > 0):
        raise DosMapError("Not an APRSdos map: origin or scale out of range")

    features: list[Feature] = []
    labels: list[Label] = []
    current: Feature | None = None
    want_colour = False
    in_labels = False
    for n in range(i, len(lines)):
        line = lines[n].strip()
        if not line or line.startswith("*"):
            continue
        first, _, rest = line.partition(",")
        if in_labels:
            label = _label(line)
            if label:
                labels.append(label)
            continue
        if want_colour:
            try:
                colour = int(_number(first))
            except ValueError:
                colour = 7
            current = Feature(colour % 16, rest.strip())
            features.append(current)
            want_colour = False
            continue
        try:
            x = _number(first)
            y = _number(rest.split(",", 1)[0])
        except ValueError:
            continue  # something this reader does not know: skipped
        if x == 0:
            if y == 0:
                want_colour = True  # a new feature: its colour comes next
            elif y == -1:
                in_labels = True  # the labels follow (after a "0,comment" line)
            continue
        if current is not None:
            current.points.append((lat0 - y / ppd, x / ppd - lon0_west))
    features = [f for f in features if len(f.points) >= 2]
    labels = [lb for lb in labels if lb.text]
    if not features and not labels:
        raise DosMapError("No lines and no labels in this map")
    lats = [p[0] for f in features for p in f.points] + [lb.lat for lb in labels]
    lons = [p[1] for f in features for p in f.points] + [lb.lon for lb in labels]
    bounds = (min(lons), min(lats), max(lons), max(lats)) if lats else None
    return DosMap(path, path.stem, features, labels, bounds)


def _label(line: str) -> Label | None:
    """'Denver,39,104,100' or '$VEANC,61.2,149.9,50'; the "0,comment" line and anything unreadable: None."""
    parts = [p.strip() for p in line.rsplit(",", 3)]
    if len(parts) != 4 or parts[0] == "0":
        return None
    try:
        lat, lon_west, rng = float(parts[1]), float(parts[2]), float(parts[3])
    except ValueError:
        return None
    text, color, symbol = parts[0], 15, ""
    if text.startswith("$") and len(text) >= 3:
        symbol = text[1]
        try:
            color = int(text[2], 16)
        except ValueError:
            color = 15
        text = text[3:]
    if not (math.isfinite(lat) and math.isfinite(lon_west) and math.isfinite(rng)) or not (-90 <= lat <= 90):
        return None
    return Label(text[:12], lat, -lon_west, rng, color % 16, symbol)


def load(path: str | Path) -> DosMap:
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as err:
        raise DosMapError(str(err)) from err
    return parse(data.decode("cp437", errors="replace"), path)


def is_dos_map(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUFFIXES


def min_zoom(range_mi: float) -> float:
    """The map zoom from which a label with this range shows: about where the screen spans that many miles."""
    if range_mi <= 0:
        return 0.0
    return max(0.0, min(18.0, math.log2(25000 / range_mi)))
