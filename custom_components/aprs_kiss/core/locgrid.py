"""The Maidenhead locator grid for the map: fields (JO, 20° × 10°), squares (JO70, 2° × 1°) and subsquares
(JO70fc, 5' × 2.5'), the finer the closer the map is zoomed; lines and a name at each square's top left corner."""

from __future__ import annotations

import math

SIZES = {2: (20.0, 10.0), 4: (2.0, 1.0), 6: (2.0 / 24, 1.0 / 24)}  # characters: (degrees of longitude, of latitude)
MAX_CELLS = 600  # more squares: no names (a coarser level would be chosen first anyway)
MAX_LINES = 400  # more lines: none (the map zoomed far out for this level)


def level(zoom: float) -> int:
    """How many characters of the locator the grid shows at this zoom."""
    return 2 if zoom < 6 else 4 if zoom < 11 else 6  # a square some 50 px wide at least: its name fits


def name(lat: float, lon: float, chars: int) -> str:
    """The locator of the square at a position: "JO", "JO70", "JO70fc" (the subsquare in small letters)."""
    lon = min(max(lon + 180, 0), 359.999999)
    lat = min(max(lat + 90, 0), 179.999999)
    text = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    if chars >= 4:
        text += str(int(lon % 20 // 2)) + str(int(lat % 10))
    if chars >= 6:
        text += chr(97 + int(lon % 2 * 12)) + chr(97 + int(lat % 1 * 24))
    return text


def grid(south: float, west: float, north: float, east: float, chars: int, label_w: float = 0.0, label_h: float = 0.0):
    """The lines and the names of the squares in a part of the map.

    Returns (lines, labels): lines as [((lat, lon), (lat, lon)), …], labels as [(lat, lon, name), …] at the top left
    corner of each square's part in view; no names when there would be more than MAX_CELLS squares, no lines when
    more than MAX_LINES lines. label_w, label_h: a name's size in degrees – a name moved in to the view's edge is
    left out when it would not fit before the next square's line (it would be written over that square's name)."""
    south, north = max(-85.0, south), min(85.0, north)
    west, east = max(-180.0, west), min(180.0, east)
    if south >= north or west >= east:
        return [], []
    dlon, dlat = SIZES[chars]
    lon0 = math.floor((west + 180) / dlon) * dlon - 180
    lat0 = math.floor((south + 90) / dlat) * dlat - 90
    cols = int(math.ceil((east - lon0) / dlon))
    rows = int(math.ceil((north - lat0) / dlat))
    lines = []
    if cols + rows > MAX_LINES:
        return [], []
    for i in range(cols + 1):
        lon = lon0 + i * dlon
        if west <= lon <= east:
            lines.append(((south, lon), (north, lon)))
    for j in range(rows + 1):
        lat = lat0 + j * dlat
        if south <= lat <= north:
            lines.append(((lat, west), (lat, east)))
    labels = []
    if cols * rows > MAX_CELLS:
        return lines, labels
    for i in range(cols):
        for j in range(rows):
            lon, lat = lon0 + i * dlon, lat0 + j * dlat
            # at the top left corner of the part of the square on the map: seen also when the square goes on off it
            if lon < west and lon + dlon - west < label_w:
                continue  # moved in to the left edge, it would run into the next square's name
            if lat + dlat > north and north - lat < label_h:
                continue  # the same at the top edge
            labels.append((min(lat + dlat, north), max(lon, west), name(lat + dlat / 2, lon + dlon / 2, chars)))
    return lines, labels
