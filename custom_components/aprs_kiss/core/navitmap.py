"""Navit's map files (.bin, OpenStreetMap data): the reader. It knows nothing of tiles, pictures or colours.

Written from the documented format (https://navit.readthedocs.io, "Binfile"); none of Navit's code is in it.

- The file is a ZIP. Each entry holds the things of one square of the world; big things sit in big squares.
- The last entry, "index", leads to the others: a "submap" gives an entry's number, its box and for which levels of
  detail it is worth opening. Entries are found by number, never by name.
- An entry is a run of items in 32-bit little-endian integers: length, type, how many coordinate integers, the
  coordinates, then attributes (length, type, value).
- Coordinates are metres in the Mercator projection on a sphere of 6,371,000 m (not WGS84's 6,378,137).

A whole state is thousands of entries, a part of a continent millions: nothing is listed at the start. The entries of
the ZIP's directory are all of one size, so number n is found by counting.

Items are plain tuples of numbers and bytes, and stay so in the cache: Python's garbage collector soon stops looking at
those. Lists of points in there made it stop the whole app for tens of milliseconds, the radio link too.
"""

from __future__ import annotations

import collections
import math
import struct
import threading
import zlib
from collections.abc import Callable, Collection
from pathlib import Path

EARTH_RADIUS = 6371000.0
WORLD = math.pi * EARTH_RADIUS  # from the middle to each edge

SUBMAP = 0xC000001B
A_ENTRY = 0x00020009  # attributes of a submap: the entry's number …
A_ORDER = 0x00040001  # … and the levels of detail, two 16-bit numbers
A_LABEL = 0x00030002  # a town's or a place's name
A_TOWN = 0x0003000A
A_STREET = 0x0003000D

ENTRY_MAX = 64 << 20  # an entry unpacks to at most this (the largest seen: 17 MB)
CACHE_BYTES = 48 << 20  # of entries read, for the next squares of the map beside these
ITEM_BYTES = 250  # an item's tuple with its numbers, about
NOTHING: frozenset[int] = frozenset()  # only the submaps

# an item: type, west, south, east, north (metres), the entry's data, where its coordinates start and how many
# integers they are, where its attributes start and end
TYPE, X0, Y0, X1, Y1, DATA, COORDS, NCOORDS, ATTRS, END = range(10)
Item = tuple


class NavitError(Exception):
    """Not a Navit map, or a damaged one."""


# what a damaged file can cause on the way, besides our own error
_BROKEN = (OSError, OverflowError, ValueError, MemoryError, struct.error, zlib.error)


def to_metres(lat: float, lon: float) -> tuple[float, float]:
    lat = max(-89.9, min(89.9, lat))  # the poles are infinitely far away
    return math.radians(lon) * EARTH_RADIUS, math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * EARTH_RADIUS


def to_degrees(x: float, y: float) -> tuple[float, float]:
    return (math.degrees(2 * math.atan(math.exp(y / EARTH_RADIUS)) - math.pi / 2), math.degrees(x / EARTH_RADIUS))


_HEAD = struct.Struct("<iI").unpack_from
_ITEM = struct.Struct("<iIi4i").unpack_from


def points(item: Item) -> tuple[int, ...]:
    """An item's coordinates: x, y, x, y …"""
    return struct.unpack_from(f"<{item[NCOORDS]}i", item[DATA], item[COORDS] * 4)


def attribute(item: Item, *kinds: int) -> bytes | None:
    """The value of the first of these attributes the item has."""
    data, at, end = item[DATA], item[ATTRS], item[END]
    first, found = kinds[0], {}
    while at + 1 < end:
        length, kind = _HEAD(data, at * 4)
        if length < 1 or at + 1 + length > end:
            break
        if kind == first:
            return data[(at + 2) * 4:(at + 1 + length) * 4]
        if kind in kinds:
            found[kind] = data[(at + 2) * 4:(at + 1 + length) * 4]
        at += length + 1
    return next((found[k] for k in kinds if k in found), None) if found else None


def text(item: Item, *kinds: int) -> str:
    return (attribute(item, *kinds) or b"").split(b"\0", 1)[0].decode("utf-8", "replace").strip()


