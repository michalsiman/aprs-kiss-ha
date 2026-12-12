"""The network KISS TNC server: other programs (YAAC, Xastir, APRSIS32, Pat …) use our TNC over TCP, as they would
Direwolf's KISS port.

Settings › TNC › Network KISS server:
  off   – nothing listens
  rx    – every frame the radio hears goes to every program connected; what they send is dropped (the app goes on
          as usual and is the only one that transmits)
  full  – the app is only the KISS TNC server: the programs connected receive and transmit through it, the app
          itself does nothing else (no APRS, APRS-IS, beacon, digipeater …) until it is switched back

Only programs in the local network (private, link-local and loopback addresses) are let in: a KISS port can
transmit under the owner's callsign.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .ax25 import KissDecoder, kiss_frame

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT = 8001
MODES = ("off", "rx", "full")
MAX_CLIENTS = 8
LOG_LINES = 300
TX_QUEUE = 20  # frames waiting for the radio; more from a program gone wild are dropped
TX_PER_MINUTE = 60  # a program sending more than this is slowed down: the rest dropped


def allowed(ip: str | None) -> bool:
    """A program in the local network (or on this computer)."""
    try:
        addr = ipaddress.ip_address((ip or "").split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_private or addr.is_loopback or addr.is_link_local


@dataclass
class Client:
    peer: str
    writer: asyncio.StreamWriter
    since: float = field(default_factory=time.time)
    received: int = 0  # frames sent to the program (heard by the radio)
    sent: int = 0  # frames the program had transmitted
    dropped: int = 0  # frames from the program not transmitted
    recent: deque = field(default_factory=lambda: deque(maxlen=TX_PER_MINUTE))


class KissServer:
    """`transmit(raw)` sends an AX.25 frame from a program (only in "full"); `on_change()` after anything new."""

    def __init__(self, mode: str, port: int, transmit: Callable[[bytes], Any] | None = None,
                 on_change: Callable[[], None] | None = None, host: str = "0.0.0.0") -> None:  # noqa: S104
        self.mode = mode if mode in MODES else "off"
        self.port, self.host = DEFAULT_PORT if port is None else int(port), host  # 0: any free one (tests)
        self._transmit, self._on_change = transmit, on_change
        self.clients: dict[str, Client] = {}
        self.log: deque[dict[str, Any]] = deque(maxlen=LOG_LINES)  # {"time", "dir": in/out/drop, "peer", "raw"}
        self.last_error = ""
        self.refused = 0  # connections from outside the local network
        self._server: asyncio.base_events.Server | None = None
        self._queue: asyncio.Queue[tuple[str, bytes]] | None = None
        self._tx_task: asyncio.Task | None = None

    @property
    def transmits(self) -> bool:
        return self.mode == "full"

    @property
    def running(self) -> bool:
        return self._server is not None

    async def start(self) -> None:
        if self.mode == "off" or self._server:
            return
        try:
            self._server = await asyncio.start_server(self._client, self.host, self.port)
            if not self.port and self._server.sockets:
                self.port = self._server.sockets[0].getsockname()[1]
            self.last_error = ""
            _LOGGER.info("Network KISS server (%s) on port %d", self.mode, self.port)
        except OSError as err:
            self.last_error = str(err) or type(err).__name__
            _LOGGER.warning("Network KISS server not started: %s", self.last_error)
        if self.transmits:
            self._queue = asyncio.Queue(TX_QUEUE)
            self._tx_task = asyncio.create_task(self._tx_loop(), name="aprs_kiss_kiss_server_tx")
        self._changed()

    async def stop(self) -> None:
        if self._tx_task:
            self._tx_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tx_task
            self._tx_task = None
        for c in list(self.clients.values()):
            with contextlib.suppress(Exception):
                c.writer.close()
        self.clients.clear()
        if self._server:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 3)
            self._server = None

    def _changed(self) -> None:
        if self._on_change:
            try:
                self._on_change()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("KISS server update")

    def _note(self, direction: str, peer: str, raw: bytes) -> None:
        self.log.append({"time": time.time(), "dir": direction, "peer": peer, "raw": raw})

    # ─── the radio → the programs ────────────────────────────────────────

    def heard(self, raw: bytes) -> None:
        """A frame the radio heard: to every program connected."""
        if self.mode == "full":
            self._note("in", "", raw)
        if not self.clients:
            return
        data = kiss_frame(raw)
        for key, c in list(self.clients.items()):
            try:
                c.writer.write(data)
                c.received += 1
            except Exception:  # noqa: BLE001 - gone: forgotten
                self.clients.pop(key, None)
        self._changed()

    # ─── the programs → the radio ────────────────────────────────────────

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer_info = writer.get_extra_info("peername") or ("?", 0)
        ip, port = str(peer_info[0]), peer_info[1] if len(peer_info) > 1 else 0
        if not allowed(ip) or len(self.clients) >= MAX_CLIENTS:
            if not allowed(ip):
                self.refused += 1
                _LOGGER.warning("Network KISS server: %s refused (not in the local network)", ip)
            writer.close()
            return
        key = f"{ip}:{port}"
        client = self.clients[key] = Client(key, writer)
        _LOGGER.info("Network KISS server: %s connected", key)
        self._changed()
        decoder = KissDecoder()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                for raw in decoder.feed(data):
                    self._from_program(client, raw)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self.clients.pop(key, None)
            with contextlib.suppress(Exception):
                writer.close()
            _LOGGER.info("Network KISS server: %s gone", key)
            self._changed()

    def _from_program(self, client: Client, raw: bytes) -> None:
        if len(raw) < 16:  # not even two addresses and a control byte
            return
        now = time.monotonic()
        busy = len(client.recent) >= TX_PER_MINUTE and now - client.recent[0] < 60
        if not self.transmits or self._queue is None or busy or self._queue.full():
            client.dropped += 1
            if self.transmits:
                self._note("drop", client.peer, raw)
            self._changed()
            return
        client.recent.append(now)
        self._queue.put_nowait((client.peer, raw))

    async def _tx_loop(self) -> None:
        assert self._queue is not None
        while True:
            peer, raw = await self._queue.get()
            client = self.clients.get(peer)
            try:
                if self._transmit:
                    await self._transmit(raw)
                if client:
                    client.sent += 1
                self._note("out", peer, raw)
            except Exception as err:  # noqa: BLE001 - transmitting off, the TNC gone: dropped
                if client:
                    client.dropped += 1
                self._note("drop", peer, raw)
                _LOGGER.debug("KISS server frame not sent: %s", err)
            self._changed()

    def status(self) -> dict[str, Any]:
        return {"mode": self.mode, "port": self.port, "running": self.running, "error": self.last_error,
                "clients": [{"peer": c.peer, "since": c.since, "received": c.received, "sent": c.sent,
                             "dropped": c.dropped} for c in self.clients.values()],
                "refused": self.refused}
