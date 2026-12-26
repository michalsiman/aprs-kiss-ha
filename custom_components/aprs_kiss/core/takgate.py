"""TAK on the network: APRS stations to ATAK / WinTAK / iTAK, and their users on our map.

ATAK, WinTAK and iTAK share "situational awareness" over the local network as Cursor on Target (CoT) events:
UDP multicast to 239.2.3.1:6969 (every TAK client listens there), and ATAK also takes events sent straight to
its input port 4242 – on the same phone that is 127.0.0.1:4242. This is the same thing aprscot does as a separate
gateway, built in: no server, nothing else to install.

    out  every APRS station heard (by radio, or over the internet too) as a CoT event, XML ("TAK Protocol
         version 0", which every TAK client reads): a neutral ground unit (green square) – a car, a plane, a ship,
         a weather station or a digipeater by its APRS symbol – with its callsign, comment, speed and course;
         it goes stale (grey) in TAK when the station is not heard for a while.
    in   events heard on the multicast group (positions of ATAK / WinTAK users, in XML or in TAK Protocol
         version 1 with the 0xbf 0x01 0xbf header) become TAK stations on our map.

Nothing goes over the radio here: only the local network.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import ipaddress
import logging
import math
import socket
import struct
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from . import tak

_LOGGER = logging.getLogger(__name__)

MULTICAST = ("239.2.3.1", 6969)  # the TAK "SA" group every client listens to
ATAK_INPUT = ("127.0.0.1", 4242)  # ATAK's own UDP input: on the same phone
UID_PREFIX = "APRS-"  # our events' uids: APRS-OK1SIM-7
STALE_SECONDS = 30 * 60  # a station not heard for this long goes grey in TAK
RESEND_SECONDS = 120  # all stations again now and then: a TAK client started later gets them too
BATCH_SECONDS = 2.0  # batch bursts of heard stations before flushing
MAX_AGE = 60 * 60  # stations heard longer ago are not sent
MAX_EVENT = 8192  # bytes: bigger datagrams are not read

# APRS symbol (table "/" primary, "\\" alternate; the code) → the CoT type after "a-n-" (neutral)
_TYPES = {
    ">": "G-E-V-C", "<": "G-E-V-C", "k": "G-E-V-C", "u": "G-E-V-C", "v": "G-E-V-C", "j": "G-E-V-C",
    "R": "G-E-V-C", "U": "G-E-V-C", "b": "G-E-V-C", "a": "G-E-V-C", "f": "G-E-V-C", "O": "A-C-L",
    "^": "A-C-F", "'": "A-C-F", "g": "A-C-F", "X": "A-C-H",
    "s": "S-X", "Y": "S-X", "C": "S-X",
    "_": "G-E-S", "W": "G-E-S",
    "#": "G-U-U-S-R", "&": "G-U-U-S-R", "r": "G-U-U-S-R", "n": "G-U-U-S-R",
    "-": "G-I", "y": "G-I", "h": "G-I-X-H", "+": "G-U-S-M", "o": "G-U-C", "d": "G-U-C-F", "!": "G-U-C",
    "[": "G-U-C", "e": "G-U-C",
}


# the alternate table (and its overlays): only the symbols that mean the same kind there
_ALTERNATE = {">": "G-E-V-C", "k": "G-E-V-C", "u": "G-E-V-C", "v": "G-E-V-C", "^": "A-C-F", "s": "S-X",
              "#": "G-U-U-S-R", "&": "G-U-U-S-R", "_": "G-E-S", "-": "G-I"}


# Our APRS icon set for ATAK / WinTAK (the app saves it as a ZIP: Settings › TAK). With "APRS icons" on, each
# event names its picture in the set (<usericon iconsetpath="uid/group/file.png"/>), so TAK draws the same
# symbol as our map. The uid must never change: it is how the clients find the set.
ICONSET_UID = "472864a1-fe9b-45d0-8719-248d52ac0835"
ICONSET_NAME = "APRS (APRS & Packet)"
_ALT = "\\"  # the alternate table
ICONSET_GROUPS = {"/": "Primary", _ALT: "Alternate"}
ICONSET_OVERLAY = "Overlay"
# the alternate symbols with an overlay character that the set has as their own picture (the others: without it)
OVERLAID = ("I&", "R&", "T&", "L&", "L#", "1#", "S#", "D&", "W0", "E0", "I0")


def icon_file(table: str, code: str) -> str:
    """A symbol's file name in the icon set: the code's (and the overlay's) hex value."""
    return f"{ord(code):02x}.png" if table in ICONSET_GROUPS else f"{ord(table):02x}-{ord(code):02x}.png"


def icon_path(symbol: str | None, table: str | None) -> str | None:
    """The icon set's path of an APRS symbol (for <usericon>); None when the set has no picture for it."""
    if not symbol or len(symbol) != 1 or not 33 <= ord(symbol) <= 126:
        return None
    table = table or "/"
    if table in ICONSET_GROUPS:
        return f"{ICONSET_UID}/{ICONSET_GROUPS[table]}/{icon_file(table, symbol)}"
    if table + symbol in OVERLAID:
        return f"{ICONSET_UID}/{ICONSET_OVERLAY}/{icon_file(table, symbol)}"
    return f"{ICONSET_UID}/{ICONSET_GROUPS[_ALT]}/{icon_file(_ALT, symbol)}"  # an overlay: its plain symbol


def cot_type(symbol: str | None, table: str | None) -> str:
    """The CoT type of an APRS station: neutral, of the kind its symbol shows (a ground unit otherwise)."""
    kind = (_TYPES if (table or "/") == "/" else _ALTERNATE).get(symbol or "")
    return f"a-n-{kind or 'G'}"


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _iso(ts: float) -> str:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + f".{int(ts * 1000) % 1000:03d}Z"
    except (OSError, OverflowError, ValueError):
        now = time.time()
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now * 1000) % 1000:03d}Z"