def _directory(file, size: int) -> tuple[int, int, int]:
    """Where the ZIP's directory starts, its length, and where its last entry starts in it."""
    tail_at = max(0, size - 65557)
    file.seek(tail_at)
    tail = file.read()
    end = tail.rfind(b"PK\x05\x06")
    if end < 0 or len(tail) - end < 22:
        raise NavitError("no ZIP directory")
    length, offset = struct.unpack_from("<II", tail, end + 12)
    if end >= 20 and tail[end - 20:end - 16] == b"PK\x06\x07":  # ZIP64: the real numbers are in another record
        at, = struct.unpack_from("<Q", tail, end - 12)
        file.seek(at)
        record = file.read(56)
        if len(record) < 56 or record[:4] != b"PK\x06\x06":
            raise NavitError("damaged ZIP64 directory")
        length, offset = struct.unpack_from("<QQ", record, 40)
    if offset + length > size or length < 46:
        raise NavitError("damaged ZIP directory")
    file.seek(offset + max(0, length - 1024))
    last = file.read(min(1024, length))
    at = last.rfind(b"PK\x01\x02")
    if at < 0 or last[at + 28:at + 30] != b"\x05\x00" or last[at + 46:at + 51] != b"index":  # not "index.html"
        raise NavitError("no index: not a Navit map")
    return offset, length, max(0, length - 1024) + at


def is_navit(path: str | Path) -> bool:
    """A ZIP whose last entry is "index" (reads only its end)."""
    try:
        with open(path, "rb") as file:
            if file.read(2) != b"PK":
                return False
            _directory(file, file.seek(0, 2))
            return True
    except (*_BROKEN, NavitError):
        return False


