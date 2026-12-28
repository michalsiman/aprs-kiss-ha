"""Map files the user imports for the offline map: a better (topographic, …) map than the bundled one.

Raster tile maps in open formats, from wherever the user gets them (made with MOBAC, QGIS, GDAL,
MapTiler, bought, …):

- MBTiles (.mbtiles): tiles in an SQLite file, the most common one;
- PMTiles (.pmtiles): tiles in one plain file, version 3;
- SQLiteDB (.sqlitedb): the RMaps format used by OsmAnd and Locus;
- a ZIP of tile pictures, z/x/y.png (osmdroid / MOBAC "OSMdroid ZIP", any folder above z is fine),
  and the same as a folder (what a 7z of tiles becomes once unpacked).

The pictures can be PNG, JPEG or WebP. Vector tiles (vector MBTiles/PMTiles, Mapsforge .map) are not
supported: they need a renderer the app does not have. One kind of vector map it draws itself: Navit's map
files (.bin, OpenStreetMap data; navitdraw).

The map library loads tiles from an address, so a small web server on 127.0.0.1 hands them out; it
only reads from the files and is reachable from this device only.
"""

from __future__ import annotations

import contextlib
import errno
import gzip
import logging
import math
import re
import selectors
import shutil
import socket
import sqlite3
import struct
import subprocess
import threading
import time
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import aprsdos, navitmap

_LOGGER = logging.getLogger(__name__)

MAP_SUFFIXES = (".mbtiles", ".pmtiles", ".sqlitedb")
ARCHIVE_SUFFIXES = (".zip", ".7z")
PICTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}


class MapError(Exception):
    """A file that is not a map the app can show; the message says why (in English, for the log)."""

    def __init__(self, code: str, detail: str = "", temporary: bool = False) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code  # "vector", "unknown", "empty", "no7z", "missing", "read"
        self.temporary = temporary  # the file may well open in a moment


TEMPORARY = {errno.EMFILE, errno.ENFILE, errno.EAGAIN, errno.EINTR, errno.EBUSY, errno.ETIMEDOUT,
             errno.EDEADLK}  # the last one: a file in iCloud that is still being fetched


def read_error(err: Exception) -> MapError:
    """What went wrong with reading a file, as a MapError."""
    if isinstance(err, FileNotFoundError):
        return MapError("missing", str(err))
    # SQLite says only this when there are too many open files; that the file is there was seen before
    temporary = (isinstance(err, OSError) and err.errno in TEMPORARY
                 or isinstance(err, sqlite3.OperationalError)
                 and any(text in str(err) for text in ("unable to open", "locked", "disk I/O")))
    return MapError("read", str(err), temporary)


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"\xff\xd8"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


@dataclass
class TileSource:
    path: Path
    name: str = ""
    fmt: str = "png"
    min_zoom: int = 0
    max_zoom: int = 18
    bounds: tuple[float, float, float, float] | None = None  # west, south, east, north
    attribution: str = ""
    stamp: tuple | None = None  # the file as it was when opened (file_stamp)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    drawn = False  # a street map the app draws itself: in the automatic order under the picture maps

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        raise NotImplementedError

    def close(self) -> None:
        """Takes the lock where a file is kept open: a tile may be being read from it in another thread, and closing
        an SQLite file under it crashes the whole app."""

    def describe(self) -> str:
        return f"{self.title()} ({self.details()})"

    def title(self) -> str:
        return self.name or self.path.name

    def details(self) -> str:
        return f"zoom {self.min_zoom}–{self.max_zoom}"


def _bounds(text: str | None) -> tuple[float, float, float, float] | None:
    try:
        w, s, e, n = (float(v) for v in str(text).split(","))
    except (TypeError, ValueError):
        return None
    if -180 <= w < e <= 180 and -90 <= s < n <= 90:
        return w, s, e, n
    return None


def _check_format(fmt: str | None, sample: bytes | None) -> str:
    fmt = (fmt or "").lower().strip()
    if fmt in ("pbf", "mvt", "vector"):
        raise MapError("vector")
    if fmt in MIME:
        return "jpg" if fmt == "jpeg" else fmt
    found = sniff(sample or b"")
    if found:
        return found
    if sample and (sample[:2] == b"\x1f\x8b" or sample[:1] == b"\x1a"):
        raise MapError("vector")  # gzipped protobuf: vector tiles
    raise MapError("unknown", f"tile format {fmt!r}")