def station_event(entry: dict[str, Any], now: float | None = None, stale_s: float = STALE_SECONDS,
                  icons: bool = False, name: str | None = None) -> bytes | None:
    """A heard APRS station (the station list's entry) as a CoT event in XML; None without a position.
    icons: name its picture in our icon set too (the TAK client needs the set installed).
    name: its tactical callsign, shown in TAK in place of the callsign (which goes first in the remarks;
    the uid stays the callsign's, so a new name relabels the same marker)."""
    lat, lon = _finite(entry.get("latitude")), _finite(entry.get("longitude"))
    call = str(entry.get("call") or "")
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or not call:
        return None
    now = time.time() if now is None else now
    heard = _finite(entry.get("last_heard"))
    if heard is None or heard <= 0:
        heard = now
    alt = _finite(entry.get("altitude"))
    hae = f"{alt:.1f}" if alt is not None else f"{tak.UNKNOWN:.1f}"
    detail = [f"<contact callsign={quoteattr(name or call)}/>"]
    speed, course = _finite(entry.get("speed")), _finite(entry.get("course"))
    if speed is not None or course is not None:
        detail.append(f'<track speed="{(speed or 0.0) / 3.6:.2f}" course="{(course or 0.0):.1f}"/>')
    last_rf = _finite(entry.get("last_rf"))
    how = "RF" if last_rf is not None and last_rf >= heard - 1 else "APRS-IS"
    remarks = " ".join(x for x in (call if name else "", str(entry.get("comment") or "").strip(), f"(APRS {how})")
                       if x)
    detail.append(f"<remarks>{escape(remarks)}</remarks>")
    path = icon_path(entry.get("symbol"), entry.get("symbol_table")) if icons else None
    if path:
        detail.append(f"<usericon iconsetpath={quoteattr(path)}/>")
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<event version="2.0" uid={quoteattr(UID_PREFIX + call)} '
            f'type="{cot_type(entry.get("symbol"), entry.get("symbol_table"))}" how="m-g" '
            f'time="{_iso(now)}" start="{_iso(heard)}" stale="{_iso(heard + stale_s)}">'
            f'<point lat="{lat:.6f}" lon="{lon:.6f}" hae="{hae}" ce="{tak.UNKNOWN:.1f}" '
            f'le="{tak.UNKNOWN:.1f}"/><detail>{"".join(detail)}</detail></event>').encode("utf-8")


