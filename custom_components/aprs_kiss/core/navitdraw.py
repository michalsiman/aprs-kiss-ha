"""Street maps drawn from Navit's map files (navitmap): the style, one table; the picture of a few tiles; and the
tiles as one more imported map (tilemaps.TileSource). Pillow draws; it is loaded with the first tile of such a map.

Never in the event loop: the tile server's threads take turns, one picture at a time.
"""

from __future__ import annotations

import collections
import functools
import io
import math
import sys
import threading
import time
import unicodedata
from pathlib import Path

from . import navitmap as nm
from .navitmap import WORLD
from .tilemaps import MapError, TileSource

PX = 512  # a tile's picture: two pixels for each of the map's, sharp on phones
MIN_ZOOM, MAX_ZOOM = 6, 17
FONT = Path(__file__).with_name("fonts") / "DejaVuSans.ttf"
CREDIT = "© OpenStreetMap contributors"

# ─── the style ───────────────────────────────────────────────────────────────
AREAS = [
    # Navit's kinds                                               colour     from zoom
    ((0xC0000004,),                                               "#e6e2dc", 6),   # built-up
    ((0xC0000046, 0xC0000007, 0xC0000011),                        "#ece2dd", 11),  # shops, industry, campus
    ((0xC0000002,),                                               "#c8dfb4", 8),   # wood
    ((0xC000000A, 0xC0000010, 0xC0000005),                        "#cdebb0", 10),  # park, golf, cemetery
    ((0xC0000006,),                                               "#e9e9e9", 15),  # car park
    ((0xC0000003, 0xC0000065, 0xC0000052),                        "#aad3df", 6),   # water
    ((0xC000001C,),                                               "#d5cbc2", 15),  # building: over all the others
]
LINES = [  # the lesser drawn first
    # Navit's kinds                       colour   width  from zoom  names from zoom (roads only; 0: not a road)
    ((0x80000049,),                       "#aad3df", 1.0, 14, 0),   # stream
    ((0x80000005, 0x80000048),            "#aad3df", 1.6, 11, 0),   # canal
    ((0x80000047,),                       "#aad3df", 3.0, 8, 0),    # river
    ((0x80000074,),                       "#c0a8cf", 0.8, 9, 0),    # county
    ((0x80000003,),                       "#9e7bb5", 1.6, 6, 0),    # state
    ((0x8000002F,),                       "#e0a090", 0.8, 16, 0),   # footpath
    ((0x80000004,),                       "#888888", 1.1, 10, 0),   # railway
    ((0x80000028, 0x80000017),            "#ffffff", 1.3, 15, 17),  # service
    ((0x80000007, 0x80000041),            "#ffffff", 2.0, 13, 14),  # residential
    ((0x80000008, 0x8000000D),            "#ffffff", 2.4, 11, 14),  # local
    ((0x80000009, 0x8000000E),            "#f2ee9e", 3.0, 10, 14),  # tertiary
    ((0x8000000A, 0x8000000F),            "#fcd6a4", 3.4, 8, 14),   # secondary
    ((0x8000000B, 0x80000010),            "#f9b29c", 3.8, 7, 14),   # primary
    ((0x80000013,),                       "#e892a2", 2.5, 11, 17),  # ramp
    ((0x8000000C, 0x80000012, 0x80000011), "#e892a2", 4.6, 6, 14),  # motorway
]
GROUND = "#f2efe9"
EDGE = "#b9b3aa"  # beside the roads
TEXT, HALO = "#333333", "#ffffff"  # the letters, and around them
LONG = 1000  # points: from here on an area's outline is worth a look for those it can do without
EDGES = 13  # from this zoom the roads have edges
# zoom: the smallest towns named, by the number in Navit's kind 0x00010001 (nobody) … 0x00010017 (ten million)
TOWNS = {6: 18, 7: 17, 8: 15, 9: 14, 10: 12, 11: 11, 12: 9, 13: 1}
DETAIL = {13: 11, 12: 9, 11: 8}  # zoom: how much of the file is read (the order for navitmap.NavitFile.items)
CITY = 15  # towns from this number on have larger letters
CITY_SIZE, TOWN_SIZE, STREET_SIZE = 26, 22, 19
APART_X, APART_Y = 14, 5  # pixels kept free between names
MOST_NAMES = 7  # for each tile: in a city the larger roads, in the country the small ones too