def _sqlite_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)


class MBTiles(TileSource):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.db = _sqlite_ro(path)
        try:
            try:
                meta = dict(self.db.execute("SELECT name, value FROM metadata").fetchall())
            except sqlite3.Error:
                meta = {}
            row = self.db.execute("SELECT tile_data FROM tiles WHERE tile_data IS NOT NULL LIMIT 1").fetchone()
            if row is None:
                raise MapError("empty")
            self.fmt = _check_format(meta.get("format"), bytes(row[0]))
            self.name = meta.get("name") or path.stem
            self.attribution = re.sub(r"<[^>]+>", "", meta.get("attribution") or "")
            lo, hi = self.db.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
            if lo is None or hi is None:
                raise MapError("empty")
            self.min_zoom, self.max_zoom = int(lo), int(hi)
            self.bounds = _bounds(meta.get("bounds"))
        except BaseException:
            self.db.close()
            raise

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        with self._lock:  # MBTiles rows count from the bottom (TMS)
            row = self.db.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                                  (z, x, (1 << z) - 1 - y)).fetchone()
        return bytes(row[0]) if row else None

    def close(self) -> None:
        with self._lock:
            self.db.close()


class SQLiteDB(TileSource):
    """RMaps/OsmAnd/Locus: tiles(x, y, z, s, image) where z is 17 - zoom, unless OsmAnd's info table
    says the numbering is plain ("tilenumbering" not BigPlanet)."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.db = _sqlite_ro(path)
        try:
            self.inverted, self.flip_y = True, False
            with contextlib.suppress(sqlite3.Error):
                cur = self.db.execute("SELECT * FROM info LIMIT 1")
                names = [d[0].lower() for d in cur.description]
                info = dict(zip(names, cur.fetchone() or ()))
                if "tilenumbering" in info:
                    self.inverted = str(info["tilenumbering"] or "").lower() in ("bigplanet", "")
                self.flip_y = str(info.get("inverted_y") or "0") not in ("0", "", "false")
            row = self.db.execute("SELECT image FROM tiles WHERE image IS NOT NULL LIMIT 1").fetchone()
            if row is None:
                raise MapError("empty")
            self.fmt = _check_format(None, bytes(row[0]))
            self.name = path.stem
            lo, hi = self.db.execute("SELECT MIN(z), MAX(z) FROM tiles").fetchone()
            if lo is None or hi is None:
                raise MapError("empty")
            self.min_zoom, self.max_zoom = sorted((self._zoom(int(lo)), self._zoom(int(hi))))
        except BaseException:
            self.db.close()
            raise

    def _zoom(self, stored: int) -> int:
        return 17 - stored if self.inverted else stored

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        if self.flip_y:
            y = (1 << z) - 1 - y
        with self._lock:
            row = self.db.execute("SELECT image FROM tiles WHERE x=? AND y=? AND z=?",
                                  (x, y, self._zoom(z))).fetchone()  # 17 - z is its own inverse
        return bytes(row[0]) if row else None

    def close(self) -> None:
        with self._lock:
            self.db.close()


def zxy_to_tileid(z: int, x: int, y: int) -> int:
    """PMTiles v3 tile id: the tiles of all lower zooms, then the Hilbert curve position."""
    acc = ((1 << (z * 2)) - 1) // 3
    a = z - 1
    while a >= 0:
        s = 1 << a
        rx, ry = s & x, s & y
        acc += ((3 * rx) ^ ry) << a
        if ry == 0:
            if rx != 0:
                x, y = s - 1 - x, s - 1 - y
            x, y = y, x
        a -= 1
    return acc


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, pos
        shift += 7


def _directory(data: bytes) -> list[tuple[int, int, int, int]]:
    """[(tile_id, run_length, length, offset)]"""
    n, pos = _varint(data, 0)
    ids, runs, lengths, offsets = [], [], [], []
    last = 0
    for _ in range(n):
        v, pos = _varint(data, pos)
        last += v
        ids.append(last)
    for target in (runs, lengths):
        for _ in range(n):
            v, pos = _varint(data, pos)
            target.append(v)
    for i in range(n):
        v, pos = _varint(data, pos)
        offsets.append(offsets[i - 1] + lengths[i - 1] if v == 0 and i > 0 else v - 1)
    return list(zip(ids, runs, lengths, offsets))


class PMTiles(TileSource):
    TYPES = {1: "mvt", 2: "png", 3: "jpg", 4: "webp", 5: "avif"}

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.file = open(path, "rb")  # noqa: SIM115 - kept open while the map is used
        try:
            head = self.file.read(127)
            if len(head) < 127 or head[:7] != b"PMTiles" or head[7] != 3:
                raise MapError("unknown", "not PMTiles version 3")
            (self.root_off, self.root_len, meta_off, meta_len, self.leaf_off, _leaf_len, self.data_off,
             _data_len) = struct.unpack_from("<8Q", head, 8)
            self.internal, self.tile_comp, kind = head[97], head[98], head[99]
            if kind not in (2, 3, 4):
                raise MapError("vector" if kind == 1 else "unknown", f"tile type {kind}")
            self.fmt = self.TYPES[kind]
            self.min_zoom, self.max_zoom = head[100], head[101]
            w, s, e, n = (v / 1e7 for v in struct.unpack_from("<4i", head, 102))
            self.bounds = _bounds(f"{w},{s},{e},{n}")
            self.name = path.stem
            with contextlib.suppress(Exception):
                import json
                meta = json.loads(self._read(meta_off, meta_len, self.internal) or b"{}")
                self.name = meta.get("name") or self.name
                self.attribution = re.sub(r"<[^>]+>", "", meta.get("attribution") or "")
            self._dirs: dict[tuple[int, int], list] = {}
        except BaseException:
            self.file.close()
            raise

    def _read(self, offset: int, length: int, compression: int = 1) -> bytes:
        with self._lock:
            self.file.seek(offset)
            data = self.file.read(length)
        if compression == 2:
            return gzip.decompress(data)
        if compression not in (0, 1):
            raise MapError("unknown", f"compression {compression}")
        return data

    def _dir(self, offset: int, length: int) -> list:
        key = (offset, length)
        with self._lock:
            cached = self._dirs.get(key)
        if cached is not None:
            return cached
        entries = _directory(self._read(offset, length, self.internal))
        with self._lock:
            if len(self._dirs) > 64:
                self._dirs.clear()
            self._dirs[key] = entries
            return entries

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        tid = zxy_to_tileid(z, x, y)
        offset, length = self.root_off, self.root_len
        for _depth in range(4):
            entries = self._dir(offset, length)
            lo, hi, found = 0, len(entries) - 1, None
            while lo <= hi:  # the last entry with tile_id <= tid
                mid = (lo + hi) // 2
                if entries[mid][0] <= tid:
                    found, lo = entries[mid], mid + 1
                else:
                    hi = mid - 1
            if found is None:
                return None
            start, run, size, off = found
            if run == 0:  # a leaf directory
                offset, length = self.leaf_off + off, size
                continue
            if tid >= start + run:
                return None
            return self._read(self.data_off + off, size, self.tile_comp)
        return None

    def close(self) -> None:
        with self._lock:
            self.file.close()


_TILE_PATH = re.compile(r"(?:^|.*/)(\d{1,2})/(\d+)/(\d+)\.(png|jpe?g|webp)(?:\.tile)?$", re.IGNORECASE)


def _tile_index(names) -> tuple[dict[tuple[int, int, int], str], str]:
    index, fmt = {}, ""
    for name in names:
        m = _TILE_PATH.match(name.replace("\\", "/"))
        if m:
            z, x, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if z <= 24 and x < (1 << z) and y < (1 << z):
                index[(z, x, y)] = name
                fmt = fmt or m.group(4).lower()
    if not index:
        raise MapError("empty")
    return index, ("jpg" if fmt == "jpeg" else fmt)


def _bounds_of(index) -> tuple[float, float, float, float] | None:
    top = max(z for z, _, _ in index)
    xs = [x for z, x, _ in index if z == top]
    ys = [y for z, _, y in index if z == top]
    n = 1 << top

    def lat(y: float) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))

    return _bounds(f"{min(xs) / n * 360 - 180},{lat(max(ys) + 1)},{(max(xs) + 1) / n * 360 - 180},{lat(min(ys))}")


class ZipTiles(TileSource):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.zip = zipfile.ZipFile(path)
        try:
            self.index, self.fmt = _tile_index(self.zip.namelist())
            zooms = [z for z, _, _ in self.index]
            self.min_zoom, self.max_zoom = min(zooms), max(zooms)
            self.bounds = _bounds_of(self.index)
            self.name = path.stem
        except BaseException:
            self.zip.close()
            raise

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        name = self.index.get((z, x, y))
        if name is None:
            return None
        with self._lock:
            return self.zip.read(name)

    def close(self) -> None:
        with self._lock:
            self.zip.close()


class FolderTiles(TileSource):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        names = [str(p.relative_to(path)) for p in path.rglob("*") if p.suffix.lower() in PICTURE_SUFFIXES]
        self.index, self.fmt = _tile_index(names)
        zooms = [z for z, _, _ in self.index]
        self.min_zoom, self.max_zoom = min(zooms), max(zooms)
        self.bounds = _bounds_of(self.index)
        self.name = path.name

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        name = self.index.get((z, x, y))
        return (self.path / name).read_bytes() if name else None


def open_source(path: str | Path) -> TileSource:
    path = Path(path)
    try:
        if path.is_dir():
            return FolderTiles(path)
        with open(path, "rb") as f:
            head = f.read(16)
        if head.startswith(b"PMTiles"):
            return PMTiles(path)
        if head.startswith(b"SQLite format 3"):
            db = _sqlite_ro(path)
            try:
                tables = {r[0].lower() for r in db.execute("SELECT name FROM sqlite_master")}
                cols = {r[1].lower() for r in db.execute("PRAGMA table_info(tiles)")}
            finally:
                db.close()
            if "tile_data" in cols or "map" in tables:
                return MBTiles(path)
            if "image" in cols:
                return SQLiteDB(path)
            raise MapError("unknown", "SQLite without tiles")
        if head.startswith(b"PK"):
            if navitmap.is_navit(path):
                from .navitdraw import NavitTiles  # noqa: PLC0415 - it needs this module
                return NavitTiles(path)
            return ZipTiles(path)
    except MapError:
        raise
    except (OSError, sqlite3.Error, zipfile.BadZipFile, struct.error, ValueError, IndexError) as err:
        raise read_error(err) from err
    raise MapError("unknown", path.suffix)


OPEN_AGAIN = (0.2, 0.5, 1.0)  # seconds before each new try


def open_all(paths: list, open_one: Callable) -> list:
    """For each path what open_one returns, or its MapError. The ones that failed for a reason that passes (too many
    open files while the map asks for a screen of tiles, …) are tried again, up to about two seconds."""
    def attempt(path):
        try:
            return open_one(path)
        except MapError as err:
            return err

    results = [attempt(path) for path in paths]
    for wait in OPEN_AGAIN:
        again = [i for i, r in enumerate(results) if isinstance(r, MapError) and r.temporary]
        if not again:
            break
        time.sleep(wait)
        for i in again:
            results[i] = attempt(paths[i])
    return results


def file_stamp(path: str | Path) -> tuple | None:
    """Changes when the file is replaced or written to; None: it cannot be told."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