def _when(text: str | None) -> int:
    """A CoT time (2026-12-02T16:28:42.123Z) in ms; 0 when there is none."""
    if not text:
        return 0
    try:
        base, _, frac = text.rstrip("Z").partition(".")
        ts = calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S"))
        return int(ts * 1000 + int((frac + "000")[:3] or 0))
    except (ValueError, OverflowError):
        return 0


def parse_xml(data: bytes) -> tak.TakEvent:
    """A CoT event in XML (TAK Protocol version 0). ValueError when it is not one."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("DTDs are not read")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as err:
        raise ValueError(str(err)) from err
    if root.tag != "event":
        raise ValueError("not a CoT event")
    point = root.find("point")
    ev = tak.TakEvent(type=root.get("type", ""), uid=root.get("uid", ""), lat=0.0, lon=0.0,
                      how=root.get("how", ""), time_ms=_when(root.get("time")), start_ms=_when(root.get("start")),
                      stale_ms=_when(root.get("stale")))
    if not ev.type or not ev.uid:
        raise ValueError("event without type or uid")
    if point is not None:
        try:
            ev.lat, ev.lon = float(point.get("lat", 0)), float(point.get("lon", 0))
            hae = float(point.get("hae", tak.UNKNOWN))
        except ValueError as err:
            raise ValueError("bad point") from err
        if not (-90 <= ev.lat <= 90 and -180 <= ev.lon <= 180):
            raise ValueError("point out of range")
        ev.hae = hae if math.isfinite(hae) else tak.UNKNOWN
    detail = root.find("detail")
    if detail is not None:
        contact, group = detail.find("contact"), detail.find("__group")
        if contact is not None:
            ev.callsign, ev.endpoint = contact.get("callsign", ""), contact.get("endpoint", "")
        if group is not None:
            ev.team, ev.role = group.get("name", ""), group.get("role", "")
        track, status = detail.find("track"), detail.find("status")
        if track is not None:
            with contextlib.suppress(ValueError, TypeError, OverflowError):
                s, c = float(track.get("speed", 0)), float(track.get("course", 0))
                if math.isfinite(s):
                    ev.speed = s
                if math.isfinite(c):
                    ev.course = c
        if status is not None and status.get("battery"):
            with contextlib.suppress(ValueError, TypeError, OverflowError):
                b = float(status.get("battery"))
                if math.isfinite(b):
                    ev.battery = int(b)
        remarks = detail.find("remarks")
        if remarks is not None and remarks.text:
            ev.extra["remarks"] = remarks.text
    return ev


def parse(data: bytes) -> tak.TakEvent:
    """An event as TAK clients send it on the network: version 1 (0xbf 0x01 0xbf + protobuf) or XML."""
    if data[:1] == b"\xbf":
        return tak.decode(data)
    return parse_xml(data)


def targets(text: str, mobile: bool = False) -> list[tuple[str, int]]:
    """Where events go: "host:port" separated by commas or spaces; empty = the usual place (ATAK on this phone,
    the multicast group on a computer)."""
    out: list[tuple[str, int]] = []
    for part in text.replace(",", " ").split():
        if ":" in part:
            host, _, port = part.rpartition(":")
        else:
            host, port = part, str(MULTICAST[1])
        host = host.strip("[]")
        if not host:
            continue
        try:
            port_num = int(port)
        except ValueError:
            continue
        if not 1 <= port_num <= 65535:
            continue
        out.append((host, port_num))
    return out or [ATAK_INPUT if mobile else MULTICAST]


def _is_multicast(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_multicast
    except ValueError:
        return False


class _Listen(asyncio.DatagramProtocol):
    def __init__(self, on_data: Callable[[bytes, tuple], None]) -> None:
        self.on_data = on_data

    def datagram_received(self, data: bytes, addr) -> None:  # noqa: ANN001
        if len(data) <= MAX_EVENT:
            self.on_data(data, addr)


class TakGateway:
    """Sends APRS stations to TAK clients and hears TAK users, while switched on.

    stations(): the heard APRS stations (entries of the station list); on_event(event, sender): a TAK user heard.
    """

    def __init__(self, send_to: list[tuple[str, int]], listen: bool, stations: Callable[[], list[dict[str, Any]]],
                 on_event: Callable[[tak.TakEvent, str], None], send: bool = True,
                 rf_only: bool = False, icons: bool = False,
                 names: Callable[[], dict[str, str]] | None = None) -> None:
        self.send_to, self.listen, self.send = send_to, listen, send
        self._names = names or dict  # call → tactical callsign
        self.rf_only, self.icons = rf_only, icons
        self._stations, self._on_event = stations, on_event
        self._out: asyncio.DatagramTransport | None = None
        self._in: asyncio.DatagramTransport | None = None
        self._sent: dict[str, float] = {}  # call → its last_heard when sent
        self._resent = 0.0
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self.sent_count = 0
        self.heard_count = 0
        self.last_error = ""

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        if self.send:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)  # the local network only
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)  # WinTAK on this computer hears it
                sock.setblocking(False)
                self._out, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, sock=sock)
            except Exception:
                sock.close()
                raise
        if self.listen:
            try:
                self._in, _ = await loop.create_datagram_endpoint(lambda: _Listen(self._heard),
                                                                   sock=self._multicast_socket())
            except OSError as err:
                self.last_error = f"{MULTICAST[0]}:{MULTICAST[1]}: {err}"
                _LOGGER.warning("TAK multicast not heard: %s", err)
        if self._out:
            self._task = asyncio.create_task(self._loop())

    def _multicast_socket(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)  # WinTAK / ATAK on this machine too
            sock.bind(("", MULTICAST[1]))
            group = struct.pack("4s4s", socket.inet_aton(MULTICAST[0]), socket.inet_aton("0.0.0.0"))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group)
            sock.setblocking(False)
            return sock
        except Exception:
            sock.close()
            raise

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        for t in (self._out, self._in):
            if t:
                t.close()
        self._out = self._in = None

    def _heard(self, data: bytes, addr) -> None:  # noqa: ANN001
        try:
            ev = parse(data)
        except (ValueError, IndexError):
            return
        if ev.uid.startswith(UID_PREFIX):
            return  # an APRS station: ours, or another gateway's – it is on our map already
        self.heard_count += 1
        self._on_event(ev, addr[0] if addr else "")

    def renamed(self, calls: list[str]) -> None:
        """Tactical callsigns changed: these stations go again at the next flush, with their new name."""
        for call in calls:
            self._sent.pop(call, None)
        self.notify()

    def notify(self) -> None:
        """Wake the gateway loop when a station was heard, instead of polling every 2 s."""
        wake = getattr(self, "_wake", None)
        if wake is not None:
            wake.set()

    async def _loop(self) -> None:
        self._wake = asyncio.Event()
        while True:
            try:
                self.flush()
            except Exception:  # noqa: BLE001 - one bad station must not stop the gateway
                _LOGGER.exception("TAK gateway")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=RESEND_SECONDS)
            except asyncio.TimeoutError:
                continue
            await asyncio.sleep(BATCH_SECONDS)  # batch bursts before flushing

    def flush(self, now: float | None = None) -> int:
        """The stations heard since they were last sent (all of them now and then); how many went."""
        if not self._out:
            return 0
        now = time.time() if now is None else now
        again = now - self._resent >= RESEND_SECONDS
        if again:
            self._resent = now
            self._sent = {k: v for k, v in self._sent.items() if now - v <= MAX_AGE}
        n = 0
        names = self._names()
        for entry in self._stations():
            call = entry.get("call")
            heard = float((entry.get("last_rf") if self.rf_only else entry.get("last_heard")) or 0)
            if not call or not heard or now - heard > MAX_AGE:
                continue
            if not again and self._sent.get(call) == heard:
                continue
            data = station_event({**entry, "last_heard": heard}, now, icons=self.icons, name=names.get(call))
            if data is None:
                continue
            self._sent[call] = heard
            for target in self.send_to:
                try:
                    self._out.sendto(data, target)
                except (OSError, OverflowError) as err:
                    self.last_error = f"{target[0]}:{target[1]}: {err}"
            n += 1
        self.sent_count += n
        return n
