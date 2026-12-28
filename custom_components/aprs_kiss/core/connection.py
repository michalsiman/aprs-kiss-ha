"""Connection to a KISS TNC over TCP or a serial port, with automatic reconnect.

How the bytes get to the TNC is a *transport*: a coroutine that opens a
(reader, writer) pair of asyncio streams. "tcp" and "serial" are built in;
platforms add their own with `register_transport` (Android USB host,
Bluetooth SPP/BLE, ...) without touching the KISS logic here.
The serial transport needs pyserial-asyncio-fast.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import glob
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .ax25 import CMD_HARDWARE, CMD_PERSISTENCE, CMD_SLOTTIME, CMD_TXDELAY, FEND, KissDecoder, kiss_frame

_LOGGER = logging.getLogger(__name__)

RECONNECT_MIN = 2.0
RECONNECT_MAX = 60.0
# Wired local TNCs (USB or serial port) are cheap to poll and should connect at once when plugged in;
# Bluetooth Classic and BLE back off exponentially to avoid continuous radio paging/scanning when off.
# A macOS Bluetooth serial port (/dev/cu.ICOMBTID-5200) is a "serial" one but Bluetooth all the same: each open
# pages the radio, so it backs off too (issue #6).
LOCAL_KINDS = {"usb", "serial"}
RECONNECT_LOCAL = 3.0
# A link that stayed up this long, or brought a KISS frame, was a real one: the next one starts with a short wait.
# One that drops at once (a port that opens and fails, a radio that hangs up) keeps backing off instead.
STABLE_SECONDS = 30.0
SERIAL_OPEN_TIMEOUT = 20.0  # opening a Bluetooth serial port pages the radio; a stuck page must not stall forever
SERIAL_LOCK_TRIES = 3  # the port we just closed may still be closing: a moment before saying "in use"
SERIAL_LOCK_PAUSE = 0.5
BLUETOOTH_OFF_POLL = 5.0  # Bluetooth switched off: looked at this often, without backing off, to connect soon after


class BluetoothOff(OSError):
    """The phone's or computer's Bluetooth is switched off: a state to wait in, not a failure to back off from."""


def bluetooth_off(err: BaseException) -> bool:
    """Also the Bluetooth LE backend's words, which come over as a plain OSError ("Exception: Bluetooth is off…")."""
    return isinstance(err, BluetoothOff) or "Bluetooth is off" in str(err)


@dataclass
class TncSettings:
    """Where the TNC is and how to talk to it."""

    kind: str  # a registered transport: "tcp", "serial", ...
    host: str = ""
    port: int = 8001
    device: str = ""
    baudrate: int = 9600
    txdelay_ms: int | None = None  # sent to the TNC after connecting, if set
    persistence: int | None = None  # p-persistence 0–255 (p = (P+1)/256), sent after connecting, if set
    slottime_ms: int | None = None  # how often the TNC tries a busy channel again, sent after connecting, if set
    init_commands: tuple[str, ...] = ()  # an older TNC's text commands into KISS ("KISS ON", "RESTART"), sent first
    exit_kiss: bool = False  # on disconnecting, take the TNC out of KISS (back to its command mode)


Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]
Transport = Callable[[TncSettings], Awaitable[Streams]]


async def _open_tcp(s: TncSettings) -> Streams:
    return await asyncio.wait_for(asyncio.open_connection(s.host, s.port), timeout=10)


_USB_SERIAL = re.compile(r"^/dev/(serial/by-id/.+|tty(USB|ACM)\d+)$")


def find_serial(device: str) -> str:
    """The port to open for this saved one. On Linux a USB TNC plugged into another socket (or another TNC in its
    place) gets another name: when the saved USB port is not there and exactly one USB serial port is, that one.
    Two or more: no guessing (a GPS, a radio's CAT port), the saved one is kept and its absence reported."""
    if not sys.platform.startswith("linux") or not _USB_SERIAL.match(device or "") or os.path.exists(device):
        return device
    ports = sorted(glob.glob("/dev/serial/by-id/*"))
    if len(ports) == 1:
        if not getattr(find_serial, "_said", None) == (device, ports[0]):
            _LOGGER.info("Serial port %s is not there; using the only USB serial port, %s", device, ports[0])
            find_serial._said = (device, ports[0])  # type: ignore[attr-defined]
        return ports[0]
    return device