# ─── importing: what is picked becomes one or more map paths ──────────────────


def _seven_zip() -> str | None:
    for name in ("7z", "7zz", "7za", r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe",
                 "/opt/homebrew/bin/7zz", "/usr/local/bin/7zz", "/opt/homebrew/bin/7z", "/usr/local/bin/7z"):
        found = shutil.which(name) or (name if Path(name).is_file() else None)
        if found:
            return found
    return None


def _free_name(folder: Path, name: str) -> Path:
    target = folder / name
    stem, suffix, n = target.stem, target.suffix, 2
    while target.exists():
        target = folder / f"{stem}-{n}{suffix}"
        n += 1
    return target


def _maps_in(folder: Path) -> list[Path]:
    found = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in MAP_SUFFIXES)
    if found:
        return found
    with contextlib.suppress(MapError):
        FolderTiles(folder)
        return [folder]
    return []


def import_file(source: str | Path, maps_dir: Path, keep_in_place: bool) -> list[Path]:
    """Make a picked file usable as maps; the paths to open. Raises MapError.

    keep_in_place: on a computer a map file is used where it is (no copy of gigabytes); on a phone
    the picker hands over its own temporary copy, which is moved into the app's folder.
    An archive with map files in it is unpacked into maps_dir; a ZIP of tile pictures is used as it is.
    """
    source = Path(source)
    maps_dir.mkdir(parents=True, exist_ok=True)
    suffix = source.suffix.lower()

    def keep(path: Path) -> Path:
        if keep_in_place:
            return path
        target = _free_name(maps_dir, path.name)
        shutil.move(str(path), target)
        return target

    if aprsdos.is_dos_map(source):  # an APRSdos vector map: checked here, drawn by the app (not as tiles)
        try:
            aprsdos.load(source)
        except aprsdos.DosMapError as err:
            raise MapError("read", str(err)) from err
        return [keep(source)]

    if suffix == ".7z":
        tool = _seven_zip()
        if tool is None:
            raise MapError("no7z")
        out = _free_name(maps_dir, source.stem)
        out.mkdir()
        result = subprocess.run([tool, "x", "-y", f"-o{out}", str(source)], capture_output=True, timeout=3600)
        if result.returncode != 0:
            shutil.rmtree(out, ignore_errors=True)
            raise MapError("read", result.stderr.decode(errors="replace")[-300:])
        found = _maps_in(out)
        if not found:
            shutil.rmtree(out, ignore_errors=True)
            raise MapError("empty")
        for path in found:
            open_source(path).close()  # raises for what cannot be shown
        if not keep_in_place:
            with contextlib.suppress(OSError):
                source.unlink()
        return found

    if suffix == ".zip":
        try:
            with zipfile.ZipFile(source) as z:
                inner = [n for n in z.namelist() if Path(n).suffix.lower() in MAP_SUFFIXES and not n.endswith("/")]
                dos = [n for n in z.namelist() if aprsdos.is_dos_map(n) and not n.endswith("/")]
                if dos and not inner:  # a set of APRSdos maps: each one readable, or none taken
                    out = _free_name(maps_dir, source.stem)
                    out.mkdir()
                    found = []
                    for name in dos:
                        target = _free_name(out, Path(name).name)
                        with z.open(name) as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        try:
                            aprsdos.load(target)
                        except aprsdos.DosMapError:
                            target.unlink(missing_ok=True)  # MAPLIST and other files called .MAP: left out
                            continue
                        found.append(target)
                    if not found:
                        shutil.rmtree(out, ignore_errors=True)
                        raise MapError("empty")
                    if not keep_in_place:
                        source.unlink(missing_ok=True)
                    return found
                if inner:
                    found = []
                    for name in inner:
                        target = _free_name(maps_dir, Path(name).name)
                        with z.open(name) as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst, 1 << 20)
                        try:
                            open_source(target).close()
                        except MapError:
                            target.unlink(missing_ok=True)
                            raise
                        found.append(target)
                    if not keep_in_place:
                        source.unlink(missing_ok=True)
                    return found
        except zipfile.BadZipFile as err:
            raise MapError("read", str(err)) from err
    open_source(source).close()  # a map file or a ZIP of tiles: check it can be shown
    return [keep(source)]