TOWN_KINDS = range(0x00010000, 0x00010018)
_BUILDING = len(AREAS) - 1
_AREA = {kind: (i, *row[1:]) for i, row in enumerate(AREAS) for kind in row[0]}
_LINE = {kind: (i, *row[1:]) for i, row in enumerate(LINES) for kind in row[0]}

# A picture has one byte for each pixel, the number of its colour here: a third of the work of full colours, in
# drawing and even more in packing the PNG
_SHADES = 12  # from the halo's colour to the letters'
_GROUND, _EDGE, _AREA0 = 0, 1, 2
_LINE0 = _AREA0 + len(AREAS)
_TEXT0 = _LINE0 + len(LINES)


def _palette() -> list[int]:
    def rgb(colour: str) -> list[int]:
        return [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
    out = [rgb(c) for c in (GROUND, EDGE, *(row[1] for row in AREAS), *(row[1] for row in LINES))]
    out += [[round(h + (t - h) * i / (_SHADES - 1)) for h, t in zip(rgb(HALO), rgb(TEXT))] for i in range(_SHADES)]
    return [value for colour in out for value in colour]


_PALETTE = _palette()
_LETTERS = [_TEXT0 + round(v * (_SHADES - 1) / 255) for v in range(256)]  # how much of a pixel a letter covers: colour
_AROUND = [255 if v > 9 else 0 for v in range(256)]  # a letter's pixel within two pixels, after a blur of 5 × 5


def _shown(zoom: int) -> frozenset[int]:
    least = TOWNS.get(zoom, 0)
    return frozenset([k for k, row in _AREA.items() if row[2] <= zoom] + [k for k, row in _LINE.items() if row[3] <= zoom]
                     + [k for k in TOWN_KINDS if k - TOWN_KINDS[0] >= least])


_SHOWN = {zoom: _shown(zoom) for zoom in range(MIN_ZOOM, MAX_ZOOM + 1)}


# ─── names ───────────────────────────────────────────────────────────────────


@functools.lru_cache(maxsize=None)
def _font(size: int):
    from PIL import ImageFont  # noqa: PLC0415
    return ImageFont.truetype(str(FONT), size, layout_engine=ImageFont.Layout.BASIC)


@functools.lru_cache(maxsize=2000)
def _has(letter: str) -> bool:
    """The font has this letter, and it can stand by itself: Arabic, Hebrew or Hindi need more than one after the
    other from the left."""
    if letter.isspace() or letter < "\x7f":
        return True
    if unicodedata.bidirectional(letter) in ("R", "AL") or unicodedata.category(letter) == "Mc":
        return False
    font = _font(TOWN_SIZE)
    drawn, missing = font.getmask(letter), font.getmask("\U0010ffff")
    return drawn.size != missing.size or bytes(drawn) != bytes(missing)


@functools.lru_cache(maxsize=800)
def _box(name: str, size: int) -> tuple[int, int, int, int] | None:
    """A name's edges, from its middle; None: it cannot be drawn."""
    if not all(map(_has, name)):
        return None
    left, top, right, bottom = _font(size).getbbox(name, anchor="mm")
    return math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom)


@functools.lru_cache(maxsize=400)
def _sprite(name: str, size: int):
    """A name's picture with its halo, and where it covers the map: drawn once, for all tiles and zooms. 3 pixels
    larger than its box on each side."""
    from PIL import Image, ImageDraw, ImageFilter  # noqa: PLC0415
    left, top, right, bottom = _box(name, size)
    letters = Image.new("L", (right - left + 6, bottom - top + 6))
    ImageDraw.Draw(letters).text((3 - left, 3 - top), name, font=_font(size), fill=255, anchor="mm")
    return letters.point(_LETTERS), letters.filter(ImageFilter.BoxBlur(2)).point(_AROUND)


def _length(item: nm.Item) -> int:
    return item[3] - item[1] + item[4] - item[2]