def _close_late(future: asyncio.Future) -> None:
    """A port that opened after we stopped waiting for it: closed, so it holds neither the radio nor its lock."""
    if not future.cancelled() and future.exception() is None:
        with contextlib.suppress(Exception):
            future.result().close()


def _serial_error(device: str, err: BaseException) -> OSError:
    """serial.SerialException and OSError said plainly (the connection retries)."""
    text = str(err)
    if isinstance(err, FileNotFoundError) or "No such file" in text or "Errno 2" in text \
            or "FileNotFoundError" in text or "cannot find the file" in text:
        return OSError(f"The serial port {device} is not there")
    if "exclusively lock" in text:  # another program has it open (one that locks it, as we now do)
        return OSError(f"The serial port {device} is in use by another program")
    if "Errno 5" in text or "(5," in text or "Input/output" in text or "configure port" in text:
        # e.g. /dev/ttyS0: a port the computer names but has no hardware behind
        return OSError(f"The serial port {device} does not answer")
    if "Permission denied" in text or "Errno 13" in text or "PermissionError" in text or "Access is denied" in text:
        return OSError(f"Not allowed to open {device}")
    return OSError(text or type(err).__name__)


async def _open_serial(s: TncSettings) -> Streams:
    import serial  # noqa: PLC0415 - optional (pyserial), only for serial TNCs
    import serial_asyncio_fast  # noqa: PLC0415

    if not s.device:
        raise OSError("No serial port chosen")
    device = find_serial(s.device)
    loop = asyncio.get_running_loop()
    for attempt in range(SERIAL_LOCK_TRIES):
        # exclusive: a lock (flock) on macOS and Linux, so two programs don't share one port and steal each other's
        # bytes; Windows ports are exclusive anyway. Opened in a thread: a Bluetooth port pages the radio meanwhile.
        future = loop.run_in_executor(None, functools.partial(
            serial.serial_for_url, device, baudrate=s.baudrate, exclusive=True))
        try:
            port = await asyncio.wait_for(asyncio.shield(future), SERIAL_OPEN_TIMEOUT)
            break
        except asyncio.TimeoutError:
            future.add_done_callback(_close_late)
            raise OSError(f"The serial port {s.device} did not open within {SERIAL_OPEN_TIMEOUT:.0f} s") from None
        except asyncio.CancelledError:
            future.add_done_callback(_close_late)
            raise
        except Exception as err:  # noqa: BLE001 - serial.SerialException and OSError
            if "exclusively lock" in str(err) and attempt + 1 < SERIAL_LOCK_TRIES:
                await asyncio.sleep(SERIAL_LOCK_PAUSE)  # perhaps our own last connection, still closing
                continue
            raise _serial_error(s.device, err) from err
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    transport, _ = await serial_asyncio_fast.connection_for_serial(loop, lambda: protocol, port)
    return reader, asyncio.StreamWriter(transport, protocol, reader, loop)


TRANSPORTS: dict[str, Transport] = {"tcp": _open_tcp, "serial": _open_serial}


def register_transport(kind: str, opener: Transport) -> None:
    """Make another way of reaching a TNC available under `kind`."""
    TRANSPORTS[kind] = opener


# USB serial adapters on macOS; any other /dev/cu.* port is a Bluetooth (SPP) one
_MAC_USB = ("usbserial", "usbmodem", "slab_usbtouart", "wchusbserial", "usb")
SILENT_BT_SECONDS = 30
INIT_PAUSE = 0.5  # between an older TNC's commands
INIT_SETTLE = 2.0  # after the last one: a TNC told to RESTART needs a moment before it takes KISS
KISS_RETURN = bytes((FEND, 0xFF, FEND))  # leave KISS mode