def moved_with_app(paths: list[str], maps_dir: Path) -> list[str]:
    """The imported maps where they are now. iOS may give the app's data folder another name with an update of the
    app (…/Application/<another ID>/…/data/maps): the files are there, the saved paths lead to the old one. A map
    that is not at its path and is in maps_dir under the same name is taken from there; every other path stays."""
    out = []
    for path in paths:
        old = Path(path)
        if not old.exists():
            parts = old.parts
            for i in range(1, len(parts) - 1):
                if parts[i - 1:i + 1] == (maps_dir.parent.name, maps_dir.name):
                    now = maps_dir.joinpath(*parts[i + 1:])
                    if ".." not in parts and now.exists():
                        path = str(now)
                        break
        if path not in out:
            out.append(path)
    return out


def remove_map(path: str | Path, maps_dir: Path) -> None:
    """Forget a map; delete it only when it lives in the app's own maps folder."""
    path = Path(path)
    with contextlib.suppress(ValueError, OSError):
        resolved = path.resolve()
        root = maps_dir.resolve()
        if resolved == root:
            return
        resolved.relative_to(root)
        if resolved.is_dir():
            shutil.rmtree(resolved, ignore_errors=True)
        else:
            resolved.unlink(missing_ok=True)
        parent = resolved.parent
        while parent != root and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent


