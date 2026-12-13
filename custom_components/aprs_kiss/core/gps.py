"""A GPS as the source of our position: a USB module (NMEA 0183 over a serial port) or gpsd.

Cheap modules (u-blox, VK-172, BU-353…) show up as a serial port and send NMEA sentences,
usually at 9600 or 4800 Bd. We read RMC (position, speed, course, validity) and GGA (fix
quality, satellites, altitude). With the speed set to 0 the reader tries the usual speeds
until it sees sentences with a good checksum.

gpsd (Linux, the Raspberry Pi, macOS through Homebrew) already owns the GPS and shares it over TCP,
by default on localhost:2947: GpsdReader asks it to WATCH in JSON and reads TPV (position, speed,
course, altitude, accuracy) and SKY (satellites used) reports.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import socket
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

_LOGGER = logging.getLogger(__name__)

BAUDRATES = (9600, 4800, 38400, 115200)  # tried in this order when the speed is automatic
DETECT_SECONDS = 3.0  # time to wait for a good sentence at one speed
FIX_MAX_AGE = 10.0  # seconds: an older fix is no fix
RECONNECT_SECONDS = 5.0


@dataclass
class GpsFix:
    latitude: float | None = None
    longitude: float | None = None
    altitude_m: float | None = None
    speed_kmh: float | None = None
    course: float | None = None
    satellites: int = 0
    quality: int = 0  # GGA fix quality: 0 none, 1 GPS, 2 DGPS…
    valid: bool = False  # RMC status A
    time: float = 0.0  # when it was received (our clock)
    accuracy_m: float | None = None  # the phone's estimate; NMEA modules leave it empty
    max_age: float = FIX_MAX_AGE

    def usable(self, now: float | None = None) -> bool:
        return (self.valid and self.latitude is not None and self.longitude is not None
                and (now or time.time()) - self.time <= self.max_age)


def checksum_ok(line: str) -> bool:
    """'$GPRMC,...*hh': XOR of everything between $ and * equals hh."""
    if not line.startswith("$") or "*" not in line:
        return False
    body, _, given = line[1:].partition("*")
    value = 0
    for ch in body:
        value ^= ord(ch)
    try:
        return value == int(given[:2], 16)
    except ValueError:
        return False


def _coord(value: str, hemi: str, degree_digits: int) -> float | None:
    if not value or not hemi:
        return None
    try:
        degrees = int(value[:degree_digits])
        minutes = float(value[degree_digits:])
    except ValueError:
        return None
    result = degrees + minutes / 60
    return -result if hemi in ("S", "W") else result


def _float(value: str) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None


def parse_sentence(line: str, fix: GpsFix, now: float | None = None) -> bool:
    """Update `fix` from one NMEA sentence (any talker: GP, GN, GL, GA…). True when it was used."""
    line = line.strip()
    if not checksum_ok(line):
        return False
    fields = line[1:].split("*")[0].split(",")
    kind = fields[0][2:]
    now = now or time.time()
    if kind == "RMC" and len(fields) >= 10:
        fix.valid = fields[2] == "A"
        lat, lon = _coord(fields[3], fields[4], 2), _coord(fields[5], fields[6], 3)
        if fix.valid and lat is not None and lon is not None:
            fix.latitude, fix.longitude = lat, lon
            knots = _float(fields[7])
            fix.speed_kmh = round(knots * 1.852, 1) if knots is not None else None
            fix.course = _float(fields[8])
            fix.time = now
        return True
    if kind == "GGA" and len(fields) >= 10:
        try:
            fix.quality = int(fields[6] or 0)
            fix.satellites = int(fields[7] or 0)
        except ValueError:
            return False
        if fix.quality > 0:
            fix.altitude_m = _float(fields[9])
        return True
    return kind in ("GSA", "GSV", "VTG", "GLL", "ZDA", "TXT")  # a GPS talking, but nothing we need


Opener = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


async def _open_serial(device: str, baudrate: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    import serial_asyncio_fast  # noqa: PLC0415 - only with a GPS

    return await serial_asyncio_fast.open_serial_connection(url=device, baudrate=baudrate)


class GpsReader:
    """Reads a GPS module, finds its speed when asked to, reconnects when it is unplugged."""

    def __init__(self, device: str, baudrate: int, on_fix: Callable[[GpsFix], None],
                 on_state: Callable[[], None] | None = None, opener: Opener = _open_serial) -> None:
        self.device = device
        self.baudrate = baudrate  # 0 = automatic
        self.fix = GpsFix()
        self.connected = False
        self.speed: int | None = None  # the speed in use
        self.last_error = ""
        self._on_fix, self._on_state, self._open = on_fix, on_state, opener
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="aprs_kiss_gps")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._set(False)

    def _set(self, connected: bool) -> None:
        if connected != self.connected:
            self.connected = connected
            if self._on_state:
                self._on_state()

    async def _run(self) -> None:
        while True:
            speeds = [self.baudrate] if self.baudrate else list(BAUDRATES)
            for speed in speeds:
                try:
                    reader, writer = await self._open(self.device, speed)
                except (OSError, ImportError, asyncio.TimeoutError) as err:
                    self.last_error = str(err) or type(err).__name__
                    break  # the port is not there: wait and try again
                try:
                    if await self._read(reader, speed, detect=not self.baudrate):
                        return
                except (OSError, ConnectionError) as err:
                    self.last_error = str(err) or type(err).__name__
                    _LOGGER.info("GPS lost: %s", self.last_error)
                finally:
                    writer.close()
                    self._set(False)
            await asyncio.sleep(RECONNECT_SECONDS)

    async def _read(self, reader: asyncio.StreamReader, speed: int, detect: bool) -> bool:
        """Read sentences until the port goes away; while detecting, give up on a speed with no good sentence."""
        deadline = time.monotonic() + DETECT_SECONDS if detect else None
        buffer = b""
        while True:
            timeout = max(0.1, deadline - time.monotonic()) if deadline else None
            try:
                chunk = await asyncio.wait_for(reader.read(1024), timeout) if timeout else await reader.read(1024)
            except asyncio.TimeoutError:
                return False  # nothing sensible at this speed
            if not chunk:
                raise ConnectionError("GPS closed the port")
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            if len(buffer) > 512:
                buffer = b""  # not NMEA at this speed
            for raw in lines:
                line = raw.decode("ascii", "replace")
                if parse_sentence(line, self.fix):
                    if not self.connected:
                        self.speed, self.last_error, deadline = speed, "", None
                        self._set(True)
                        _LOGGER.info("GPS on %s at %d Bd", self.device, speed)
                    if line.strip().lstrip("$")[2:5] in ("RMC", "GGA"):
                        self._on_fix(self.fix)
            if deadline and time.monotonic() > deadline and not self.connected:
                return False


PHONE_FIX_MAX_AGE = 600.0  # a phone reports only when it moves: its last fix stays good a while


class PushedGps:
    """A GPS whose fixes are handed in from outside: the phone's own location service.

    The app asks the platform (Android, iOS) for the location and calls `push` with each one;
    the engine treats it like the USB module (same `fix`, `connected`, `last_error`).
    """

    speed: int | None = None  # no serial speed here

    def __init__(self, on_fix: Callable[[GpsFix], None], on_state: Callable[[], None] | None = None) -> None:
        self.fix = GpsFix(max_age=PHONE_FIX_MAX_AGE)
        self.connected = False
        self.last_error = ""
        self._on_fix, self._on_state = on_fix, on_state

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        self.set_state(False)

    def set_state(self, connected: bool, error: str = "") -> None:
        """The location service works (permission given, location on), or why not."""
        if (connected, error) != (self.connected, self.last_error):
            self.connected, self.last_error = connected, error
            if self._on_state:
                self._on_state()

    def push(self, latitude: float, longitude: float, altitude_m: float | None = None,
             speed_ms: float | None = None, course: float | None = None, accuracy_m: float | None = None) -> None:
        fix = self.fix
        fix.latitude, fix.longitude = latitude, longitude
        fix.altitude_m = altitude_m or None  # 0.0 means "not known" on phones
        fix.speed_kmh = speed_ms * 3.6 if speed_ms else None
        fix.course = course if speed_ms else None
        fix.accuracy_m = accuracy_m or None
        fix.valid, fix.quality, fix.time = True, 1, time.time()
        self.set_state(True)
        self._on_fix(fix)


GPSD_PORT = 2947
GPSD_WATCH = b'?WATCH={"enable":true,"json":true};\n'
GPSD_TIMEOUT = 5.0  # seconds to connect


def parse_gpsd(report: dict, fix: GpsFix, now: float | None = None) -> bool:
    """Update `fix` from one gpsd JSON report. True when the position changed (a TPV)."""
    kind = report.get("class")
    if kind == "SKY":
        if isinstance(report.get("uSat"), int):
            fix.satellites = report["uSat"]
        elif isinstance(report.get("satellites"), list):
            fix.satellites = sum(1 for sat in report["satellites"] if isinstance(sat, dict) and sat.get("used"))
        return False
    if kind != "TPV":
        return False
    mode = report.get("mode") or 0  # 0/1 no fix, 2 = 2D, 3 = 3D
    lat, lon = report.get("lat"), report.get("lon")
    fix.valid = mode >= 2 and isinstance(lat, (int, float)) and isinstance(lon, (int, float))
    fix.quality = 1 if fix.valid else 0
    if not fix.valid:
        return True
    fix.latitude, fix.longitude = float(lat), float(lon)
    alt = report.get("altMSL", report.get("alt"))  # "alt" before gpsd 3.20
    fix.altitude_m = float(alt) if mode >= 3 and isinstance(alt, (int, float)) else None
    speed = report.get("speed")  # m/s
    fix.speed_kmh = round(speed * 3.6, 1) if isinstance(speed, (int, float)) else None
    track = report.get("track")
    fix.course = float(track) if isinstance(track, (int, float)) and fix.speed_kmh else None
    eph = report.get("eph")
    if not isinstance(eph, (int, float)):
        epx, epy = report.get("epx"), report.get("epy")
        eph = max(epx, epy) if isinstance(epx, (int, float)) and isinstance(epy, (int, float)) else None
    fix.accuracy_m = float(eph) if eph else None
    fix.time = now or time.time()
    return True


def _why(err: BaseException) -> str:
    """Why gpsd could not be reached, in words (Python joins IPv6 and IPv4 attempts into one long message)."""
    text = str(err)
    if isinstance(err, socket.gaierror):
        return "unknown host"
    if isinstance(err, asyncio.TimeoutError):
        return "no answer"
    if isinstance(err, ConnectionRefusedError) or f"[Errno {errno.ECONNREFUSED}]" in text:
        return "connection refused – is gpsd running?"
    return text or type(err).__name__


GpsdOpener = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


async def _open_tcp(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.wait_for(asyncio.open_connection(host, port), GPSD_TIMEOUT)


class GpsdReader:
    """Reads gpsd over TCP, reconnects when it goes away; the engine treats it like the USB module."""

    speed: int | None = None  # no serial speed here

    def __init__(self, host: str, port: int, on_fix: Callable[[GpsFix], None],
                 on_state: Callable[[], None] | None = None, opener: GpsdOpener = _open_tcp) -> None:
        self.host = host or "localhost"
        self.port = port or GPSD_PORT
        self.fix = GpsFix()
        self.connected = False
        self.connecting = False  # trying to reach gpsd right now
        self.last_error = ""
        self._on_fix, self._on_state, self._open = on_fix, on_state, opener
        self._task: asyncio.Task | None = None

    @property
    def where(self) -> str:
        return f"{self.host}:{self.port}"

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="aprs_kiss_gpsd")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.connecting = False
        self._set(False)

    def _set(self, connected: bool, error: str | None = None, connecting: bool = False) -> None:
        changed = (connected != self.connected or connecting != self.connecting
                   or (error is not None and error != self.last_error))
        self.connected, self.connecting = connected, connecting
        if error is not None:
            self.last_error = error
        if changed and self._on_state:
            self._on_state()

    async def _run(self) -> None:
        while True:
            self._set(False, connecting=True)
            try:
                reader, writer = await self._open(self.host, self.port)
            except (OSError, asyncio.TimeoutError) as err:
                self._set(False, f"gpsd {self.where}: {_why(err)}")
                await asyncio.sleep(RECONNECT_SECONDS)
                continue
            try:
                writer.write(GPSD_WATCH)
                await writer.drain()
                await self._read(reader)
                self._set(False, f"gpsd {self.where}: closed the connection")
            except (OSError, ConnectionError) as err:
                self._set(False, f"gpsd {self.where}: {_why(err)}")
            finally:
                writer.close()
            _LOGGER.info("gpsd lost: %s", self.last_error)
            await asyncio.sleep(RECONNECT_SECONDS)

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while True:
            line = await reader.readline()
            if not line:
                return
            try:
                report = json.loads(line)
            except ValueError:
                continue
            if not isinstance(report, dict):
                continue
            kind = report.get("class")
            if kind == "VERSION":
                _LOGGER.info("gpsd %s on %s", report.get("release"), self.where)
                self._set(True, "")
            elif kind == "DEVICES":
                self._set(True, "" if report.get("devices") else f"gpsd {self.where}: no GPS device")
            elif kind == "ERROR":
                self._set(True, f"gpsd: {report.get('message') or 'error'}")
            elif parse_gpsd(report, self.fix):
                if not self.connected or self.last_error:
                    self._set(True, "")
                self._on_fix(self.fix)