def mac_bluetooth_port(kind: str, device: str, platform: str) -> bool:
    """A macOS Bluetooth serial port (cu.ICOMBTID-5200…), not a USB one. Such a port can open and stay silent
    while macOS shows the device as connected (issue #6): it is then worth a hint."""
    if platform != "darwin" or kind != "serial" or not device.startswith("/dev/cu."):
        return False
    name = device[len("/dev/cu."):].lower()
    return not any(u in name for u in _MAC_USB) and name != "bluetooth-incoming-port"


NO_KISS_BYTES = 200  # this much from a serial TNC without one good KISS frame: not KISS (speed, or KISS mode off)
BAUD_KINDS = ("serial", "usb")  # where a line speed is set


def describe_link(s: TncSettings, platform: str = sys.platform) -> str:
    """What the connection is, for the log: "serial /dev/cu.ICOMBTID-5200, 9600 Bd, Bluetooth"."""
    if s.kind == "tcp":
        return f"TCP {s.host}:{s.port}"
    if s.kind in BAUD_KINDS:
        bluetooth = ", Bluetooth" if mac_bluetooth_port(s.kind, s.device, platform) else ""
        return f"{s.kind} {s.device}, {s.baudrate} Bd{bluetooth}"
    if s.kind == "bt":
        return f"Bluetooth {s.device}"
    if s.kind == "ble":
        return f"Bluetooth LE {s.device}"
    return " ".join(x for x in (s.kind, s.device or s.host) if x)


def link_hint(conn: KissConnection, kind: str, device: str, platform: str, now: float) -> str | None:
    """What a connection up for SILENT_BT_SECONDS is worth a word about, or None:
    "silent": a macOS Bluetooth serial port that brought not a single byte (issue #6);
    "no_kiss": a serial port that brings bytes but no KISS frame (wrong speed, or the radio's KISS mode is off)."""
    since = conn.connected_since
    if not since or now - since < SILENT_BT_SECONDS:
        return None
    if not conn.bytes_in:
        return "silent" if mac_bluetooth_port(kind, device, platform) else None
    if kind in BAUD_KINDS and not conn.frames_in and conn.bytes_in >= NO_KISS_BYTES:
        return "no_kiss"
    return None


