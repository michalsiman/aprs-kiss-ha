"""APRS-IS client and iGate rules.

APRS-IS (https://www.aprs-is.net) is the internet side of APRS: a TCP
connection to a server (port 14580 takes a filter), a login line with the
callsign and its passcode, then one packet per line in TNC2 form.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable

from .ax25 import info_text

_LOGGER = logging.getLogger(__name__)

DEFAULT_SERVER = "euro.aprs2.net"
DEFAULT_PORT = 14580
RECONNECT_MIN = 5.0
RECONNECT_MAX = 300.0
SILENCE = 60.0  # seconds without a line from the server: the connection is dead (a keepalive comes every 20 s or so)
PROVEN = 5.0  # a line from the server this long after we sent something: the connection was still alive then
AGAIN_WITHIN = 600.0  # a position lost with its connection goes out again if it is not older than this

# Path elements that must not be gated from RF to the internet (APRS-IS iGate rules).
NO_GATE = {"TCPIP", "TCPXX", "NOGATE", "RFONLY"}


# What the user types to confirm a licence before APRS-IS is switched on (compared
# without case, accents, extra spaces or a final full stop).
LICENCE_STATEMENTS = (
    "mam platnou radioamaterskou licenci",
    "i hold a valid amateur radio licence",
    "i hold a valid amateur radio license",
)


def _plain(text: str | None) -> str:
    import unicodedata  # noqa: PLC0415

    plain = unicodedata.normalize("NFKD", text or "")
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(plain.lower().split()).rstrip(".!").strip()


def licence_confirmed(text: str | None, also: tuple[str, ...] | list[str] = ()) -> bool:
    """True when `text` is the licence statement: in Czech or English, or one of `also`
    (the app passes the sentence in each language it is translated to)."""
    plain = _plain(text)
    return bool(plain) and (plain in LICENCE_STATEMENTS or plain in {_plain(s) for s in also})


def decode_line(raw: bytes) -> tuple[str, bool]:
    """An APRS-IS line as text, and whether it looks garbled.

    Lines are UTF-8 nowadays (Czech comments and the like); older software sends
    Latin-1. A line that is neither, with several stray high bytes or control
    characters, is usually a packet a (LoRa) iGate received with bit errors.
    """
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    high = sum(1 for b in raw if b >= 0x80)
    control = any(b < 0x20 or 0x7F <= b < 0xA0 for b in raw)
    return text, control or high >= 3


def passcode(callsign: str) -> int:
    """The APRS-IS passcode of a callsign (the SSID does not matter)."""
    call = callsign.split("-")[0].upper()
    code = 0x73E2
    for i in range(0, len(call), 2):
        code ^= ord(call[i]) << 8
        if i + 1 < len(call):
            code ^= ord(call[i + 1])
    return code & 0x7FFF


def gate_to_is(source: str, destination: str, path: list[str], info: bytes, igate: str) -> str | None:
    """The line to send to APRS-IS for a packet heard on RF, or None when it must not be gated."""
    plain = [p.rstrip("*").upper() for p in path]
    if any(p in NO_GATE or p.startswith("Q") and len(p) == 3 for p in plain):
        return None
    if not info or info[:1] in (b"?",):
        return None  # queries stay local
    if info[:1] == b"}":
        inner = info[1:].split(b":", 1)[0].upper()
        if b"TCPIP" in inner or b"TCPXX" in inner:
            return None  # third-party traffic that came from the internet
    text = info_text(info)
    if "\r" in text or "\n" in text:
        text = text.split("\r")[0].split("\n")[0]
    via = "".join(f",{p}" for p in path)
    return f"{source}>{destination}{via},qAR,{igate}:{text}"


def third_party(line_source: str, line_destination: str, info: str, igate: str) -> str:
    """Info field for transmitting an internet packet on RF (APRS 1.0 third-party format)."""
    return f"}}{line_source}>{line_destination},TCPIP,{igate}*:{info}"


class AprsIsClient:
    """Keeps an APRS-IS connection up; received lines go to `on_line`."""

    def __init__(
        self,
        host: str,
        port: int,
        callsign: str,
        code: int,
        filter_: str,
        software: str,
        on_line: Callable[[str, bool], None],
        on_state: Callable[[bool], None],
    ) -> None:
        self.host = host
        self.port = port
        self.callsign = callsign
        self.code = code
        self.filter = filter_
        self.software = software
        self._on_line = on_line
        self._on_state = on_state
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.connected = False
        self.verified = False
        self.server_name: str | None = None
        self.last_error: str | None = None
        self.last_heard: float | None = None  # monotonic: the last line from the server, keepalives included
        self.lines_in = 0
        self.lines_out = 0
        # our last position while nothing shows it got through: (the line, when it was made, when it last went out)
        self._unproven: tuple[str, float, float] | None = None

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="aprs_kiss_aprsis")

    async def stop(self) -> None:
        self._stop.set()
        if self._writer is not None:
            self._writer.close()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._set(False)

    def set_filter(self, filter_: str) -> None:
        """A new server-side filter (e.g. the area moved with the GPS): sent at once if connected."""
        if filter_ == self.filter:
            return
        self.filter = filter_
        if self._writer is not None and filter_:
            with contextlib.suppress(Exception):
                self._writer.write(f"#filter {filter_}\r\n".encode())  # the server takes it as a command

    def _set(self, connected: bool) -> None:
        if connected != self.connected:
            self.connected = connected
            if not connected:
                self.verified = False
            self._on_state(connected)

    async def _run(self) -> None:
        delay = RECONNECT_MIN
        while not self._stop.is_set():
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 15)
            except (OSError, asyncio.TimeoutError) as err:
                self.last_error = str(err) or type(err).__name__
                _LOGGER.info("APRS-IS: cannot connect to %s:%s (%s), next try in %.0f s", self.host, self.port,
                             self.last_error, delay)
                await self._sleep(delay)
                delay = min(delay * 2, RECONNECT_MAX)
                continue
            self._writer = writer
            try:
                login = f"user {self.callsign} pass {self.code} vers {self.software}"
                if self.filter:
                    login += f" filter {self.filter}"
                writer.write((login + "\r\n").encode())
                await writer.drain()
                self._set(True)
                self.last_heard = time.monotonic()
                _LOGGER.info("APRS-IS: connected to %s:%s, logging in", self.host, self.port)
                delay = RECONNECT_MIN
                while not self._stop.is_set():
                    raw = await asyncio.wait_for(reader.readline(), SILENCE)
                    if not raw:
                        raise ConnectionResetError("server closed the connection")
                    self.last_heard = time.monotonic()
                    if self.verified and self._unproven and self.last_heard - self._unproven[2] >= PROVEN:
                        self._unproven = None
                    line, garbled = decode_line(raw.rstrip(b"\r\n"))
                    if line.startswith("#"):
                        if "logresp" in line:
                            self.verified = " verified" in line and "unverified" not in line
                            _LOGGER.info("APRS-IS: login %s", "verified" if self.verified
                                         else "NOT verified – receive only, nothing of ours goes out")
                            parts = line.split("server")
                            self.server_name = parts[-1].strip() if len(parts) > 1 else None
                            self._on_state(True)
                            await self._send_again()
                        continue
                    self.lines_in += 1
                    try:
                        self._on_line(line, garbled)
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception("Error handling an APRS-IS line")
            except (OSError, asyncio.TimeoutError, ConnectionError) as err:
                self.last_error = str(err) or type(err).__name__
                _LOGGER.info("APRS-IS connection lost: %s", self.last_error)
            finally:
                self._writer = None
                with contextlib.suppress(Exception):
                    writer.close()
                self._set(False)
            await self._sleep(RECONNECT_MIN)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    async def _send_again(self) -> None:
        """Connected anew: our last position once more when it went into a connection that was dead already (a phone
        moving from Wi-Fi to mobile data: writing to it still works, for minutes). The older ones are not worth it."""
        if not self.verified or self._unproven is None:
            return
        line, made, _sent = self._unproven
        age = time.monotonic() - made
        if age > AGAIN_WITHIN:
            self._unproven = None
        elif await self.send(line):
            self._unproven = (line, made, time.monotonic())
            _LOGGER.info("APRS-IS: the last position (%.0f s old) sent again, the connection was lost after it", age)

    def newer(self, line: str) -> None:
        """A newer position that could not be sent here: if one waits to go out again, this one takes its place. An
        iGate may have passed the newer one on from the radio, and the older after it would move us back."""
        if self._unproven is not None:
            self._unproven = (line, time.monotonic(), time.monotonic())

    async def send(self, line: str, again: bool = False) -> bool:
        """`again`: our position, to be sent once more should the connection turn out to be dead."""
        if self._writer is None or not self.verified:
            return False
        try:
            self._writer.write((line + "\r\n").encode("utf-8", "replace"))
            await self._writer.drain()
        except OSError:
            if again:
                self.newer(line)
            raise
        self.lines_out += 1
        if again:
            self._unproven = (line, time.monotonic(), time.monotonic())
        return True