def _town_names(towns: list, place) -> list[tuple]:
    """(rank, name, x, y, size): the lowest rank is the most wanted."""
    out = []
    for item in towns:
        name = nm.text(item, nm.A_LABEL, nm.A_TOWN)
        if name:
            number = item[0] - TOWN_KINDS[0]
            out.append(((0, -number, name, item[1], item[2]), name, *place(nm.points(item))[:2],
                        CITY_SIZE if number >= CITY else TOWN_SIZE))
    return out


def _street_names(roads: list, place, zoom: int, k: float) -> list[tuple]:
    """As _town_names. Each street once in each square of the size of a tile, at its longest piece there."""
    best: dict[tuple, tuple] = {}
    side = 2 * PX / k  # twice: the sum of two edges is twice the middle
    for row, _p, pieces in roads:
        if not 0 < row[4] <= zoom:
            continue
        # one look for a name in each road, at its longest piece: looking at every piece takes as long as drawing them
        item = pieces[0] if len(pieces) == 1 else max(pieces, key=_length)
        name = nm.attribute(item, nm.A_STREET)
        if name:
            _kind, x0, y0, x1, y1 = item[:5]
            square = (name, (x0 + x1) // side, (y0 + y1) // side)
            rank = (-row[0], x0 - x1 + y0 - y1, x0, y0)
            if square not in best or rank < best[square][0]:
                best[square] = (rank, item)
    out = []
    for rank, item in best.values():
        name = nm.text(item, nm.A_STREET)
        if name:
            p = place(nm.points(item))
            m = len(p) // 4 * 2
            px, py = p[m:m + 2] if len(p) > 4 else ((p[0] + p[2]) / 2, (p[1] + p[3]) / 2)
            out.append(((1, *rank[:2], name, *rank[2:]), name, px, py, STREET_SIZE))
    return out


def _put_names(image, wanted: list[tuple], size: int) -> list[tuple[str, int, int, int, int]]:
    """The names that have room, the most wanted first; none is cut by the picture's edge or covers another."""
    used: list[tuple[str, int, int, int, int]] = []
    most = MOST_NAMES * (size // PX) ** 2
    for _rank, name, px, py, points in sorted(wanted):
        if len(used) == most:
            break
        px, py = round(px), round(py)
        if any(u[1] - APART_X < px < u[3] + APART_X and u[2] - APART_Y < py < u[4] + APART_Y for u in used):
            continue  # its middle is taken: no need to measure it
        box = _box(name, points)
        if box is None:
            continue
        left, top, right, bottom = px + box[0], py + box[1], px + box[2], py + box[3]
        if left < 3 or top < 3 or right > size - 3 or bottom > size - 3:
            continue
        if any(left < u[3] + APART_X and right > u[1] - APART_X and top < u[4] + APART_Y and bottom > u[2] - APART_Y
               for u in used):
            continue
        letters, around = _sprite(name, points)
        image.paste(letters, (left - 3, top - 3), around)
        used.append((name, left, top, right, bottom))
    return used


# ─── the picture ─────────────────────────────────────────────────────────────


def _outline(q: tuple[int, ...], box: tuple[float, float, float, float], near: float) -> tuple[int, ...]:
    """An area's outline without the points that make no difference in the box. Pillow draws an area in one go and
    everything else in the app waits meanwhile: 0.1 s for a long shore on a slow phone. Points in a row that are all
    beyond the same side of the box can go, except the first and the last; then, of a shore that is still long, those
    less than near apart."""
    if len(q) < 2 * LONG:
        return q
    x0, y0, x1, y1 = box

    def spared(q: tuple[int, ...], step: int, outside: bool) -> tuple[int, ...]:
        xs, ys, out = q[0::2], q[1::2], []
        for i in range(0, len(xs), step):
            part_x, part_y = xs[i:i + step], ys[i:i + step]
            left, right, low, high = min(part_x), max(part_x), min(part_y), max(part_y)
            if (right < x0 or left > x1 or high < y0 or low > y1) if outside else right - left < near > high - low:
                out += (part_x[0], part_y[0], part_x[-1], part_y[-1]) if outside else (part_x[0], part_y[0])
            else:
                out += q[2 * i:2 * (i + step)]
        return tuple(out)

    q = spared(q, 32, True)
    return q if len(q) < 2 * LONG else spared(q, 4, False)


class Manners:
    """Called between two steps of a drawing: steps aside while the rest of the app is busy. Python runs one thread
    at a time, and a thread at work gets every other turn: what the event loop has to do would take twice as long
    beside a drawing. Whoever has to wait for a turn after a moment's sleep is not alone; the drawing then rests, a
    few times at most, so that it gets done under a steady load too."""

    WORK = .004  # s between two looks
    NAP = .0005  # the look
    ALONE = .002  # back from it within this time: nobody else is at work
    REST = .015
    RESTS = 12  # in a row
    # there the shortest sleep takes as long as a rest
    OFF = sys.platform == "win32" and sys.version_info < (3, 11)

    def __init__(self) -> None:
        self.next = 0.0

    def __call__(self) -> None:
        now = time.perf_counter()
        if now < self.next or self.OFF:
            return
        for _ in range(self.RESTS):
            time.sleep(self.NAP)
            back = time.perf_counter()
            if back - now < self.NAP + self.ALONE:
                break
            time.sleep(self.REST)
            now = time.perf_counter()
        self.next = time.perf_counter() + self.WORK


def _joined(lines: list, west: float, north: float, k: float, between=lambda: None) -> list[tuple]:
    """(row, [x, y, x, y …] in the picture, its pieces) for lines sorted by row. Navit cuts roads into short pieces,
    mostly one after the other in the file: put together again, which is a third of the lines to draw. Zoomed out most
    pieces are smaller than a pixel: points that close to the one before are left out."""
    out: list[tuple] = []
    last_row, end, p, pieces, near = None, None, [], [], 1 / k
    x = y = 0  # the last point kept, as in the file
    for n, (row, item) in enumerate(lines):
        if not n % 64:
            between()
        count = item[nm.NCOORDS]
        if count < 4:
            continue
        q = nm.points(item)
        if row is not last_row or q[:2] != end:
            x, y = q[:2]
            p, pieces = [(x - west) * k, (north - y) * k], []
            out.append((row, p, pieces))
            last_row = row
        pieces.append(item)
        end = q[-2:]
        if count == 4:  # most of them
            a, b = end
            if len(p) == 2 or not (-near < a - x < near and -near < b - y < near):
                p += (a - west) * k, (north - b) * k
                x, y = a, b
            continue
        last = len(q) - 2
        for at in range(2, last + 2, 2):
            a, b = q[at], q[at + 1]
            if -near < a - x < near and -near < b - y < near and (at < last or len(p) > 2):
                continue
            p += (a - west) * k, (north - b) * k
            x, y = a, b
    return out


def draw(file: nm.NavitFile, zoom: int, x: int, y: int, n: int = 1):
    """The picture of n × n tiles from tile x, y, and the names on it as (name, left, top, right, bottom); (None, [])
    where the map has nothing."""
    from PIL import Image, ImageDraw  # noqa: PLC0415
    side = 2 * WORLD / (1 << zoom)
    west, north = -WORLD + x * side, WORLD - y * side
    size, k = PX * n, PX / side
    box = west, north - n * side, west + n * side, north
    between = Manners()
    items = file.items(box, 18 if zoom >= 14 else DETAIL.get(zoom, max(1, zoom - 3)), _SHOWN[zoom], between)
    if not items:
        return None, []
    image = Image.new("L", (size, size), _GROUND)
    pen = ImageDraw.Draw(image)
    scale = PX / 256 * max(.4, min(1.6, (zoom - 6) / 8)) * .75

    def place(points: tuple[int, ...]) -> list[float]:
        """x, y, x, y … in the picture."""
        out: list[float] = list(points)
        out[0::2] = [(a - west) * k for a in out[0::2]]
        out[1::2] = [(north - b) * k for b in out[1::2]]
        return out

    areas, lines, towns = [], [], []
    for item in items:
        kind = item[0]
        if kind in _AREA:
            areas.append((_AREA[kind], item))
        elif kind in _LINE:
            lines.append((_LINE[kind], item))
        elif item[nm.NCOORDS] >= 2:
            towns.append(item)
    # the large ones first, so a pond in a wood shows; buildings over everything
    areas.sort(key=lambda a: (a[0][0] == _BUILDING, (a[1][1] - a[1][3]) * (a[1][4] - a[1][2])))
    for row, item in areas:
        between()
        if (item[3] - item[1]) * k > 1 and item[nm.NCOORDS] > 4:
            pen.polygon(place(_outline(nm.points(item), box, .5 / k)), fill=_AREA0 + row[0])
    lines.sort(key=lambda a: a[0][0])
    roads = _joined(lines, west, north, k, between)
    if zoom >= EDGES:
        for row, p, _pieces in roads:
            between()
            if row[4]:
                pen.line(p, fill=_EDGE, width=max(1, round((row[2] + 1.2) * scale)))
    for row, p, _pieces in roads:
        between()
        width = max(1, round(row[2] * scale))
        pen.line(p, fill=_LINE0 + row[0], width=width, joint="curve" if width > 6 and len(p) > 4 else None)
    names = _put_names(image, _town_names(towns, place) + _street_names(roads, place, zoom, k), size)
    image.putpalette(_PALETTE)
    return image, names


def _png(image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG", compress_level=1)
    return out.getvalue()


# ─── the tiles, as one more imported map ─────────────────────────────────────


class NavitTiles(TileSource):
    """One picture at a time, whatever the number of requests, and the newest request first: after a fast pan the
    tiles on the screen now come before those it has left."""

    drawn = True
    BLOCK = 2  # so many tiles each way in one picture, then cut up: names at the edges between them stay whole
    KEEP = 24 << 20  # bytes of finished tiles
    EMPTY = 100  # as many for a tile with nothing in it

    def __init__(self, path: Path) -> None:
        try:
            self.file = nm.NavitFile(path)
        except nm.NavitError as err:
            raise MapError("read", str(err)) from err
        super().__init__(path, name=Path(path).stem, min_zoom=MIN_ZOOM, max_zoom=MAX_ZOOM, bounds=self.file.bounds,
                         attribution=CREDIT)
        self._done: collections.OrderedDict[tuple, list[bytes | None]] = collections.OrderedDict()
        self._bytes = 0
        self._guard = threading.Lock()  # for all of these
        self._waiting: list[tuple[tuple, threading.Event]] = []  # the newest last
        self._busy = self._closed = False

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        if not MIN_ZOOM <= z <= MAX_ZOOM:
            return None
        n = self.BLOCK
        block, at = (z, x // n, y // n), (y % n) * n + x % n
        while True:
            with self._guard:
                if self._closed:
                    return None
                if block in self._done:
                    self._done.move_to_end(block)
                    return self._done[block][at]
                if not self._busy:
                    self._busy = True
                    break
                woken = threading.Event()
                self._waiting.append((block, woken))
            woken.wait()
        tiles = None
        try:
            tiles = self._draw(*block)
        except nm.NavitError as err:
            raise MapError("read", str(err)) from err
        finally:
            self._finished(block, tiles)
        return tiles[at]

    def _finished(self, block: tuple, tiles: list[bytes | None] | None) -> None:
        with self._guard:
            if tiles is not None:
                self._done[block] = tiles
                self._bytes += sum(len(t) if t else self.EMPTY for t in tiles)
                while self._bytes > self.KEEP and len(self._done) > 1:
                    self._bytes -= sum(len(t) if t else self.EMPTY for t in self._done.popitem(last=False)[1])
            self._busy = False
            # only those who wanted this picture and the newest of the others: a screenful of threads woken each time
            # would crowd out the event loop
            others = [w for w in self._waiting if w[0] != block]
            wake = [w for w in self._waiting if w[0] == block] + others[-1:]
            self._waiting = others[:-1]
        for _block, woken in wake:
            woken.set()

    def _draw(self, z: int, bx: int, by: int) -> list[bytes | None]:
        n = self.BLOCK
        image, _names = draw(self.file, z, bx * n, by * n, n)
        if image is None:
            return [None] * (n * n)
        return [_png(image.crop((i * PX, j * PX, (i + 1) * PX, (j + 1) * PX))) for j in range(n) for i in range(n)]

    def close(self) -> None:
        with self._guard:
            self._closed = True
            waiting, self._waiting = self._waiting, []
        for _block, woken in waiting:
            woken.set()
        self.file.close()  # waits for an entry being read; a drawing under way ends without a tile, or with its picture