class KissConnection:
    """Keeps a KISS link up and hands received AX.25 frames to `on_frame`."""

    def __init__(
        self,
        settings: TncSettings,
        on_frame: Callable[[bytes], None],
        on_state: Callable[[bool], None] | None = None,
    ) -> None:
        self._settings = settings
        self._on_frame = on_frame
        self._on_state = on_state
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.connected = False
        self.connected_since: float | None = None
        self.last_frame_at: float | None = None  # the last frame from the TNC: a port that opens but stays silent
        self.last_byte_at: float | None = None  # the last byte of any kind
        self.reconnects = 0
        self.last_error: str | None = None
        self.bytes_in = 0  # bytes from the TNC since this connection came up
        self.frames_in = 0  # KISS frames among them: bytes and no frames is a wrong speed, or no KISS at all
        self._said_error: str | None = None  # the last "not reachable" put in the log, not repeated at every retry
        self.next_try_at: float | None = None  # time.time() of the next attempt while waiting to retry

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="aprs_kiss_connection")

    async def stop(self) -> None:
        self._stop.set()
        if self._settings.exit_kiss and self._writer is not None:
            with contextlib.suppress(Exception):  # the TNC may be gone already
                await asyncio.wait_for(self._write(KISS_RETURN), 1)
        if self._writer is not None:
            self._writer.close()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._set_state(False)

    def _set_state(self, connected: bool) -> None:
        if connected == self.connected:
            return
        self.connected = connected
        self.connected_since = time.time() if connected else None
        if self._on_state:
            self._on_state(connected)

    @property
    def unsure(self) -> bool:
        """Connected to a plain serial link over Bluetooth LE that has brought no packet yet: perhaps no TNC at all.
        A UV-5R Mini with the SOFT TNC app has two names in the air, the radio's own (its remote control) and the
        TNC's; on the first one the link is up and stays silent for ever."""
        return self.connected and not self.frames_in and bool(getattr(self._writer, "plain_serial", False))

    async def _open(self) -> Streams:
        opener = TRANSPORTS.get(self._settings.kind)
        if opener is None:
            raise OSError(f"Unknown TNC connection type: {self._settings.kind}")
        return await opener(self._settings)

    def _next_delay(self, delay: float) -> float:
        s = self._settings
        if s.kind in LOCAL_KINDS and not mac_bluetooth_port(s.kind, s.device, sys.platform):
            return RECONNECT_LOCAL
        return min(delay * 2, RECONNECT_MAX)

    async def _run(self) -> None:
        delay = RECONNECT_MIN
        while not self._stop.is_set():
            try:
                reader, writer = await self._open()
            except (OSError, asyncio.TimeoutError, ImportError) as err:
                self.last_error = str(err) or type(err).__name__
                if self.last_error != self._said_error:  # each new reason once in the log, the retries quietly
                    self._said_error = self.last_error
                    _LOGGER.info("KISS TNC not reachable (%s), retrying in %.0f s", self.last_error, delay)
                else:
                    _LOGGER.debug("KISS TNC not reachable (%s), retrying in %.0f s", self.last_error, delay)
                if bluetooth_off(err):  # nothing to back off from: look again soon, connect when it is back on
                    await self._sleep(BLUETOOTH_OFF_POLL)
                    continue
                await self._sleep(delay)
                delay = self._next_delay(delay)
                continue
            self._writer = writer
            self.last_error = None
            self._said_error = None
            self.bytes_in = 0
            self.frames_in = 0
            self._set_state(True)
            _LOGGER.info("Connected to KISS TNC (%s)", describe_link(self._settings))
            decoder = KissDecoder()
            try:
                await self._send_init()
                await self._send_parameters()
                while not self._stop.is_set():
                    data = await reader.read(1024)
                    if not data:
                        raise ConnectionResetError("TNC closed the connection")
                    self.bytes_in += len(data)
                    self.last_byte_at = time.time()
                    for frame in decoder.feed(data):
                        self.last_frame_at = time.time()
                        self.frames_in += 1
                        try:
                            self._on_frame(frame)
                        except Exception:  # noqa: BLE001 - one bad frame must not drop the link
                            _LOGGER.exception("Error handling a received frame")
            except (OSError, ConnectionError, asyncio.TimeoutError) as err:
                self.last_error = str(err) or type(err).__name__
                # how long it lasted and what came: "0 bytes" (a silent port) and "bytes, 0 frames" (wrong speed)
                # tell different stories
                _LOGGER.warning("KISS TNC connection lost after %.0f s, %d bytes, %d frames: %s",
                                time.time() - (self.connected_since or time.time()), self.bytes_in,
                                self.frames_in, self.last_error)
            finally:
                up = time.time() - (self.connected_since or time.time())
                self._writer = None
                with contextlib.suppress(Exception):
                    writer.close()
                self._set_state(False)
            if not self._stop.is_set():
                self.reconnects += 1
                if up >= STABLE_SECONDS or self.frames_in:
                    delay = RECONNECT_MIN  # it was a working link: try again soon
                    await self._sleep(delay)
                else:  # dropped at once: back off as if it had not opened
                    await self._sleep(delay)
                    delay = self._next_delay(delay)

    async def _sleep(self, seconds: float) -> None:
        """Wait before trying again; stop() or retry_now() end the wait early."""
        self._wake = asyncio.Event()
        stop, wake = asyncio.ensure_future(self._stop.wait()), asyncio.ensure_future(self._wake.wait())
        self.next_try_at = time.time() + seconds
        try:
            await asyncio.wait({stop, wake}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.next_try_at = None
            stop.cancel()
            wake.cancel()

    def diagnostics(self, platform: str = sys.platform, now: float | None = None) -> list[str]:
        """The link as it is now, in plain lines to copy into a bug report (English, like app.log)."""
        now = time.time() if now is None else now
        s = self._settings

        def ago(at: float | None) -> str:
            return "never" if at is None else f"{now - at:.0f} s ago"

        lines = [f"Connection: {describe_link(s, platform)}"]
        if self.connected:
            lines.append(f"State: connected for {now - (self.connected_since or now):.0f} s")
            lines.append(f"Received since then: {self.bytes_in} bytes, {self.frames_in} KISS frames")
            lines.append(f"Last byte: {ago(self.last_byte_at)}, last frame: {ago(self.last_frame_at)}")
            if getattr(self._writer, "plain_serial", False):
                lines.append("Service: a plain serial link (Nordic UART), not KISS over Bluetooth LE")
        else:
            again = self.retry_in(now)
            lines.append("State: not connected" + (f" ({self.last_error})" if self.last_error else "")
                         + (f", next try in {again} s" if again is not None else ""))
            if self.last_byte_at:
                lines.append(f"Last byte: {ago(self.last_byte_at)}, last frame: {ago(self.last_frame_at)}")
        lines.append(f"Reconnects since the start: {self.reconnects}")
        if s.kind in BAUD_KINDS:
            lines.append("Port lock: " + ("Windows ports are exclusive" if platform.startswith("win")
                                         else "exclusive (another program that locks it is refused)"))
        if mac_bluetooth_port(s.kind, s.device, platform):
            lines.append("macOS Bluetooth serial port: yes (opening it pages the radio; backs off up to 60 s)")
        lines.append(f"Platform: {platform}, Python {sys.version.split()[0]}")
        return lines

    def retry_in(self, now: float | None = None) -> int | None:
        """Whole seconds to the next attempt while waiting to retry, else None (connected, or trying now)."""
        if self.connected or self.next_try_at is None:
            return None
        return max(0, round(self.next_try_at - (time.time() if now is None else now)))

    _wake: asyncio.Event | None = None

    def retry_now(self) -> None:
        """Not connected: try again at once (the app came back to the screen, a radio may be plugged in)."""
        if self._wake is not None and not self.connected:
            self._wake.set()

    async def _send_init(self) -> None:
        """An older TNC (MFJ, AEA, Kantronics) may wake up in its command mode: type its commands into KISS. Ctrl-C
        first leaves its converse mode. A TNC already in KISS ignores all of it (bytes outside a frame)."""
        commands = [c.strip() for c in self._settings.init_commands if c.strip()]
        if not commands:
            return
        await self._write(b"\r\x03\r")
        for command in commands:
            await asyncio.sleep(INIT_PAUSE)
            await self._write(command.encode("ascii", "replace") + b"\r")
        await asyncio.sleep(INIT_SETTLE)

    async def _send_parameters(self) -> None:
        s = self._settings
        if s.txdelay_ms is not None:
            await self._write(kiss_frame(bytes((max(0, min(255, s.txdelay_ms // 10)),)), CMD_TXDELAY))
        if s.persistence is not None:
            await self._write(kiss_frame(bytes((max(0, min(255, s.persistence)),)), CMD_PERSISTENCE))
        if s.slottime_ms is not None:
            await self._write(kiss_frame(bytes((max(0, min(255, s.slottime_ms // 10)),)), CMD_SLOTTIME))

    async def _write(self, data: bytes) -> None:
        async with self._write_lock:
            if self._writer is None:
                raise ConnectionError("KISS TNC is not connected")
            self._writer.write(data)
            await self._writer.drain()

    async def send_hardware(self, payload: bytes) -> None:
        """A KISS SetHardware command (the TNC's own, e.g. a radio's frequency)."""
        await self._write(kiss_frame(payload, CMD_HARDWARE))

    async def send(self, ax25_frame: bytes) -> None:
        """Hand one AX.25 frame to the TNC for transmission."""
        await self._write(kiss_frame(ax25_frame))