class NavitFile:
    def __init__(self, path: str | Path, cache_bytes: int = CACHE_BYTES) -> None:
        self.path = Path(path)
        self._limit = cache_bytes
        self._cache: collections.OrderedDict[tuple, tuple[tuple, int]] = collections.OrderedDict()
        self._cached = 0
        self._lock = threading.RLock()
        self._file = open(path, "rb")  # noqa: SIM115 - kept open while the map is used
        try:
            self._size = self._file.seek(0, 2)
            self._dir, length, last = _directory(self._file, self._size)
            self._file.seek(self._dir)
            head = self._file.read(46)
            if head[:4] != b"PK\x01\x02":
                raise NavitError("damaged ZIP directory")
            self._stride = 46 + sum(struct.unpack_from("<HHH", head, 28))
            if last % self._stride:
                raise NavitError("the entries of the ZIP's directory differ in size")
            self.root = last // self._stride
            self.entry(self.root, NOTHING)  # readable at all?
            self.bounds = self._bounds()
        except _BROKEN as err:
            self._file.close()
            raise NavitError(str(err)) from err
        except BaseException:
            self._file.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._file.close()
            self._cache.clear()
            self._cached = 0

    def _unpacked(self, number: int) -> bytes:
        if not 0 <= number <= self.root:
            raise NavitError(f"no entry {number}")
        self._file.seek(self._dir + number * self._stride)
        head = self._file.read(self._stride)
        if head[:4] != b"PK\x01\x02":
            raise NavitError("damaged ZIP directory")
        method, = struct.unpack_from("<H", head, 10)
        packed, size, name, extra = struct.unpack_from("<IIHH", head, 20)
        offset, = struct.unpack_from("<I", head, 42)
        at, stop = 46 + name, 46 + name + extra
        while at + 4 <= stop:  # ZIP64: only the numbers that did not fit, in this order
            kind, length = struct.unpack_from("<HH", head, at)
            if kind == 1:
                big = iter(struct.unpack_from(f"<{length // 8}Q", head, at + 4))
                size = next(big, size) if size == 0xFFFFFFFF else size
                packed = next(big, packed) if packed == 0xFFFFFFFF else packed
                offset = next(big, offset) if offset == 0xFFFFFFFF else offset
            at += 4 + length
        if size > ENTRY_MAX or packed > ENTRY_MAX:
            raise NavitError(f"entry {number} is too large")
        self._file.seek(offset)
        local = self._file.read(30)
        if local[:4] != b"PK\x03\x04":
            raise NavitError(f"entry {number} is not where it should be")
        self._file.seek(sum(struct.unpack_from("<HH", local, 26)), 1)
        data = self._file.read(packed)
        if method == 8:
            data = zlib.decompressobj(-15).decompress(data, ENTRY_MAX)
        elif method != 0:
            raise NavitError(f"compression {method}")
        if len(data) != size:
            raise NavitError(f"entry {number} is cut short")
        return data

    def entry(self, number: int, types: frozenset[int]) -> tuple[Item, ...]:
        """The items of these types in one entry, and its submaps. Kept by types too: most items of a town are
        buildings and footpaths, and leaving them out while reading is what makes the other zooms fast."""
        key = (number, types)
        with self._lock:
            if self._file.closed:
                raise NavitError("closed")
            kept = self._cache.get(key)
            if kept is not None:
                self._cache.move_to_end(key)
                return kept[0]
            try:
                data = self._unpacked(number)
                found = tuple(self._items(data, types))
            except _BROKEN as err:
                raise NavitError(f"entry {number}: {err}") from err
            # the items hold on to their entry's data; without any it is gone
            size = ITEM_BYTES * (len(found) + 1) + (len(data) if found else 0)
            self._cache[key] = found, size
            self._cached += size
            while self._cached > self._limit and len(self._cache) > 1:
                self._cached -= self._cache.popitem(last=False)[1][1]
            return found

    @staticmethod
    def _items(data: bytes, types: frozenset[int]) -> list[Item]:
        total, wanted = len(data) // 4, types | {SUBMAP}
        padded, signed = data + bytes(16), memoryview(data)[:len(data) // 4 * 4].cast("i")
        at, out = 0, []
        while at + 3 <= total:
            length, kind, count, x, y, x2, y2 = _ITEM(padded, at * 4)  # with the first two points, if there are two
            end = at + length + 1
            if length < 2 or end > total or count < 0 or count & 1 or at + 3 + count > end:
                raise NavitError("damaged item")
            if count and kind in wanted:
                start = at + 3
                if count == 4:  # most streets are cut into pieces of two points
                    if x > x2:
                        x, x2 = x2, x
                    if y > y2:
                        y, y2 = y2, y
                    out.append((kind, x, y, x2, y2, data, start, 4, start + 4, end))
                elif count == 2:
                    out.append((kind, x, y, x, y, data, start, 2, start + 2, end))
                else:
                    xs, ys = signed[start:start + count:2].tolist(), signed[start + 1:start + count:2].tolist()
                    out.append((kind, min(xs), min(ys), max(xs), max(ys), data, start, count, start + count, end))
            at = end
        return out

    @staticmethod
    def _submap(item: Item) -> tuple[int, int, int]:
        number, order = attribute(item, A_ENTRY), attribute(item, A_ORDER)
        if number is None or order is None or len(number) < 4 or len(order) < 4:
            raise NavitError("damaged submap")
        return (*struct.unpack_from("<i", number), *struct.unpack_from("<HH", order))

    def items(self, box: tuple[float, float, float, float], order: int, types: Collection[int],
              between: Callable[[], None] = lambda: None) -> list[Item]:
        """The items of these types touching the box (west, south, east, north in metres), at a level of detail
        (0 the world … 18 everything). between is called after every entry read."""
        x0, y0, x1, y1 = box
        types = frozenset(types)
        out, todo, seen = [], [self.root], {self.root}
        while todo:
            here = [i for i in self.entry(todo.pop(), types)
                    if i[1] <= x1 and i[3] >= x0 and i[2] <= y1 and i[4] >= y0]
            for item in here:
                if item[0] == SUBMAP:
                    number, least, most = self._submap(item)
                    if least <= order <= most and number not in seen:
                        seen.add(number)
                        todo.append(number)
            out += [i for i in here if i[0] != SUBMAP]
            between()
        return out

    def _bounds(self, small: float = 120_000.0) -> tuple[float, float, float, float]:
        """West, south, east, north in degrees. The index names squares much larger than what is in them: followed
        down to squares of this many metres, only where they reach past what is known already. The larger ones count
        only in a map without any small ones."""
        x0 = y0 = math.inf
        x1 = y1 = -math.inf
        todo, seen, large = [self.root], {self.root}, []
        while todo:
            nested = []
            for item in self.entry(todo.pop(), NOTHING):
                if item[1] >= x0 and item[2] >= y0 and item[3] <= x1 and item[4] <= y1:
                    continue
                if item[3] - item[1] > small:
                    number = self._submap(item)[0]
                    if number not in seen:
                        seen.add(number)
                        nested.append(number)
                        large.append(item)
                    continue
                x0, y0, x1, y1 = min(x0, item[1]), min(y0, item[2]), max(x1, item[3]), max(y1, item[4])
            todo += nested
        if x0 > x1:
            if not large:
                raise NavitError("empty")
            x0, y0 = min(i[1] for i in large), min(i[2] for i in large)
            x1, y1 = max(i[3] for i in large), max(i[4] for i in large)
        south, west = to_degrees(max(x0, -WORLD), max(y0, -WORLD))
        north, east = to_degrees(min(x1, WORLD), min(y1, WORLD))
        return west, south, east, north