# ─── the little web server the map reads the tiles from ──────────────────────


def _area(source: TileSource) -> float:
    if not source.bounds:
        return 360.0 * 180.0  # unknown: as if it covered the world
    w, s, e, n = source.bounds
    return (e - w) * (n - s)


def draw_order(sources: list[TileSource], auto: bool = True) -> list[int]:
    """In which order the maps are drawn, bottom first (the last one on top). The list's order is the user's:
    the first map is the most wanted, drawn on top. auto: the most detailed map on top instead – the one with
    the deepest zoom, then the smaller area – so where a detailed map has tiles it shows, and around it or
    zoomed out (each map is drawn only inside its bounds and from its least zoom) the broader one (issue #1).
    A street map drawn by the app comes under them all: it reaches the deepest zoom everywhere and would hide a
    topographic map chosen for a place."""
    by_user = list(range(len(sources)))[::-1]
    if not auto:
        return by_user
    return sorted(by_user, key=lambda i: (not sources[i].drawn, sources[i].max_zoom, -_area(sources[i]), -i))


OPEN_FILES = 4096
PORTS = 8  # the tiles come from this many ports in turn; see TileServer


def allow_more_open_files() -> None:
    """Macs, iPhones and iPads let an app open 256 files at once, connections included, and each tile takes two or
    three (both ends of the connection are in this app). A screen of tiles from two maps went over that: the last
    ones were hung up on, and the map library takes "connection closed" for a tile it cancelled itself – an empty
    square, no error and no second try. The system lets an app raise this for itself."""
    try:
        import resource  # noqa: PLC0415 - not on Windows, which has no such limit
    except ImportError:
        return
    with contextlib.suppress(ValueError, OSError):
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        wanted = OPEN_FILES if hard == resource.RLIM_INFINITY else min(OPEN_FILES, hard)
        if soft != resource.RLIM_INFINITY and soft < wanted:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))


class TileServer:
    """http://127.0.0.1:{s}/<key>/{z}/{x}/{y} for each open map; nothing else is served. {s} is one of the ports.

    Several ports, because the map asks for a whole screen of tiles at once, for every open map, and a Mac refuses
    connections past 128 waiting at one port, whatever the backlog asked for: more than that wait when the app is
    busy (starting), and the refused tiles stay missing."""

    def __init__(self) -> None:
        self.sources: dict[str, TileSource] = {}
        self._lock = threading.Lock()
        self._servers: list[ThreadingHTTPServer] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._generation = 0

    @property
    def ports(self) -> list[int]:
        if not self._servers:
            self._start()
        return [server.server_address[1] for server in self._servers]

    def _start(self) -> None:
        allow_more_open_files()
        sources = self.sources
        lock = self._lock

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = self.path.split("?")[0].strip("/").split("/")
                data, fmt = None, "png"
                with lock:
                    source = sources.get(parts[0]) if len(parts) == 4 else None
                if source is not None:
                    with contextlib.suppress(ValueError, OSError, sqlite3.Error, KeyError, zlib.error,
                                             zipfile.BadZipFile, EOFError, MapError, struct.error, IndexError):
                        z, x, y = int(parts[1]), int(parts[2]), int(parts[3].split(".")[0])
                        if 0 <= z <= 24 and x >= 0 and y >= 0:
                            data, fmt = source.tile(z, x, y), source.fmt
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", MIME.get(fmt, "application/octet-stream"))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")  # the web build asks from another port
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args) -> None:
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 128
            timeout = 0  # handle_request: _accept has waited already

            def handle_error(self, request, client_address) -> None:
                pass  # the map gave up on a tile (panned away): nothing to report

        self._servers = [Server(("127.0.0.1", 0), Handler) for _ in range(PORTS)]
        self._listen()

    def _listen(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept, name="aprs_kiss_tiles", daemon=True)
        self._thread.start()

    def _pause(self) -> None:
        """Stop accepting; the ports stay open and connections wait."""
        self._stop.set()
        if self._thread:
            self._thread.join()

    def _accept(self) -> None:
        with selectors.DefaultSelector() as selector:
            for server in self._servers:
                selector.register(server, selectors.EVENT_READ, server)
            while not self._stop.is_set():
                for key, _ in selector.select(0.5):
                    key.data.handle_request()

    def set_maps(self, paths: list[str]) -> tuple[list[tuple[str, TileSource]], list[tuple[str, MapError]]]:
        """Serve these maps; ([(url, source)], [(path, error)]). The ones open already stay open, at the same address
        (unless the file has changed), only those no longer in the list are closed: a map that works is not put at
        risk, nor loaded anew, because another one was added, removed or moved."""
        if not self._servers:
            self._start()
        with self._lock:
            old = dict(self.sources)
        kept: dict[int, str] = {}  # place in the list -> key
        free = {str(source.path): key for key, source in old.items()}
        for i, path in enumerate(paths):
            key = free.get(str(Path(path)))
            if key is not None and old[key].stamp is not None and old[key].stamp == file_stamp(path):
                kept[i] = key
                del free[str(Path(path))]
        gone = [key for key in old if key not in kept.values()]
        with self._lock:
            for key in gone:
                self.sources.pop(key, None)
            self._generation += 1
            generation = self._generation
        for key in gone:  # before the new ones are opened: their files are free again
            with contextlib.suppress(Exception):
                old[key].close()

        def open_new(path: str) -> TileSource:
            stamp = file_stamp(path)
            source = open_source(path)
            source.stamp = stamp
            return source

        new = [i for i in range(len(paths)) if i not in kept]
        results = dict(zip(new, open_all([paths[i] for i in new], open_new), strict=True))
        failed = [(paths[i], r) for i, r in results.items() if isinstance(r, MapError)]
        sources = {}
        for i in range(len(paths)):  # in the order of the list
            if i in kept:
                sources[kept[i]] = old[kept[i]]
            elif not isinstance(results[i], MapError):
                sources[f"m{generation}x{i}"] = results[i]
        with self._lock:
            self.sources.clear()
            self.sources.update(sources)
        return [(self._url(key), source) for key, source in sources.items()], failed

    def answers(self) -> bool:
        """Every port still takes connections."""
        for server in self._servers:
            try:
                socket.create_connection(server.server_address[:2], timeout=2).close()
            except OSError:
                return False
        return True

    def revive(self) -> list[tuple[str, TileSource]] | None:
        """iOS closes the ports of an app it has put to sleep, and they stay dead when the app goes on: every tile
        is refused from then on. If so, new ones for the maps, which stay open: [(url, source)]; None: all is well.
        The addresses are new too, so the map asks for the tiles that failed again."""
        if not self._servers or self.answers():
            return None
        self._pause()
        dead = self._servers
        self._start()  # then the old ones closed: there are always ports to tell the map
        for server in dead:
            with contextlib.suppress(OSError):
                server.server_close()
        with self._lock:
            self._generation += 1
            sources = {f"m{self._generation}x{i}": source for i, source in enumerate(self.sources.values())}
            self.sources.clear()
            self.sources.update(sources)
        return [(self._url(key), source) for key, source in sources.items()]

    @staticmethod
    def _url(key: str) -> str:
        return f"http://127.0.0.1:{{s}}/{key}/{{z}}/{{x}}/{{y}}"

    def close(self) -> None:
        self._pause()
        for server in self._servers:
            server.server_close()
        self._servers = []
        with self._lock:
            old = list(self.sources.values())
            self.sources.clear()
        for source in old:
            with contextlib.suppress(Exception):
                source.close()
