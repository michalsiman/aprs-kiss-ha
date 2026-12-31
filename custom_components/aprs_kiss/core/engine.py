"""Ties the TNC connection, the APRS station, APRS-IS and the terminal sessions together.

The standalone counterpart of the Home Assistant integration's hub.py. It knows
nothing about any user interface: everything that happens is announced to the
listeners added with `add_listener(callback)` as `callback(kind, data)`:

    "monitor"       {"line": str}                   one frame, TNC style
    "adsb_line"     {"line": str}                   an ADS-B aircraft for the frame monitor ([ADS-B])
    "terminal"      {"entry": {...}}                text of a connected session
    "state"         {"remote": str, "state": str}   a session changed state
    "bell"          {"remote": str}                 the other side of a connected link sent :BELL
    "chat"          {"entry": {...}}                packet chat line
    "aprs_message"  {"message": {...}}              an APRS message in or out (history item)
    "message"       {...}                           an APRS message addressed to us (for notifications)
    "packet"        {...}                           every decoded APRS packet
    "update"        {}                              something in the status changed

All of it runs on one asyncio event loop; listeners are called on that loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import math
import random
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import aprs as aprs_build
from . import adsb, aprsfi
from . import direwolf
from . import tactical
from . import kissserver, lastheard, locgrid, logupload, mesnet, ota, queries, thursday, watch, wxnow
from . import bulletins as bln
from . import nwsalert, nwsareas
from . import objects as objects_mod
from . import objects_api
from .hearing import Hearing
from .aprsis import AprsIsClient, gate_to_is, passcode, third_party
from .ax25 import PF, PID_NO_LAYER3, U_DM, U_SABM, Address, Frame, frequency_command
from .bbs import BbsConfigError, BbsServer
from . import digipeater, diskguard, netrom, packetlog, pirecover, tak, uvcore, yapp
from .tracker import Tracker, course_speed, distance_m, load_types
from . import routes
from .station import MY_TRACK_POINTS, _track as station_track
from . import takgate
from . import vara as vara_mod
from .gps import GpsdReader, GpsFix, GpsReader, PushedGps
from .config import MIN_BEACON_MINUTES, VERSION, VERSION_LABEL, Config, data_dir, load_heard, load_state, save_heard, save_state
from .connection import KissConnection, TncSettings
from .parser import parse
from .services import SERVICES
from .session import CONNECT_ATTEMPTS, CONNECTED, CONNECTING, DISCONNECTED, Session
from .station import VIA as STATION_VIA
from . import telemetry
from . import units, wl2k
from .wl2k import telnet as wl2k_telnet
from .geotext import position_to_locator
from .station import OutgoingMessage, Station, StationConfig, TransmitRefused

_LOGGER = logging.getLogger(__name__)

MONITOR_LINES = 500
THURSDAY_LINES = 300
BBS_TICK_SECONDS = 20
PACKET_DESTINATIONS = frozenset({"NODES", "ID", "BEACON", "MAIL", "FBB", "BBS", "CQ", "QST"})  # packet UI, not APRS
PACKET_HEARD_MAX = 300
BBS_BUSY_TEXT = "*** All BBS lines are busy - please try again later ***"


def is_bell(line: str) -> bool:
    """":BELL" or ":RING" alone on a line (any case): the other side of a connected link rings our bell."""
    return line.strip().upper() in (":BELL", ":RING")
THURSDAY_DUPLICATE_SECONDS = 15 * 60
OTA_LINES = 300
OTA_DUPLICATE_SECONDS = 120  # the bot's answer heard by radio and over the internet: once
TERMINAL_LINES = 2000
MESSAGE_HISTORY = 500
QUERY_HISTORY = 100  # of those, queries we got and our automatic replies: they never push the real messages out
CHAT_LINES = 500
CHAT_DUPLICATE_SECONDS = 30
# aprs.fi history: asked by itself (at the start, back on screen, Messages opened) no sooner than this after the
# last time; after failures the wait doubles up to the longest
APRSFI_EVERY = 10 * 60
APRSFI_LONGEST = 60 * 60
# A station counts as local (for gating internet messages to RF) if its own transmission was heard this recently;
# one that another iGate relayed from the internet does not (http://www.aprs-is.net/IGateDetails.aspx).
LOCAL_SECONDS = 1800
SAVE_DELAY = 5.0
HEARD_AGAIN_MAX_SECONDS = 86400  # retry on heard: no older messages from before a restart, however long the setting
HEARD_SAVE_SECONDS = 300  # the stations heard are saved this often (and at the stop)
# First character of an APRS information field (APRS 1.0.1, data type identifiers).
APRS_TYPES = set("!=/@;)`':>?<$_{}*#")
# Packet chat is text meant for people: frames to these, or to our own callsign. Automatic
# frames (a digipeater's "DX de ..." report to DX, station IDs to ID or BEACON) stay in the monitor.
CHAT_DESTINATIONS = {"CQ", "QST", "ALL"}

CHAT_MAX_BYTES = 256  # AX.25 N1: longer information fields are dropped by some TNCs


def chat_parts(text: str, limit: int = CHAT_MAX_BYTES) -> list[str]:
    """The chat text as the information fields of one or more UI frames (docs/CHAT.md).

    Each part fits in `limit` bytes of UTF-8, split at a space or line break where possible, and a part
    that would start with an APRS data type character gets a leading space, so receivers do not take
    it for APRS (they strip the space again).
    """
    parts: list[str] = []
    rest = text.strip()
    while rest:
        room = limit - 1  # keep a byte for the leading space a part may need
        if len(rest.encode("utf-8")) <= room:
            cut = len(rest)
        else:
            cut = 0
            for i in range(len(rest)):
                if len(rest[: i + 1].encode("utf-8")) > room:
                    break
                cut = i + 1
            gap = max(rest.rfind(" ", 0, cut), rest.rfind("\n", 0, cut))
            if gap > cut // 2:
                cut = gap
        part, rest = rest[:cut].rstrip(), rest[cut:].strip()
        if part:
            parts.append(" " + part if part[0] in APRS_TYPES else part)
    return parts


Listener = Callable[[str, dict[str, Any]], None]

__all__ = ["Engine", "TransmitRefused"]

RECENT_RF = 60  # packets heard by radio kept for the station server's display


TERMINAL_LOG_DAYS = 180  # terminal logs (Settings › Terminal) are kept this long …
TERMINAL_LOG_BYTES = 100 * 1_048_576  # … and at most this much in all (the oldest go first)


class Engine:
    """One TNC with one callsign."""

    on_phone = False  # set by the app on Android / iOS (TAK on the network then goes to ATAK on the same phone)

    def __init__(self, config: Config, data_folder: Path | None = None) -> None:
        self.config = config
        self._folder = data_folder
        # where the weather alerts' areas are (downloaded when the first alert with areas arrives)
        self.nws_areas = nwsareas.Areas((data_folder or data_dir()) / nwsareas.CACHE_NAME, nwsareas.BUNDLED)
        self._nws_tried = 0.0  # the last download of the areas (a failed one waits nwsareas.RETRY_AFTER)
        self._nws_read = False  # the areas read in the background already
        self._listeners: list[Listener] = []
        self._msg_counter = 0
        self.messages_deleted: dict[str, float] = {}  # conversations deleted: when (aprs.fi must not bring them back)
        self.aprsfi_synced = 0.0  # message history last fetched from aprs.fi (0: never)
        # tactical callsigns (tactical.py): callsign → {"tac": …, "from": …}; tactical_names: callsign → tactical
        self.tacticals: dict[str, dict[str, str]] = {}
        self.tactical_names: dict[str, str] = {}
        self._aprsfi_asked: dict[str, float] = {}  # "" (all) or a conversation: when last asked by itself
        self._aprsfi_fails = 0
        self.aprsfi_error = ""  # why the last fetch from aprs.fi failed ("" after one that worked): shown to the user
        self._aprsfi_lock = asyncio.Lock()
        self.messages: deque[dict[str, Any]] = deque(maxlen=MESSAGE_HISTORY)
        self.monitor: deque[str] = deque(maxlen=MONITOR_LINES)
        self.packet_log = packetlog.PacketLog()  # the raw frames, for the packet log (hex) and a capture file
        self.monitor_rf: deque[str] = deque(maxlen=MONITOR_LINES)  # the same without APRS-IS lines
        # the ADS-B aircraft's lines, kept apart so a sky full of them never pushes the frames out (merged on screen)
        self.monitor_adsb: deque[str] = deque(maxlen=MONITOR_LINES)
        self._adsb_logged: dict[str, float] = {}  # aircraft → when its last monitor line was written
        self.terminal: deque[dict[str, Any]] = deque(maxlen=TERMINAL_LINES)
        self.chat: deque[dict[str, Any]] = deque(maxlen=CHAT_LINES)
        # #APRSThursday: the HOTG group's traffic and ANSRVR's answers, kept out of the inbox.
        self.thursday: deque[dict[str, Any]] = deque(maxlen=THURSDAY_LINES)
        self.thursday_joined = 0.0  # when we last sent a CQ to HOTG (0 = not in the group)
        self.thursday_cq = 0.0  # the last CQ, for the server's one-per-30-minutes rule
        self._thursday_recent: dict[str, float] = {}
        # APRS On The Air: our talk with the OTA bot, what we are doing there, the ops it told us about
        self.ota: deque[dict[str, Any]] = deque(maxlen=OTA_LINES)
        self.ota_state = ota.State()
        self.ota_log: list[dict[str, Any]] = []  # every QSO, kept for good (Deník: the statistics)
        self.ota_awards: list[dict[str, Any]] = []  # what the bot said we earned
        self.ota_seen = 0.0  # the bot's answers up to this time were read (the APRS OTA screen was open)
        self._ota_chase_via = "both"  # the way our last CHASE went: the bot's position request is answered so too
        self._ota_chaser_grids: dict[str, str] = {}  # chasers' locators, from the bot's relays (for the log)
        self.ota_ops: dict[str, ota.Op] = {}  # by station, from CQ! and INFO!
        self.ota_ops_heard = 0.0  # when the last CQ! answer came
        self.ota_limiter = ota.Limiter()
        self._upload_lock = asyncio.Lock()  # one upload of the OTA log at a time
        self._ota_recent: dict[str, float] = {}
        self.recent_rf: deque[dict[str, Any]] = deque(maxlen=RECENT_RF)  # the last packets heard by radio
        self.board = bln.Board()  # bulletins heard and our own still going out
        self._bulletin_task: asyncio.Task | None = None
        self._recover_task: asyncio.Task | None = None  # Raspberry Pi: a USB TNC lost (pirecover)
        self.usb_recovery: pirecover.UsbRecovery | None = None
        self.objects = objects_mod.Objects()  # our APRS objects, repeated with the bulletins' loop
        # MesNet chat (HAM Radio Control's digital mode) over the TNC: 1200 Bd FM or 300 Bd HF
        self.mesnet = mesnet.MesNet(lambda: self.me, self._mesnet_send, self._mesnet_locator, self._mesnet_changed,
                                    lambda: int(self.config.mesnet_baud or 1200),
                                    lambda call: self.config.is_blocked(call),
                                    lambda: self.config.via_path(self.config.chat_via) if self.config.mesnet_override else [])
        self.api: objects_api.ObjectsApi | None = None
        self.hearing = Hearing()  # who hears us: digipeaters and iGates that passed our packets on  # the objects' REST API (Settings › API)
        self._chat_recent: dict[str, float] = {}
        self.sessions: dict[str, Session] = {}
        # file transfers (YAPP over a connected link): the newest last; who is sending or receiving now
        self.transfers: deque[dict[str, Any]] = deque(maxlen=50)
        self._yapp: dict[str, Any] = {}  # remote -> yapp.Sender or yapp.Receiver
        self._offers: dict[str, Callable[[bool], None]] = {}
        self.igate_stats = {"rf_to_is": 0, "is_to_rf": 0, "is_messages": 0}
        self.watch = watch.Watch()  # alerts about the tracked callsigns
        self.emergencies = watch.Emergencies()  # stations sending a Mic-E EMERGENCY, until acknowledged
        self.query_limiter = queries.Limiter()  # our answers to queries
        self.queried: dict[str, float] = {}  # our own general queries: when last sent
        self.digi_dedupe = digipeater.Dedupe()
        self.digipeated = 0
        self.started_at = time.time()  # the counters count from here
        self._log_today = ""  # the terminal log file written last (a new one: old logs pruned)
        self.digi_quiet = 0  # fill-in: frames another digipeater repeated first (viscous delay)
        self.telemetry = telemetry.Counter()
        self._telemetry_task: asyncio.Task | None = None
        self.winlink_busy = False  # an exchange with the CMS is running
        self.winlink_log: list[str] = []  # the last exchange's protocol lines
        self._winlink_box: wl2k.Mailbox | None = None
        self.winlink_server = (config.winlink_host.strip() or wl2k_telnet.CMS_HOST, wl2k_telnet.CMS_PORT)
        self._tasks: set[asyncio.Task] = set()
        self._beacon_task: asyncio.Task | None = None
        self._tracker_task: asyncio.Task | None = None
        self._tracker_wake: asyncio.Event | None = None
        self._bulletin_wake: asyncio.Event | None = None
        self._heard_dirty = False
        self.tracker = Tracker()
        self.my_track: dict[str, Any] = {}  # where we went (GPS), the map's trail for our own station
        self.way_recorder = routes.WayRecorder((data_folder or data_dir()) / "my_way.csv")  # for "save my way"
        self.bbs: BbsServer | None = None
        self.bbs_call: Address | None = None
        self.bbs_error = ""
        self.bbs_sessions: dict[str, Session] = {}
        self._busy: dict[str, Session] = {}
        self.packet_heard: dict[str, dict[str, Any]] = {}  # stations heard on packet (not APRS): MHEARD
        self._log_failed = False  # "all BBS lines are busy" links, each saying so and parting
        self.gps: GpsReader | GpsdReader | PushedGps | None = None
        self.vara: vara_mod.VaraClient | None = None
        # TAK: the stations heard (uid -> event), the GeoChat messages and the position loop
        self.tak_stations: dict[str, dict[str, Any]] = {}
        self.tak_chat: deque[dict[str, Any]] = deque(maxlen=CHAT_LINES)
        self._uvcore_parts = uvcore.Reassembler()  # CoT in fragments from UV-CORE
        self._uvcore_pinged = 0.0  # when we last answered a UV-CORE ping (one answer a minute at most)
        self._tak_task: asyncio.Task | None = None
        # ADS-B aircraft for the map (adsb.py): asked for only while a map is on screen, never sent anywhere
        self.adsb = adsb.Aircraft()
        self._adsb_task: asyncio.Task | None = None
        self.gps_error = ""
        self._gps_shown: tuple | None = None
        self._bbs_task: asyncio.Task | None = None
        self._save_handle: asyncio.TimerHandle | None = None
        self._loaded = False
        self.running = False
        self._build(tx_enabled=False)

    # ─── listeners ────────────────────────────────────────────────────────

    def add_listener(self, listener: Listener) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def _emit(self, kind: str, data: dict[str, Any] | None = None) -> None:
        for listener in list(self._listeners):
            try:
                listener(kind, data or {})
            except Exception:  # noqa: BLE001 - a broken listener must not stop the radio
                _LOGGER.exception("Listener failed on %s", kind)

    # ─── building from the config ─────────────────────────────────────────

    @property
    def kiss_mode(self) -> bool:
        """Network KISS server "full": the app is only a KISS TNC for programs on the network – it hears, sends
        and answers nothing of its own (no APRS, APRS-IS, beacon, digipeater, BBS, TAK) until switched back."""
        return self.config.kiss_server == "full"

    @property
    def bbs_mode(self) -> bool:
        """BBS SERVER on: the radio sits on the BBS frequency and the app is only the BBS -
        no APRS, APRS-IS, iGate, beacon, messages, terminal or chat until it is switched off."""
        return bool(self.config.bbs_enabled and self.config.configured and not self.kiss_mode)

    @property
    def tak_mode(self) -> bool:
        """TAK on: the app is a TAK station over the radio (positions and GeoChat) and nothing else.
        BBS SERVER wins if both were switched on in the settings file."""
        return bool(self.config.tak_enabled and self.config.configured and not self.bbs_mode and not self.kiss_mode)

    @property
    def exclusive_mode(self) -> str:
        return "kiss" if self.kiss_mode else "bbs" if self.bbs_mode else "tak" if self.tak_mode else ""

    def _not_in_bbs_mode(self) -> None:
        if self.kiss_mode:
            raise TransmitRefused("The network KISS server is on: everything else is off")
        if self.bbs_mode:
            raise TransmitRefused("BBS SERVER is on: everything else is off")
        if self.tak_mode:
            raise TransmitRefused("TAK is on: everything else is off")

    def _build(self, tx_enabled: bool) -> None:
        conf = self.config
        self.me = Address.parse(conf.callsign or "NOCALL")
        bbs = bool((conf.bbs_enabled or conf.tak_enabled) and conf.configured) or self.kiss_mode  # an exclusive mode
        self.accept_incoming = (conf.accept_incoming or conf.files_accept) and not bbs
        self.igate_rx = conf.igate_rx and not bbs
        self.igate_tx = conf.igate_tx and not bbs
        self._build_tnc()
        self.station = Station(
            StationConfig(str(self.me), conf.paths(), conf.symbol, conf.comment),
            self.send_frame, parse, self._on_packet, self._on_message, self._on_update, self._next_msg_number,
        )
        self.station.tx_enabled = tx_enabled
        self.station.on_own_sent = self.hearing.sent_packet
        self.station.on_own_heard = self._own_heard
        self.station.on_heard = self._station_heard
        self.station.on_object = self._object_heard
        self.station.ascii_messages = conf.message_ascii
        self.station.retry_delays = conf.retry_delays()
        self.station.retry_heard_seconds = (conf.msg_retry_heard_minutes * 60 or math.inf) if conf.msg_retry_heard else 0
        self.station.groups = frozenset(conf.groups())
        self.station.on_acked = self._message_acked
        self.station.on_failed = self._message_failed
        self.station.on_settled = self._message_settled
        self.station.on_later_try = self._message_sent_later
        self.station.tnc_ready = lambda: self.connection.connected
        self.station.is_ready = lambda: bool(self.aprsis and self.aprsis.connected and self.aprsis.verified)
        self.kiss_server: kissserver.KissServer | None = None
        if conf.kiss_server in ("rx", "full"):
            self.kiss_server = kissserver.KissServer(conf.kiss_server, int(conf.kiss_server_port),
                                                     self._kiss_transmit, self._on_update)
        self._build_bbs()
        self._build_gps()
        self.takgate: takgate.TakGateway | None = None
        if (conf.tak_net_out or conf.tak_net_in) and not self.bbs_mode and not self.kiss_mode:
            self.takgate = takgate.TakGateway(
                takgate.targets(conf.tak_net_targets, self.on_phone), conf.tak_net_in,
                lambda: list(self.station.heard.values()), self._tak_net_event, send=conf.tak_net_out,
                rf_only=conf.tak_net_rf_only, icons=conf.tak_net_icons, names=lambda: self.tactical_names)
        self.vara = None
        # VARA and Data2G run on a computer: a phone never talks to them (a setting from a computer's backup stays)
        if conf.vara_host and conf.configured and not self.exclusive_mode and not self.on_phone:
            self.vara = vara_mod.VaraClient(conf.vara_host, int(conf.vara_port or vara_mod.DEFAULT_PORT), str(self.me),
                                            self._vara_state, self._vara_text, self._on_update)
            self.vara.listen = self.accept_incoming  # a file (or a chat) from another station over VARA too
            self.vara.on_data = self._vara_data
        self._build_is()

    def _build_tnc(self) -> None:
        conf = self.config
        if conf.connection == "direwolf":  # the sound-card modem: started by the connection, stopped with us
            direwolf.MODEM.configure(direwolf.find_binary(conf.direwolf_path) or "",
                                     direwolf.make_config(conf.callsign, conf.direwolf_adevice, conf.direwolf_ptt,
                                                          conf.direwolf_port), self._folder)
        self.connection = KissConnection(
            TncSettings(kind=conf.connection, host=conf.host,
                        port=int(conf.direwolf_port if conf.connection == "direwolf" else conf.port), device=conf.device,
                        baudrate=int(conf.baudrate), txdelay_ms=conf.txdelay_ms or None,
                        persistence=conf.kiss_persistence or None, slottime_ms=conf.kiss_slottime_ms or None,
                        init_commands=conf.tnc_init_commands() if conf.connection in ("serial", "usb") else (),
                        exit_kiss=conf.tnc_exit_kiss and conf.connection in ("serial", "usb")),
            self._on_frame,
            self._on_connection_state,
        )

    def _build_is(self) -> None:
        conf = self.config
        self.station.send_is = None
        self.aprsis: AprsIsClient | None = None
        if conf.aprsis_on and conf.callsign and not self.exclusive_mode:
            code = conf.aprsis_passcode or passcode(str(self.me))
            area = self._is_area()
            self.aprsis = AprsIsClient(
                conf.aprsis_host, int(conf.aprsis_port), str(self.me), int(code), area,
                f"aprs-kiss {VERSION}", self._on_is_line, self._on_is_state,
            )
            self.station.send_is = self._send_own_to_is

    _is_center: tuple[float, float] | None = None

    def _is_area(self) -> str:
        """APRS-IS filter: the stations within the chosen radius of where we are (the GPS fix or the
        position typed in). Without it the server sends nothing but our own traffic.

        With the weather alerts on, the weather service's alert messages too (g/NWS*/SKY*: addressed to
        NWS-WARN, NWS_WARN, … and their full text to SKY plus the office, SKYFWD; an area filter brings none –
        they carry no position). To a filter typed in only g/NWS*, as always, unless it asks for them already:
        anything more is for whoever typed it to add. Only while we are in or near the US (nwsalert.near_us):
        elsewhere they would be thousands of alerts for places far away.

        The message groups (Settings › Messaging: ALL, QST, CQ…) are not asked for: g/ALL would bring them from
        anywhere in the world, with no way to keep them to a region. A filter typed in may ask for them itself."""
        if self.config.aprsis_filter:  # typed in whole (Settings › APRS-IS): sent as it is, never moved
            self._is_center = None
            typed = self.config.aprsis_filter.strip()
            asked = any(t.upper().startswith("G/") and "NWS" in t.upper() for t in typed.split())
            if self._want_nws() and not asked:
                typed = f"{typed} g/NWS*"
            return typed
        radius = int(self.config.aprsis_radius_km or 0)
        here = self.my_position()
        self._is_center = None  # not yet known: the first fix sets the area (a stale one would block that)
        if radius <= 0 or here is None:
            return ""
        self._is_center = here
        # g/BLN*: the bulletins too (they carry no position, the area alone leaves them out); the board
        # shows only those from stations within its distance
        return f"r/{here[0]:.3f}/{here[1]:.3f}/{radius} g/BLN*{'/NWS*/SKY*' if self._want_nws(here) else ''}"

    def _want_nws(self, here: tuple[float, float] | None = None) -> bool:
        """Ask APRS-IS for the weather service's alerts: on, and we are in or near the US."""
        here = here or self.my_position()
        return bool(self.config.nws_alerts and here and nwsalert.near_us(*here))

    def refresh_is_filter(self) -> None:
        """The APRS-IS filter sent again (the weather alerts switched on or off): at once, no reconnecting."""
        if self.aprsis:
            self.aprsis.set_filter(self._is_area())

    def set_is_radius(self, km: int) -> None:
        """Chosen on the map: the server is asked for the new area at once (no reconnecting)."""
        self.config.aprsis_radius_km = int(km)
        if self.aprsis:
            self.aprsis.set_filter(self._is_area())

    def _follow_is_area(self) -> None:
        """The GPS moved (or got its first fix): the APRS-IS area follows, past a tenth of its radius."""
        if not self.aprsis or self.config.aprsis_filter:  # a filter typed in does not follow the GPS
            return
        here = self.my_position()
        if here is None:
            return
        radius = int(self.config.aprsis_radius_km or 0)
        if self._is_center is not None:
            moved_km = ((here[0] - self._is_center[0]) * 111) ** 2 + ((here[1] - self._is_center[1]) * 72) ** 2
            if moved_km < (max(radius, 10) / 10) ** 2:
                return
        self.aprsis.set_filter(self._is_area())

    # ─── own position: typed in, or from a GPS (USB module, gpsd, the phone's) ───

    def _build_gps(self) -> None:
        old = getattr(self, "gps", None)
        self.gps, self.gps_error, self._gps_shown = None, "", None
        conf = self.config
        if conf.gps_source == "phone" and not self.bbs_mode:
            self.gps = PushedGps(self._on_gps_fix, self._on_update)  # the app pushes the phone's fixes
            if isinstance(old, PushedGps):  # settings saved: where we are is still known (APRS-IS area, beacon)
                self.gps.fix, self.gps.connected = old.fix, old.connected
            return
        if conf.gps_source == "gpsd" and not self.bbs_mode:
            self.gps = GpsdReader(conf.gpsd_host, int(conf.gpsd_port or 0), self._on_gps_fix, self._on_update)
            return
        if conf.gps_source != "usb" or self.bbs_mode:
            return
        if not conf.gps_device:
            self.gps_error = "No GPS port chosen"
            return
        if conf.connection == "serial" and conf.device and conf.gps_device == conf.device:
            self.gps_error = "The GPS must be on another port than the TNC"
            return
        self.gps = GpsReader(conf.gps_device, int(conf.gps_baudrate or 0), self._on_gps_fix, self._on_update)

    def _on_gps_fix(self, fix: GpsFix) -> None:
        # Announce it only when something visible changes (about 1 m, the satellites, the fix).
        shown = (fix.usable(), round(fix.latitude or 0, 5), round(fix.longitude or 0, 5), fix.satellites)
        if fix.usable():
            station_track(self.my_track, time.time(), fix.latitude, fix.longitude, MY_TRACK_POINTS)
            self.way_recorder.add(time.time(), fix.latitude, fix.longitude)
        if shown != self._gps_shown:
            self._gps_shown = shown
            self._follow_is_area()
            self._emit("gps")
            self._on_update()

    def gps_fix(self) -> GpsFix | None:
        """The GPS fix when there is a usable one."""
        return self.gps.fix if self.gps and self.gps.fix.usable() else None

    def my_position(self) -> tuple[float, float] | None:
        """Where we are: the GPS fix when there is one, else the position typed in Settings."""
        fix = self.gps_fix()
        if fix:
            return fix.latitude, fix.longitude
        conf = self.config
        return (conf.latitude, conf.longitude) if conf.has_position else None

    def _position_comment(self, comment: str, motion: bool = True) -> str:
        """Course and speed, and the APRS altitude extension (/A=feet), when the GPS knows them and the
        privacy settings let them out. motion False: no course and speed (a compressed position has its own)."""
        fix = self.gps_fix()
        if not fix:
            return comment
        conf = self.config
        moving = course_speed(fix.course, fix.speed_kmh) if conf.send_motion and motion else ""  # "088/036"
        if fix.altitude_m is not None and conf.send_altitude:
            comment = f"/A={max(0, round(fix.altitude_m / 0.3048)):06d} {comment}".rstrip()
        return moving + comment

    # ─── TAK ──────────────────────────────────────────────────────────────

    @staticmethod
    def _monitor_line(frame: Frame) -> str:
        """TNC-style line; TAK frames (binary protobuf) and NET/ROM (PID 0xCF) are shown decoded."""
        if frame.pid == netrom.PID_NETROM and frame.info:
            text = netrom.describe(frame.info, frame.destination.call)
            if text:
                return f"{dataclasses.replace(frame, info=b'').monitor()}: {text}"
        if frame.is_ui and frame.destination.call in (tak.DESTINATION, uvcore.DESTINATION):
            text = (tak.monitor_text if frame.destination.call == tak.DESTINATION else uvcore.monitor_text)(frame.info)
            if text:
                return f"{frame.source}>{frame.destination} <UI>: {text}"
        return frame.monitor()

    @property
    def tak_uid(self) -> str:
        return str(self.me)

    @property
    def tak_callsign(self) -> str:
        return (self.config.tak_callsign or "").strip() or str(self.me)

    def _tak_frame(self, frame: Frame) -> None:
        try:
            ev = tak.decode(frame.info)
        except (ValueError, IndexError) as err:
            self._monitor(f"? TAK frame not understood ({err})")
            return
        if ev.uid == self.tak_uid or ev.uid.startswith(f"GeoChat.{self.tak_uid}."):
            return  # our own, back from a digipeater
        now = time.time()
        if ev.type == tak.TYPE_CHAT:
            chat = ev.extra
            to = chat.get("to") or "All"
            if to not in ("All", tak.ALL_CHAT, self.tak_uid):
                return  # a private message for someone else
            self._tak_chat_add({"time": now, "from": chat.get("sender") or str(frame.source),
                                "uid": ev.uid.split(".")[1] if ev.uid.count(".") >= 3 else str(frame.source),
                                "to": to, "text": chat.get("text", ""), "out": False})
            return
        if ev.lat == 0.0 and ev.lon == 0.0:
            return
        self.tak_stations[ev.uid] = {"uid": ev.uid, "callsign": ev.callsign or ev.uid, "type": ev.type,
                                     "team": ev.team, "role": ev.role, "lat": ev.lat, "lon": ev.lon,
                                     "hae": None if ev.hae >= tak.UNKNOWN else ev.hae, "speed": ev.speed,
                                     "course": ev.course, "battery": ev.battery, "stale": ev.stale_ms / 1000,
                                     "received": now, "via": str(frame.source)}
        self._emit("tak", {"uid": ev.uid})
        self._on_update()

    def _tak_net_event(self, ev: tak.TakEvent, sender: str) -> None:
        """A TAK user's position heard on the network (ATAK, WinTAK, iTAK): a TAK station on the map."""
        if not ev.type.startswith("a-") or (ev.lat == 0.0 and ev.lon == 0.0):
            return  # GeoChat, drawings, routes…: not shown (yet)
        now = time.time()
        self.tak_stations[ev.uid] = {"uid": ev.uid, "callsign": ev.callsign or ev.uid, "type": ev.type,
                                     "team": ev.team, "role": ev.role, "lat": ev.lat, "lon": ev.lon,
                                     "hae": None if ev.hae >= tak.UNKNOWN else ev.hae, "speed": ev.speed,
                                     "course": ev.course, "battery": ev.battery,
                                     "stale": ev.stale_ms / 1000 if ev.stale_ms else now + 10 * 60,
                                     "received": now, "via": f"net {sender}".strip(), "net": True}
        self._emit("tak", {"uid": ev.uid})
        self._on_update()

    # ─── UV-CORE (ATAK with a BTECH UV-PRO: its own packets, to OPENRL) ─────────

    @property
    def uvcore_wire(self) -> str:
        """Our name in UV-CORE's packets (6 characters, as the plugin shortens names)."""
        return uvcore.wire_callsign(self.tak_callsign)

    def _uvcore_station(self, uid: str, callsign: str, lat: float, lon: float, now: float, via: str, wire: str,
                        **more: Any) -> None:
        if lat == 0.0 and lon == 0.0:
            return
        self.tak_stations[uid] = {"uid": uid, "callsign": callsign or wire, "type": more.get("type") or tak.TYPE_PLI,
                                  "team": more.get("team") or "", "role": more.get("role") or "",
                                  "lat": lat, "lon": lon, "hae": more.get("hae"), "speed": more.get("speed") or 0.0,
                                  "course": more.get("course") or 0.0, "battery": more.get("battery"),
                                  "stale": now + 15 * 60, "received": now, "via": via, "uvcore": wire}
        self._emit("tak", {"uid": uid})
        self._on_update()

    def _uvcore_frame(self, frame: Frame) -> None:
        packet = uvcore.decode(frame.info)
        if packet is None:
            self._monitor("? UV-CORE frame not understood (encrypted, or not a UV-CORE packet)")
            return
        now, via, me = time.time(), str(frame.source), self.uvcore_wire
        if packet.kind == uvcore.GPS and (g := uvcore.read_gps(packet.value)):
            if g["wire"] == me:
                return  # our own, back from a digipeater
            self._uvcore_station(f"uvcore:{g['wire']}", g["callsign"], g["lat"], g["lon"], now, via, g["wire"],
                                 hae=g["alt"], speed=g["speed"], course=g["course"], battery=g["battery"],
                                 team=g["team"])
        elif packet.kind == uvcore.CHAT and (c := uvcore.read_chat(packet.value)):
            if c["sender"] == me:
                return
            direct = not uvcore.is_broadcast(c["room"])
            if direct and c["room"].upper() != me:
                return  # a private message for someone else
            uid = f"uvcore:{c['sender']}"
            name = self.tak_stations.get(uid, {}).get("callsign") or c["sender"]
            self._tak_chat_add({"time": now, "from": name, "uid": uid, "to": self.tak_uid if direct else "All",
                                "text": c["text"], "out": False})
            if direct:  # the plugin waits for this; without it, it sends the message again
                self._spawn(self._uvcore_send(uvcore.ack_packet(c["id"], uvcore.DELIVERED)))
        elif packet.kind == uvcore.ACK and (a := uvcore.read_ack(packet.value)):
            for entry in self.tak_chat:
                if entry.get("out") and entry.get("uvcore_id") == a[0]:
                    entry["delivered"] = True
                    self._emit("tak", {"chat": entry})
        elif packet.kind == uvcore.PING and (p := uvcore.read_ping(packet.value)):
            if p[0] != me and (not p[1] or p[1].upper() == me) and now - self._uvcore_pinged > 60:
                self._uvcore_pinged = now  # who is there: our position is the answer
                self._spawn(self._uvcore_answer())
        elif packet.kind in (uvcore.COT, uvcore.COT_FRAGMENT):
            data = packet.value if packet.kind == uvcore.COT else self._uvcore_parts.add(packet.value, now)
            event = uvcore.read_cot(data) if data else None
            if not event:
                return
            chat = event.get("chat")
            if chat:
                if chat["sender"] and uvcore.wire_callsign(chat["sender"]) == me:
                    return
                room = chat["room"]
                if not uvcore.is_broadcast(room) and room not in (self.tak_callsign, self.tak_uid, me):
                    return
                self._tak_chat_add({"time": now, "from": chat["sender"] or via, "uid": event["uid"].split(".")[1]
                                    if event["uid"].count(".") >= 3 else via,
                                    "to": "All" if uvcore.is_broadcast(room) else self.tak_uid,
                                    "text": chat["text"], "out": False})
            elif "lat" in event and event["uid"] and not event["type"].startswith("b-"):
                wire = uvcore.wire_callsign(event.get("callsign") or "")
                if wire == me:
                    return
                self._uvcore_station(event["uid"], event.get("callsign") or event["uid"], event["lat"], event["lon"],
                                     now, via, wire, type=event["type"], team=event.get("team"),
                                     role=event.get("role"), hae=event.get("hae"), speed=event.get("speed"),
                                     course=event.get("course"))

    async def _uvcore_send(self, packet: bytes) -> None:
        with contextlib.suppress(TransmitRefused, ConnectionError, ValueError):
            await self.send_frame(Frame(Address.parse(uvcore.DESTINATION), self.me, [], packet).encode())

    async def _uvcore_answer(self) -> None:
        with contextlib.suppress(TransmitRefused, ConnectionError, ValueError):
            await self.send_tak_position()

    def _tak_chat_add(self, entry: dict[str, Any]) -> None:
        if not entry.get("out") and self.config.is_blocked(entry.get("from")):
            return
        self.tak_chat.append(entry)
        self._emit("tak", {"chat": entry})

    async def _tak_send(self, event: tak.TakEvent) -> None:
        payload = event.encode()
        await self.send_frame(Frame(Address.parse(tak.DESTINATION), self.me, [], payload).encode())

    async def send_tak_position(self) -> None:
        """Our position as a TAK PLI: from the GPS when it has a fix (with altitude, speed and course)."""
        if not self.tak_mode:
            raise TransmitRefused("TAK is off")
        here = self.my_position()
        if not here:
            raise ValueError("No position set")
        fix = self.gps_fix()
        interval = max(1, int(self.config.tak_interval_min or 0) or 5)
        hae = fix.altitude_m if fix and fix.altitude_m is not None else None
        speed = (fix.speed_kmh or 0) / 3.6 if fix else 0.0
        course = (fix.course or 0) if fix else 0.0
        await self._tak_send(tak.pli(self.tak_uid, self.tak_callsign, *here, team=self.config.tak_team,
                                     role=self.config.tak_role, hae=hae, speed=speed, course=course,
                                     stale_s=interval * 60 * 3))
        if self.config.tak_uvcore:  # the same for ATAK with UV-CORE, in its own packet
            await self.send_frame(Frame(Address.parse(uvcore.DESTINATION), self.me, [], uvcore.gps_packet(
                self.uvcore_wire, self.tak_callsign, *here, hae, speed, course,
                team=self.config.tak_team)).encode())

    async def send_tak_chat(self, text: str, to_uid: str = "", to_callsign: str = "") -> None:
        """GeoChat to everybody, or to one station (its uid)."""
        if not self.tak_mode:
            raise TransmitRefused("TAK is off")
        text = text.strip()
        if not text:
            return
        wire = self.tak_stations.get(to_uid, {}).get("uvcore") if to_uid else None
        mid = uvcore.new_message_id()
        if not wire:  # TAK Protocol: everybody, or a TAK station (a UV-CORE one gets only its own format)
            for event in tak.geochat_events(self.tak_uid, self.tak_callsign, text, to_uid, to_callsign):
                await self._tak_send(event)
        if wire or (not to_uid and self.config.tak_uvcore):
            await self.send_frame(Frame(Address.parse(uvcore.DESTINATION), self.me, [], uvcore.chat_packet(
                self.uvcore_wire, wire or uvcore.ALL, mid, text)).encode())
        self._tak_chat_add({"time": time.time(), "from": self.tak_callsign, "uid": self.tak_uid,
                            "to": to_uid or "All", "to_callsign": to_callsign, "text": text, "out": True,
                            **({"uvcore_id": mid} if wire else {})})

    async def _tak_loop(self) -> None:
        await asyncio.sleep(5)  # let the TNC connect first
        if self.config.tak_uvcore and self.station.tx_enabled:  # UV-CORE stations: who is there (they answer)
            await self._uvcore_send(uvcore.ping_packet(self.uvcore_wire))
        while True:
            minutes = int(self.config.tak_interval_min or 0)
            if minutes > 0 and self.station.tx_enabled:
                with contextlib.suppress(TransmitRefused, ConnectionError, ValueError):
                    await self.send_tak_position()
            await asyncio.sleep(max(1, minutes) * 60)

    # ─── BBS server ───────────────────────────────────────────────────────

    def bbs_folder(self) -> Path:
        return (self._folder or data_dir()) / "bbs"

    def _build_bbs(self) -> None:
        self.bbs, self.bbs_call, self.bbs_error = None, None, ""
        conf = self.config
        if not (conf.bbs_enabled and conf.configured):
            return
        try:
            call = Address(self.me.call, int(conf.bbs_ssid))
            if call == self.me:
                raise BbsConfigError(f"The BBS needs another SSID than the station ({call})")
            self.bbs = BbsServer(self.bbs_folder(), str(call), VERSION, self._bbs_send, self._bbs_disconnect,
                                 lambda: self._emit("bbs"), conf.language or "en")
            self.bbs_call = call
        except (BbsConfigError, ValueError, OSError) as err:
            self.bbs_error = str(err)
            _LOGGER.warning("BBS server not started: %s", err)

    def bbs_reload(self) -> None:
        """Read bbs.toml again without dropping the connected users."""
        if self.bbs:
            self.bbs.reload()

    def _bbs_frame(self, frame: Frame, back: list[Address]) -> None:
        key = str(frame.source)
        sess = self.bbs_sessions.get(key)
        if sess is None or sess.state == DISCONNECTED:
            if frame.kind == "SABM" and self.station.tx_enabled and self.bbs and self.bbs.can_accept(key):
                sess = self._new_bbs_session(frame.source, back)
            elif key in self._busy and self._busy[key].state != DISCONNECTED:
                self._busy[key].handle(frame)  # the "all lines busy" link, saying it and parting
                return
            elif frame.kind == "SABM" and self.station.tx_enabled and self.bbs and self.bbs.allowed(key):
                self._busy_session(frame.source, back)
                return
            else:
                if (frame.kind == "SABM" or (frame.command and frame.poll_final)) and self.station.tx_enabled:
                    reply = Frame(frame.source, self.bbs_call, back, b"", U_DM | (PF if frame.poll_final else 0),
                                  None, False)
                    self._spawn(self._send_quietly(reply.encode()))
                return
        sess.handle(frame)

    def link_t2(self) -> float | None:
        """Connected mode: seconds to wait after the peer's frame before answering (None = by the frame's length)."""
        ms = int(self.config.ax25_t2_ms or 0)
        return ms / 1000 if ms > 0 else None

    def _busy_session(self, remote: Address, path: list[Address]) -> None:
        """Every BBS line is taken: connect, say so, and part (the caller learns why, a DM would not tell)."""
        sess = Session(self.bbs_call, remote, path, self.send_frame, lambda _t: None, lambda _s, _r: None)
        sess.t2 = self.link_t2()

        def on_state(state: str, _reason: str) -> None:
            if state == CONNECTED:
                with contextlib.suppress(ConnectionError):
                    sess.send_text(BBS_BUSY_TEXT + "\r")
                sess.disconnect()
            elif state == DISCONNECTED:
                self._busy.pop(str(remote), None)

        sess._on_state = on_state
        self._busy[str(remote)] = sess
        sess.handle(Frame(self.bbs_call, remote, [], b"", U_SABM | PF, None, True))

    def _new_bbs_session(self, remote: Address, path: list[Address]) -> Session:
        key = str(remote)

        def on_text(text: str) -> None:
            if self.bbs:
                self.bbs.receive(key, text)

        def on_state(state: str, _reason: str) -> None:
            if not self.bbs:
                return
            if state == "connected":
                self.bbs.connected(key)
            elif state == DISCONNECTED:
                self.bbs.disconnected(key)
                self.bbs_sessions.pop(key, None)
            self._emit("bbs")

        sess = Session(self.bbs_call, remote, path, self.send_frame, on_text, on_state)
        sess.t2 = self.link_t2()
        self.bbs_sessions[key] = sess
        return sess

    def _bbs_send(self, remote: str, text: str) -> None:
        sess = self.bbs_sessions.get(remote)
        if sess:
            sess.send_text(text)

    def _bbs_disconnect(self, remote: str) -> None:
        sess = self.bbs_sessions.get(remote)
        if sess:
            sess.disconnect()

    async def _bbs_loop(self) -> None:
        while True:
            await asyncio.sleep(BBS_TICK_SECONDS)
            if not self.bbs:
                continue
            text = self.bbs.tick()
            if text and self.station.tx_enabled and self.bbs_call:
                frame = Frame(Address.parse("MAIL"), self.bbs_call, [], text.encode("utf-8"))
                with contextlib.suppress(TransmitRefused, ConnectionError):
                    await self.send_frame(frame.encode())

    # ─── lifecycle ────────────────────────────────────────────────────────

    async def start(self) -> None:
        if not self._loaded:
            stored = await asyncio.to_thread(load_state, self._folder)
            self._msg_counter = int(stored.get("msg_counter", 0))
            self.telemetry.seq = int(stored.get("telemetry_seq", 0) or 0)
            self.thursday.extend(stored.get("thursday", []))
            for m in stored.get("messages", []):  # HOTG relays kept as messages by older versions: to Thursday
                if m.get("direction") == "in" and thursday.is_group_text(m.get("text", "")):
                    self.thursday.append({"time": m.get("time", 0), "from": m.get("from", ""), "kind": "in",
                                          "text": thursday.strip_prefix(m.get("text", "")), "via": m.get("via")})
                else:
                    if m.pop("pending", None) and m.get("msg_no"):
                        self._left_waiting(m)
                    self.messages.append(m)
            if len(self.thursday) > 1:
                ordered = sorted(self.thursday, key=lambda e: e.get("time", 0))
                self.thursday.clear()
                self.thursday.extend(ordered)
            self.messages_deleted = dict(stored.get("messages_deleted") or {})
            self.aprsfi_synced = float(stored.get("aprsfi_synced", 0) or 0)
            self.tacticals = tactical.from_state(stored.get("tactical"))
            self.tactical_names = tactical.names(self.tacticals)
            self.thursday_joined = float(stored.get("thursday_joined", 0) or 0)
            self.thursday_cq = float(stored.get("thursday_cq", 0) or 0)
            self.ota.extend(stored.get("ota", []))
            self.ota_state = ota.State.from_dict(stored.get("ota_state"), time.time())
            # stored before there was a count of unread answers: what is there was read
            answers = [x.get("time", 0) for x in self.ota if x.get("kind") == "in"]
            self.ota_seen = float(stored.get("ota_seen") or max(answers, default=0))
            if "ota_log" in stored:
                self.ota_log = [q for q in stored.get("ota_log") or [] if isinstance(q, dict)]
                self.ota_awards = [a for a in stored.get("ota_awards") or [] if isinstance(a, dict)]
            else:  # the log is new: the QSOs still in the talk with the bot come in
                self.ota_log, self.ota_awards = ota.log_from_feed(self.ota, self.my_position())
            for e in self.ota:  # the ops the bot told about lately, back in the list
                if e.get("kind") in ("data", "in") and time.time() - e.get("time", 0) < ota.MAX_OP_MINUTES * 60:
                    self._ota_read(e.get("text", ""), e.get("time", 0))
            self.board.load(stored.get("bulletins"))
            if self.config.nws_alerts and any((e.get("alert") or {}).get("areas") for e in self.board.heard):
                self._want_nws_areas()
            self.objects.load(stored.get("objects"))
            self.mesnet.load(stored.get("mesnet"))
            # the stations heard in the last day, back on the map after a restart or an update
            self.station.restore_heard(await asyncio.to_thread(load_heard, self._folder))
            self.objects.resume(time.time())
            for e in self.objects.live():
                if not (e.get("off") and e.get("next") is None):  # an off one is not on the map, or it is another's
                    self._note_object(e, "is")
            self._loaded = True
            self._listen_for_failed()
        self.running = True
        self._spawn(self._heard_save_loop())
        self._spawn(self._silent_loop())
        if not self.config.configured:
            self._on_update()
            return  # nothing to connect to before the callsign is set
        if self.config.tnc_enabled:  # off: no TNC wanted (its settings kept); APRS-IS and the rest go on
            await self.connection.start()
        if self.kiss_server and self.config.kiss_port_clash():
            self.kiss_server.last_error = f"port {self.kiss_server.port} is the TNC's own"
        elif self.kiss_server:
            await self.kiss_server.start()
        if self.aprsis:
            await self.aprsis.start()
        if self.config.beacon_minutes and not self.exclusive_mode:
            self._beacon_task = asyncio.create_task(self._beacon_loop(), name="aprs_kiss_beacon")
        if not self.exclusive_mode:
            self._tracker_task = asyncio.create_task(self._tracker_loop(), name="aprs_kiss_tracker")
            self._bulletin_task = asyncio.create_task(self._bulletin_loop(), name="aprs_kiss_bulletins")
            if pirecover.is_raspberry():
                if self.usb_recovery is None:  # kept over a restart of the engine (Settings saved): what it knows
                    self.usb_recovery = pirecover.UsbRecovery(self, self._folder or data_dir())
                self._recover_task = asyncio.create_task(self.usb_recovery.run(), name="aprs_kiss_usb_recovery")
            if self.config.telemetry_via:
                self._telemetry_task = asyncio.create_task(self._telemetry_loop(), name="aprs_kiss_telemetry")
        if self.config.api_enabled and self.config.api_key and self.exclusive_mode in ("", "kiss"):
            # the network KISS server alone: the API only reads (a display next to the radio shows the server)
            self.api = objects_api.ObjectsApi(self, self.config.api_key,
                                              "0.0.0.0" if self.config.api_lan else "127.0.0.1",  # noqa: S104
                                              int(self.config.api_port or objects_api.DEFAULT_PORT))
            await self.api.start()
        if self.bbs:
            self._bbs_task = asyncio.create_task(self._bbs_loop(), name="aprs_kiss_bbs")
        if self.gps:
            await self.gps.start()
        if self.vara:
            await self.vara.start()
        if self.takgate:
            try:
                await self.takgate.start()
            except OSError as err:
                self.takgate.last_error = str(err)
                _LOGGER.warning("TAK on the network not started: %s", err)
        if self.tak_mode:
            self._tak_task = asyncio.create_task(self._tak_loop(), name="aprs_kiss_tak")
        self.aprsfi_wanted()
        self._on_update()

    def _drop_sessions(self) -> None:
        """The packet links and their file transfers, ours and the BBS's: gone with the TNC."""
        for s in self.sessions.values():
            s.close()
        self.sessions.clear()
        for key in list(self._yapp):
            self._transfer_link_gone(key, "stopped")
        self._offers.clear()
        for s in self.bbs_sessions.values():
            s.close()
        self.bbs_sessions.clear()
        if self.bbs:
            self.bbs.conns.clear()

    async def stop(self) -> None:
        self.running = False
        self.mesnet.close()
        if self.kiss_server:
            await self.kiss_server.stop()
        if self.api:
            await self.api.stop()
            self.api = None
        self._drop_sessions()
        if self.gps:
            await self.gps.stop()
        if self.vara:
            await self.vara.stop()
        if self.takgate:
            await self.takgate.stop()
        if self._tak_task:
            self._tak_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tak_task
            self._tak_task = None
        if self._bbs_task:
            self._bbs_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._bbs_task
            self._bbs_task = None
        if self._beacon_task:
            self._beacon_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._beacon_task
            self._beacon_task = None
        if self._recover_task:
            self._recover_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._recover_task
            self._recover_task = None
        if self._bulletin_task:
            self._bulletin_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._bulletin_task
            self._bulletin_task = None
        if self._telemetry_task:
            self._telemetry_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._telemetry_task
            self._telemetry_task = None
        if self._tracker_task:
            self._tracker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tracker_task
            self._tracker_task = None
        for task in list(self._tasks):
            task.cancel()
        await self.station.close()
        if self.aprsis:
            await self.aprsis.stop()
        await self.connection.stop()
        await direwolf.MODEM.stop()  # after the link: nothing restarts it then; nothing when it does not run
        await self.save()
        await self.save_heard()

    async def reconfigure(self, config: Config) -> None:
        """Apply new settings: stop, rebuild, start again. History and the Transmit switch stay, also when the
        callsign changes (another profile, another SSID): on stays on, off stays off."""
        tx = self.station.tx_enabled and config.configured
        heard, before = self.station.heard, self.station
        await self.stop()
        asked = ("adsb_source", "adsb_receiver", "adsb_key", "adsb_adsbx_key")
        if any(getattr(config, k) != getattr(self.config, k) for k in asked):
            self.adsb.clear()  # another source, address or key: not the old one's answer (or error) any more
        self.config = config
        self._build(tx_enabled=tx)
        self.station.heard = heard  # the stations heard stay on the map and in the list
        await self.start()
        if before.me == self.station.me and not self.exclusive_mode:
            self.station.carry_on(before)
        else:
            before.give_up()
        self._listen_for_failed()

    async def switch_link(self, config: Config, link: str) -> None:
        """New settings in which only this link was switched on or off ("tnc", "is", "gps"; the top bar): the others
        run on – the radio stays connected and its packet links open when APRS-IS or the GPS is switched."""
        if not (self.running and self.config.configured):
            await self.reconfigure(config)
            return
        self.config = config
        if link == "tnc":
            self._drop_sessions()  # nothing carries them any more
            await self.connection.stop()
            await direwolf.MODEM.stop()
            self._build_tnc()
            if config.tnc_enabled:
                await self.connection.start()
        elif link == "is":
            if self.aprsis:
                await self.aprsis.stop()
            self._build_is()
            if self.aprsis:
                await self.aprsis.start()
        else:
            if self.gps:
                await self.gps.stop()
            self._build_gps()
            if self.gps:
                await self.gps.start()
            self._follow_is_area()  # the position typed in may be elsewhere
        self._on_update()

    def forget_heard(self) -> int:
        """All heard stations forgotten (a new place, a test, an event): the list and the map start empty and
        fill again with what is heard from now on. Messages, objects and the history stay. Returns how many."""
        n = len(self.station.heard)
        self.station.heard.clear()
        self._heard_dirty = True
        self._spawn(self.save_heard())
        self._emit("stations_cleared", {"count": n})
        return n

    async def save_heard(self) -> None:
        self._heard_dirty = False
        await asyncio.to_thread(save_heard, self.station.heard_state(), self._folder)

    async def _heard_save_loop(self) -> None:
        while True:
            await asyncio.sleep(HEARD_SAVE_SECONDS)
            if self._heard_dirty:
                await self.save_heard()

    async def _silent_loop(self) -> None:
        """Every half minute: a highlighted callsign not heard for the chosen minutes (Settings › Notifications)."""
        while True:
            await asyncio.sleep(30)
            self.check_silent(time.time())

    def check_silent(self, now: float) -> None:
        minutes = self.config.watch_silent_min
        if not minutes:
            return
        chosen = watch.calls(self.config.tracked_callsigns)
        entries = [e for e in self.station.heard.values() if watch.watched(e["call"], chosen)
                   and (e.get("last_heard") or 0) >= self.started_at]  # heard in this run: only those can go silent
        for alert in self.watch.check_silent(entries, now, minutes):
            self._emit("station_alert", alert)

    def acknowledge_emergency(self, call: str | None = None) -> int:
        """The red EMERGENCY bar seen: acknowledged (one station, or all of them)."""
        n = self.emergencies.acknowledge(call)
        if n:
            self._emit("emergency_ack", {"call": call})
        return n

    async def save(self) -> None:
        if self._save_handle:
            self._save_handle.cancel()
            self._save_handle = None
        await asyncio.to_thread(save_state, self._state(), self._folder)

    def _messages_state(self) -> list[dict[str, Any]]:
        """The messages as saved: ours still waiting for an ack say so ("pending"), and how often they were sent."""
        waiting = {(m.msg_id, m.to.upper()): m.tries for m in self.station.outgoing.values() if m.state == "pending"}
        return [m | {"pending": True, "tries": waiting[key]} if m["direction"] == "out"
                and (key := (str(m.get("msg_no")), m["to"].upper())) in waiting else m for m in self.messages]

    def _left_waiting(self, m: dict[str, Any]) -> None:
        """A saved message of ours that was still repeated when the app closed: nobody knows whether it got there, so
        it is not acknowledged (Re-TX at hand); an ack that comes late still counts."""
        m["failed"] = True
        via = m.get("via") if m.get("via") in STATION_VIA else "both"
        self.station.outgoing[str(m["msg_no"])] = OutgoingMessage(
            str(m["msg_no"]), m["to"], m.get("text", ""), m.get("time", 0), state="failed", via=via)

    def _listen_for_failed(self) -> None:
        """Retry on heard: also our messages given up before (the app was closed, or the option was off), not too long
        after they last went out; oldest first. Not those cancelled, rejected, or given up by this very option."""
        seconds = min(self.station.retry_heard_seconds, HEARD_AGAIN_MAX_SECONDS)
        if not seconds or self.exclusive_mode:
            return
        now = time.time()
        for m in self.messages:
            msg_no = str(m.get("msg_no") or "")
            left = (m.get("last_tx") or m.get("time") or 0) + seconds - now
            if (m["direction"] != "out" or not m.get("failed") or m.get("gave_up") or left <= 0 or not msg_no
                    or msg_no.startswith("noack") or m["from"].upper() != str(self.me).upper()):
                continue
            msg = self.station.outgoing.get(msg_no)
            if msg is None:
                self._left_waiting(m)
                msg = self.station.outgoing[msg_no]
            elif msg.state != "failed" or msg.to.upper() != m["to"].upper():  # its number is another message's now
                continue
            msg.tries = m["tries"] if isinstance(m.get("tries"), int) else msg.tries or len(self.station.retry_delays) + 1
            m.pop("failed")
            self.station.listen_again(msg, min(left, seconds))

    def _state(self) -> dict[str, Any]:
        return {"msg_counter": self._msg_counter, "messages": self._messages_state(), "thursday": list(self.thursday),
                "thursday_joined": self.thursday_joined, "thursday_cq": self.thursday_cq,
                "ota": list(self.ota), "ota_state": self.ota_state.as_dict(), "ota_log": self.ota_log,
                "ota_awards": self.ota_awards, "ota_seen": self.ota_seen, "bulletins": self.board.state(), "objects": self.objects.state(),
                "telemetry_seq": self.telemetry.seq, "messages_deleted": self.messages_deleted,
                "aprsfi_synced": self.aprsfi_synced, "mesnet": self.mesnet.state(),
                "tactical": tactical.to_state(self.tacticals)}

    def _schedule_save(self) -> None:
        if self._save_handle:
            return
        loop = asyncio.get_running_loop()
        self._save_handle = loop.call_later(SAVE_DELAY, lambda: self._spawn(self.save()))

    # ─── ADS-B aircraft (map only) ─────────────────────────────────────────

    def adsb_want(self, lat: float, lon: float) -> None:
        """The map is on screen around this point and wants aircraft: asking starts (or goes on). It stops by
        itself IDLE_SECONDS after the map last asked (another screen, the app in the background)."""
        if self.config.adsb_source == "off" or not self.running:
            return
        self.adsb.want(lat, lon)
        if self._adsb_task is None or self._adsb_task.done():
            self._adsb_task = asyncio.get_running_loop().create_task(self._adsb_loop(), name="aprs_kiss_adsb")
            self._tasks.add(self._adsb_task)
            self._adsb_task.add_done_callback(self._tasks.discard)

    def adsb_middle(self) -> tuple[float, float]:
        """The middle of the circle an online source is asked about: where we are, or the middle of the map (Settings;
        or while we don't know where we are)."""
        here = self.my_position() if self.config.adsb_near_me else None
        return here or self.adsb.wanted_where or self.my_position() or (0.0, 0.0)

    def adsb_check(self) -> None:
        """Settings is on screen: ask the chosen source as the map would (around the map's last middle, else where
        we are), so its state shows there while it is being set up."""
        where = self.adsb.wanted_where or self.my_position() or (0.0, 0.0)
        self.adsb_want(*where)

    def adsb_status(self) -> dict[str, Any] | None:
        """How the aircraft source (as saved) answers: None while it is off. `connecting`: asked and not answered
        yet (asking again while connected is not said); `error`: how the last try ended, `retry_in`: seconds to
        the next one."""
        source = self.config.adsb_source
        if source == "off":
            return None
        fresh = self.adsb.updated and time.time() - self.adsb.updated < max(30.0, 3 * adsb.interval(source))
        connected = bool(fresh) and not self.adsb.error
        return {"source": source, "error": self.adsb.error, "connected": connected,
                "connecting": not connected and (self.adsb.trying or not self.adsb.error),
                "retry_in": self.adsb.retry_in(),
                "aircraft": len(self.adsb.aircraft),
                "where": self.adsb.local_url if source == "local" else adsb.SITES.get(source, source)}

    def _adsb_monitor(self, found: list[dict[str, Any]]) -> None:
        """The aircraft for the frame monitor: a line when one is first heard, then at most every
        adsb.MONITOR_SECONDS while it keeps sending (an emergency squawk at once)."""
        logged = self._adsb_logged
        for ac in found:
            before = logged.get(ac["hex"])
            every = 5 if adsb.emergency(ac) else adsb.MONITOR_SECONDS
            if before is not None and ac["time"] - before < every:
                continue
            logged[ac["hex"]] = ac["time"]
            entry = f"{time.strftime('%H:%M:%S')} << {adsb.monitor_line(ac)}"
            self.monitor_adsb.append(entry)
            self._emit("adsb_line", {"line": entry})
        for hexid in [h for h in logged if h not in self.adsb.aircraft]:
            del logged[hexid]

    async def _adsb_loop(self) -> None:
        agent = f"aprs-kiss/{VERSION} (+https://github.com/michalsiman/aprs-kiss-app)"
        failures = 0
        source = ""
        hold_until = 0.0  # the service asked us to wait (429) until then (monotonic)
        while self.running and self.adsb.wanted():
            conf = self.config
            if conf.adsb_source != source:  # another source chosen: the old one's aircraft go
                if source:
                    self.adsb.clear()
                source, hold_until, failures = conf.adsb_source, 0.0, 0
            if source == "off":
                self.adsb.clear()
                break
            if time.monotonic() < hold_until:
                await asyncio.sleep(1)  # waiting as asked; a change of source is noticed within a second
                continue
            self.adsb.trying, self.adsb.next_try_at = True, None
            if self.adsb_status()["connecting"]:
                self._emit("adsb")  # shown while the answer is awaited (up to adsb.TIMEOUT)
            try:
                lat, lon = self.adsb_middle()
                if source == "local":
                    payload, self.adsb.local_url = await asyncio.to_thread(
                        adsb.fetch_local, conf.adsb_receiver, agent, self.adsb.local_url)
                elif source == "adsb_fi":
                    payload = await asyncio.to_thread(adsb.fetch_adsbfi, lat, lon, conf.adsb_radius_km, agent)
                elif source == "adsbexchange":
                    payload = await asyncio.to_thread(adsb.fetch_adsbx, lat, lon, conf.adsb_radius_km, agent,
                                                      conf.adsb_adsbx_key)
                else:
                    payload = await asyncio.to_thread(adsb.fetch_online, lat, lon, conf.adsb_radius_km, agent,
                                                      conf.adsb_key)
                now = time.time()
                found = adsb.parse(payload, now)
                if conf.adsb_source == source:  # not changed while asking
                    self.adsb.update(found, now)
                    if source in adsb.ONLINE:
                        self.adsb.keep_within(lat, lon, conf.adsb_radius_km)
                        found = [ac for ac in found if ac["hex"] in self.adsb.aircraft]
                    self._adsb_monitor(found)
                failures = 0
            except adsb.AdsbError as err:
                failures = min(failures + 1, 6)
                if self.adsb.error != str(err):
                    _LOGGER.info("ADS-B (%s): %s", source, err)
                self.adsb.error = str(err)
                self.adsb.expire(time.time())
                if err.retry_after:
                    hold_until = time.monotonic() + err.retry_after
            finally:
                self.adsb.trying = False
            pause = adsb.interval(source) * (2 ** max(0, failures - 1))  # failing: less and less often (at most 32×)
            if failures:
                self.adsb.next_try_at = time.time() + max(pause, hold_until - time.monotonic())
            self._emit("adsb")
            await asyncio.sleep(pause)

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _next_msg_number(self) -> int:
        self._msg_counter += 1
        self._schedule_save()
        return self._msg_counter

    # ─── status ───────────────────────────────────────────────────────────

    @property
    def tx_enabled(self) -> bool:
        return self.station.tx_enabled

    def set_tx(self, enabled: bool) -> None:
        self.station.tx_enabled = bool(enabled) and self.config.configured
        self._on_update()

    def my_way(self, seconds: float = 24 * 3600) -> list:
        """Where we went in the last `seconds`, for a GPX file: every point recorded in my_way.csv (one per
        15 m), not the map's trail, which is thinned to its shape; that only when nothing was recorded."""
        way = self.way_recorder.read(time.time() - seconds)
        if len(way) >= 2:
            return [list(p) for p in way]
        return [list(p) for p in self.my_track.get("track") or ()]

    def status(self) -> dict[str, Any]:
        return {
            "callsign": str(self.me) if self.config.configured else "",
            "tnc_connected": self.connection.connected,
            "tnc_off": not self.config.tnc_enabled,
            "tnc_unsure": bool(getattr(self.connection, "unsure", False)),  # connected, but perhaps to no TNC
            "tnc_error": self.connection.last_error,
            "tnc_retry_in": getattr(self.connection, "retry_in", lambda: None)(),  # seconds to the next attempt, None while trying or up
            "tx_enabled": self.station.tx_enabled,
            "aprsis": {
                "connected": self.aprsis.connected,
                "verified": self.aprsis.verified,
                "server": self.aprsis.server_name,
                "error": self.aprsis.last_error,
            } if self.aprsis else None,
            "igate_stats": dict(self.igate_stats),
            "digipeated": self.digipeated,
            "stats": dict(self.station.stats),
            "sessions": self.session_states(),
            "gps": {
                "connected": self.gps.connected,
                "fix": self.gps.fix.usable(),
                "satellites": self.gps.fix.satellites,
                "speed": self.gps.speed,
                "accuracy": self.gps.fix.accuracy_m,
                "phone": isinstance(self.gps, PushedGps),
                "gpsd": self.gps.where if isinstance(self.gps, GpsdReader) else None,
                "connecting": getattr(self.gps, "connecting", False),
                "error": self.gps.last_error,
            } if self.gps else ({"error": self.gps_error} if self.gps_error else None),
            "takgate": {"sent": self.takgate.sent_count, "heard": self.takgate.heard_count,
                        "error": self.takgate.last_error} if self.takgate else None,
            "kiss_server": self.kiss_server.status() if self.kiss_server else None,
            "adsb": self.adsb_status(),
            "vara": {"link": self.vara.link_up, "error": self.vara.last_error, "state": self.vara.state,
                     "ptt": self.vara.ptt, "busy": self.vara.busy} if self.vara else None,
        }

    # ─── sending ──────────────────────────────────────────────────────────

    async def send_frame(self, raw: bytes) -> None:
        """Every transmission goes through here: refused while transmitting is off."""
        if not self.station.tx_enabled:
            raise TransmitRefused("Transmitting is switched off")
        await self.connection.send(raw)
        self.packet_log.add(raw, out=True)
        self._monitor(self._monitor_line(Frame.decode(raw)), outgoing=True)

    async def _kiss_transmit(self, raw: bytes) -> None:
        """A frame from a program on the network (KISS server "full"): sent as it came, TX switch obeyed."""
        await self.send_frame(raw)
        self.station.stats["sent"] = self.station.stats.get("sent", 0) + 1

    async def _send_quietly(self, raw: bytes) -> None:
        try:
            await self.send_frame(raw)
        except (TransmitRefused, ConnectionError) as err:
            _LOGGER.debug("Frame not sent: %s", err)

    async def _send_digipeated(self, raw: bytes) -> None:
        """A repeated frame: sent like ours, so it counts among the frames transmitted."""
        try:
            await self.send_frame(raw)
        except (TransmitRefused, ConnectionError) as err:
            _LOGGER.debug("Frame not digipeated: %s", err)
            return
        self.station.stats["sent"] = self.station.stats.get("sent", 0) + 1
        self._on_update()

    # ─── receiving ────────────────────────────────────────────────────────

    def _on_frame(self, raw: bytes) -> None:
        self.packet_log.add(raw)
        try:
            frame = Frame.decode(raw)
        except ValueError as err:
            self._monitor(f"? undecodable frame ({err}): {raw.hex()}")
            return
        self._monitor(self._monitor_line(frame))
        if self.kiss_server:
            self.kiss_server.heard(raw)
        if self.kiss_mode:
            self.station.stats["received"] = self.station.stats.get("received", 0) + 1
            self._on_update()
            return  # only the programs on the network get it
        self._packet_heard(frame)
        if self.bbs_mode:
            if self.bbs_call and frame.destination == self.bbs_call and not frame.is_ui:
                self._bbs_frame(frame, [Address(d.call, d.ssid) for d in reversed(frame.path)])
            return  # only the BBS listens; APRS, chat and the terminal are off
        if self.tak_mode:
            if frame.is_ui and frame.destination.call == tak.DESTINATION:
                self._tak_frame(frame)
            elif frame.is_ui and frame.destination.call == uvcore.DESTINATION and self.config.tak_uvcore:
                self._uvcore_frame(frame)
            return  # only TAK listens
        self._digipeat(frame)
        if frame.is_ui and self.mesnet.handle(frame):
            return  # MesNet: its own chat, never an APRS station or the packet chat
        if frame.is_ui:
            if frame.destination.call in (tak.DESTINATION, uvcore.DESTINATION):
                return  # TAK (binary: protobuf, UV-CORE), only in TAK mode; never an APRS station or chat
            self._chat_frame(frame)
            self.station.handle_frame(raw)
            return
        if frame.destination != self.me:
            return
        key = str(frame.source)
        sess = self.sessions.get(key)
        back = [Address(d.call, d.ssid) for d in reversed(frame.path)]
        if sess is None or sess.state == DISCONNECTED:
            if frame.kind == "SABM" and self.accept_incoming and self.station.tx_enabled:
                sess = self._new_session(frame.source, back)
            elif frame.kind == "SABM" or (frame.command and frame.poll_final):
                if self.station.tx_enabled:
                    reply = Frame(frame.source, self.me, back, b"", U_DM | (PF if frame.poll_final else 0), None, False)
                    self._spawn(self._send_quietly(reply.encode()))
                return
            elif sess is None:
                return
        sess.handle(frame)

    def _packet_heard(self, frame: Frame) -> None:
        """Stations heard on packet, apart from APRS (MHEARD): links, nodes, BBSes; for the terminal's list."""
        dest = frame.destination.call
        netrom_frame = frame.pid == netrom.PID_NETROM
        if frame.is_ui and not netrom_frame and dest not in PACKET_DESTINATIONS:
            return  # APRS (and chat, TAK): the map and the station list have those
        kind = ("node" if netrom_frame or dest in ("NODES", "ID") else "bbs" if dest in ("MAIL", "FBB", "BBS")
                else "link" if not frame.is_ui else "beacon")
        key = str(frame.source)
        now = time.time()
        e = self.packet_heard.get(key)
        if e is None:
            e = self.packet_heard[key] = {"call": key, "first": now, "count": 0, "kinds": []}
        e["last"], e["count"] = now, e["count"] + 1
        if kind not in e["kinds"]:
            e["kinds"].append(kind)
        # the digipeaters that repeated it: the way back to it (none: heard directly)
        e["path"] = ",".join(str(Address(d.call, d.ssid)) for d in frame.path if d.repeated)
        if len(self.packet_heard) > PACKET_HEARD_MAX:
            oldest = min(self.packet_heard.values(), key=lambda x: x["last"])
            self.packet_heard.pop(oldest["call"], None)

    def _digipeat(self, frame: Frame) -> None:
        """Settings › Digipeater: repeat what the path asks of us (only with transmitting on)."""
        conf = self.config
        aliases = digipeater.parse_aliases(conf.digi_aliases)
        if not self.station.tx_enabled or (conf.digi_mode == "off" and not aliases):
            return
        self.digi_dedupe.note(frame)
        out = digipeater.repeat(frame, self.me, conf.digi_mode, aliases, int(conf.digi_max_hops or 2))
        if out is not None and self.digi_dedupe.fresh(frame):
            direct = not any(d.repeated for d in frame.path)
            if conf.digi_mode == "fillin" and conf.digi_viscous and direct:
                self._spawn(self._viscous(frame, out))  # waits: a wide digipeater may repeat it first
                return
            self.digipeated += 1
            self._spawn(self._send_digipeated(out.encode()))

    async def _viscous(self, frame: Frame, out: Frame) -> None:
        """A fill-in digipeater's viscous delay: repeated only when no other digipeater did within a few seconds."""
        since = time.monotonic()
        await asyncio.sleep(digipeater.VISCOUS_SECONDS)
        if self.digi_dedupe.repeated_since(frame, since):
            self.digi_quiet += 1
            _LOGGER.debug("Fill-in: %s already repeated by another digipeater, not again", frame.source)
            return
        self.digipeated += 1
        await self._send_digipeated(out.encode())

    def _monitor(self, line: str, outgoing: bool = False) -> None:
        entry = f"{time.strftime('%H:%M:%S')} {'>>' if outgoing else '<<'} {line}"
        self.monitor.append(entry)
        if not line.startswith("[IS] "):
            self.monitor_rf.append(entry)
        self._emit("monitor", {"line": entry})

    def _on_packet(self, packet: dict[str, Any]) -> None:
        self.recent_rf.append(packet)
        self._telemetry_heard(packet)
        self._emit("packet", packet)
        self._bulletin_in(packet, "radio")
        self._tactical_in(packet)
        if isinstance(packet.get("thirdparty"), dict):
            self._tactical_in(packet["thirdparty"])  # relayed to our radio by an iGate
        if packet.get("format") == "unknown" and self.config.answer_queries:
            asked = queries.general(packet.get("text") or "")
            if asked:
                self._spawn(self._answer_general(packet.get("from", ""), *asked))
        if self.igate_rx and self.aprsis and self.aprsis.verified:
            src, _, rest = packet["raw"].partition(">")
            dst = rest.split(",", 1)[0].split(":", 1)[0]
            info = rest.split(":", 1)[1].encode("utf-8", "replace") if ":" in rest else b""
            line = gate_to_is(src, dst, list(packet.get("path", [])), info, str(self.me))
            if line:
                self._spawn(self._gate_up(line))

    async def _gate_up(self, line: str) -> None:
        if self.aprsis and await self.aprsis.send(line):
            self._monitor(f"[IS] {line}", outgoing=True)
            self.igate_stats["rf_to_is"] += 1
            self._on_update()

    # ─── APRS-IS ──────────────────────────────────────────────────────────

    _refused_logged: tuple[str, float] | None = None  # the last refusal logged, and when
    _is_sent = 0  # our own lines handed to APRS-IS: the log says where a beacon went

    async def _send_own_to_is(self, info: str, dest: str | None = None) -> bool:
        if not self.aprsis:
            return False
        line = f"{self.me}>{dest or aprs_build.TOCALL},TCPIP*:{info}"
        position = info.startswith(("!", "=", "/", "@", "`", "'"))  # plain, compressed or Mic-E
        if not self.aprsis.verified:
            if position:
                self.aprsis.newer(line)
            return False
        # a position: once more if the connection turns out to be dead
        sent = await self.aprsis.send(line, again=position)
        if sent:
            self._is_sent += 1
            self._monitor(f"[IS] {line}", outgoing=True)
        return sent

    def is_state(self) -> str:
        """APRS-IS for our position, in words for the log: why a beacon could (not) go out there."""
        if not self.config.beacon_is:
            return "APRS-IS beaconing off"
        a = self.aprsis
        if not a:
            return "APRS-IS off"
        if not a.connected:
            return f"APRS-IS not connected (last error: {a.last_error or 'none'})"
        quiet = time.monotonic() - a.last_heard if getattr(a, "last_heard", None) else None
        heard = f", server last heard {quiet:.0f} s ago" if quiet is not None else ""
        return f"APRS-IS connected{', login verified' if a.verified else ', login NOT verified'}{heard}"

    def _on_is_state(self, connected: bool) -> None:
        self._on_update()

    def _own_heard(self, info: str, path: list[str]) -> None:
        if self.hearing.heard_by_radio(info, path):
            self._emit("hearing", {})

    def _on_is_line(self, line: str, garbled: bool = False) -> None:
        self._monitor(f"[IS] {line}")
        head, _, info = line.partition(":")
        if head.split(">", 1)[0].upper() == str(self.me) and self.hearing.heard_on_internet(info, head.split(",")[1:]):
            self._emit("hearing", {})  # ours, taken to the internet by an iGate
        packet = parse(line)
        packet["raw"] = line
        if garbled:
            packet["garbled"] = True
        head = line.partition(":")[0]
        packet["path"] = head.split(",")[1:] or ["TCPIP"]
        src = packet.get("from", "")
        if packet.get("format") != "message" or (packet.get("addresse") or "").upper().startswith("NWS"):
            self._bulletin_in(packet, "internet")
        self._tactical_in(packet)
        if self.station.handle_is_packet(packet):
            self.igate_stats["is_messages"] += 1
            return
        if not self.igate_tx or packet.get("format") != "message":
            return
        to = (packet.get("addresse") or "").strip().upper()
        if not self._is_local(to):
            return
        if self._is_local(src.upper()):
            return  # the sender is on RF itself
        head, _, info = line.partition(":")
        dst = head.split(">", 1)[1].split(",", 1)[0] if ">" in head else "APRS"
        self._spawn(self._gate_down(third_party(src, dst, info, str(self.me))))

    def _is_local(self, call: str) -> bool:
        """The station itself was heard by the radio lately, not only relayed by another iGate."""
        entry = self.station.heard.get(call)
        return bool(entry) and time.time() - (entry.get("last_own_rf") or 0) <= LOCAL_SECONDS

    async def _gate_down(self, info: str) -> None:
        try:
            await self.station.send_info(info, rf=True, to_is=False)
            self.igate_stats["is_to_rf"] += 1
        except (TransmitRefused, ConnectionError) as err:
            _LOGGER.debug("Internet message not sent on RF: %s", err)
        self._on_update()

    # ─── beacon ───────────────────────────────────────────────────────────

    async def _beacon_loop(self) -> None:
        interval = max(MIN_BEACON_MINUTES, int(self.config.beacon_minutes)) * 60
        while True:
            await asyncio.sleep(interval)
            if not self.config.tracker_on:  # the tracker sends on its own while it runs
                await self.beacon()

    async def beacon(self, why: str = "fixed beacon") -> bool:
        """Our position: by radio while transmitting is on; over the internet only when chosen.
        Each one, sent or not, is in the log (INFO): where it went, or why it could not."""
        if self.exclusive_mode:
            _LOGGER.info("Position not sent (%s): %s mode", why, self.exclusive_mode)
            return False
        position = self.my_position()
        if not position:
            _LOGGER.info("Position not sent (%s): no GPS fix and no position typed in Settings", why)
            return False
        fix = self.gps_fix()
        source = (f"GPS fix ±{fix.accuracy_m:.0f} m, {time.time() - fix.time:.0f} s old" if fix and fix.accuracy_m
                  else f"GPS fix, {time.time() - fix.time:.0f} s old" if fix else "the position typed in Settings")
        is_before, radio = self._is_sent, self.station.tx_enabled
        self.station.rf_missed = ""
        try:
            await self._send_own_position(*position)
        except (TransmitRefused, ConnectionError) as err:
            # the tracker tries again every few seconds: the same refusal once a minute in the log
            text = f"{err}; transmitting {'on' if radio else 'off'}; {self.is_state()}"
            last = self._refused_logged
            if not last or last[0] != str(err) or time.monotonic() - last[1] >= 60:
                _LOGGER.info("Position not sent (%s): %s", why, text)
                self._refused_logged = (str(err), time.monotonic())
            return False
        self._refused_logged = None
        missed = self.station.rf_missed  # transmitting on, but the radio not there: APRS-IS only
        ways = [w for w, done in (("by radio", radio and not missed), ("over APRS-IS", self._is_sent > is_before))
                if done]
        _LOGGER.info("Position sent (%s) %s%s: %s; %s", why, " and ".join(ways) or "nowhere",
                     f", not by radio ({missed})" if radio and missed else "", source, self.is_state())
        return True

    # ─── tracker: the GPS position sent by itself, at a fixed rate or "smart" ─────

    TRACKER_TICK = 2.0
    GOOD_FIX_METERS = 50.0  # the first beacon after the start waits for a fix this exact (a phone's estimate)…
    GOOD_FIX_WAIT = 30.0  # …but no longer than this, then the best there is goes out
    _tracker_wait_since: float | None = None  # since when the first beacon waits for a good fix

    def _tracker_settings(self) -> None:
        c, t = self.config, self.tracker
        t.mode, t.fixed_minutes, t.profile, t.still_minutes = (c.tracker_mode, c.tracker_minutes,
                                                               c.tracker_profile, c.tracker_still_minutes)
        t.types = load_types(c.tracker_types)

    def set_tracking(self, on: bool) -> None:
        """Start (the first position goes out at once) or stop the tracker."""
        self.config.tracker_on = bool(on)
        self.tracker.last_time = None
        self._tracker_wait_since = None
        wake = getattr(self, "_tracker_wake", None)
        if wake is not None:
            wake.set()
        self._emit("tracker")
        self._on_update()

    def can_send_position(self) -> bool:
        """Our position can go out: by radio, or over APRS-IS when beaconing there is chosen."""
        return not self.exclusive_mode and self._can_send_position()

    def _can_send_position(self) -> bool:
        return self.station.tx_enabled or bool(self.config.beacon_is and self.aprsis and self.aprsis.connected)

    _tracker_waiting: str | None = None  # what the tracker waits for, as last logged

    def _tracker_wait(self, reason: str | None, detail: str = "") -> None:
        """The log (INFO) says when the tracker starts waiting for something, and when it stops: once per change,
        not every tick (detail: only logged, it may differ each time)."""
        if reason != self._tracker_waiting:
            if reason:
                _LOGGER.info("Tracker waiting: %s%s", reason, detail)
            elif self._tracker_waiting:
                _LOGGER.info("Tracker ready (no longer waiting: %s)", self._tracker_waiting)
            self._tracker_waiting = reason

    async def tracker_tick(self, now: float | None = None) -> str | None:
        """One look: send our position when it is time; why it was sent, or None."""
        if not self.config.tracker_on or self.exclusive_mode:
            self._tracker_wait(None if not self.config.tracker_on else f"{self.exclusive_mode} mode")
            return None
        fix = self.gps_fix()
        if not fix or not self._can_send_position():
            self._tracker_wait_since = None  # the wait for a good fix starts once it could go out
            if not fix:
                last = self.gps.fix if self.gps else None
                age = f" (last fix {time.time() - last.time:.0f} s old)" if last and last.time else " (none yet)"
                self._tracker_wait("a GPS fix", age)
            else:
                self._tracker_wait("a way to send: transmitting off", f"; {self.is_state()}")
            return None  # waits for the GPS, or for transmitting to be switched on
        self._tracker_wait(None)
        self._tracker_settings()
        now = time.time() if now is None else now
        if self.tracker.last_time is None and fix.accuracy_m and fix.accuracy_m > self.GOOD_FIX_METERS:
            # the first beacon: a phone may still have a rough (Wi-Fi) fix while its GPS starts – iOS saving,
            # or transmitting just switched on. A moment's wait for a better one, but not for ever.
            if self._tracker_wait_since is None:
                self._tracker_wait_since = now
            if now - self._tracker_wait_since < self.GOOD_FIX_WAIT:
                return None
        position = (fix.latitude, fix.longitude)
        why = self.tracker.why(now, fix.speed_kmh, fix.course, position)
        if why and await self.beacon(f"tracker: {why}"):
            self.tracker.sent(now, fix.course, position)
            self._tracker_wait_since = None
            self._emit("tracker")
            return why
        return None

    async def _tracker_loop(self) -> None:
        while True:
            if not self.config.tracker_on:
                wake = getattr(self, "_tracker_wake", None)
                if wake is None:
                    wake = self._tracker_wake = asyncio.Event()
                wake.clear()
                if not self.config.tracker_on:
                    await wake.wait()
                continue
            await asyncio.sleep(self.TRACKER_TICK)
            try:
                await self.tracker_tick()
            except Exception:  # noqa: BLE001 - the tracker keeps going
                _LOGGER.exception("Tracker")

    def tracker_status(self) -> dict[str, Any]:
        fix = self.gps_fix()
        now = time.time()
        return {"on": self.config.tracker_on, "gps": bool(fix), "can_send": self._can_send_position(),
                "last": self.tracker.last_time,
                "next_in": self.tracker.next_in(now, fix.speed_kmh if fix else None) if fix else None}

    async def send_position(self, lat: float | None = None, lon: float | None = None,
                            comment: str | None = None) -> None:
        self._not_in_bbs_mode()
        position = self.my_position()
        if lat is None or lon is None:
            if not position:
                raise ValueError("No position set")
            await self._send_own_position(*position, comment)
            return
        # over the internet too only when chosen (Settings › APRS-IS), like the beacon and the tracker
        await self.station.send_position(lat, lon, comment, to_is=self.config.beacon_is)

    async def _send_own_position(self, lat: float, lon: float, comment: str | None = None,
                                 to_is: bool | None = None, rf: bool = True) -> None:
        """Our position, as the settings say: plain, compressed (shorter and more exact), or Mic-E (shortest; with
        a status – EMERGENCY among them – speed, course and altitude packed in). EMERGENCY always goes as Mic-E: that is where it lives.
        `to_is` False: by radio only, whatever the settings say."""
        conf = self.config
        to_is = conf.beacon_is if to_is is None else to_is
        text = conf.comment if comment is None else comment
        # privacy: in an emergency the exact position, whatever the settings say – help has to find us
        sos = conf.mic_e_status == "emergency"
        ambiguity = 0 if sos else conf.position_ambiguity
        if conf.mic_e or sos:
            fix = self.gps_fix()
            motion = fix is not None and (conf.send_motion or sos)
            dest, info = aprs_build.mic_e(
                lat, lon, conf.symbol, conf.mic_e_status,
                course=fix.course if motion else None, speed_kmh=fix.speed_kmh if motion else None,
                altitude_m=fix.altitude_m if fix and (conf.send_altitude or sos) else None, comment=text,
                ambiguity=ambiguity)
            await self.station.send_info(info, dest=dest, rf=rf, to_is=to_is)
            return
        if conf.compressed and not ambiguity:  # compressed: no ambiguity of its own, so a less exact one goes plain
            fix = self.gps_fix()
            motion = fix is not None and conf.send_motion and fix.course is not None and fix.speed_kmh is not None
            info = aprs_build.compressed(lat, lon, conf.symbol, self._position_comment(text, motion=False),
                                         course=fix.course if motion else None,
                                         speed_kmh=fix.speed_kmh if motion else None)
            await self.station.send_info(info, rf=rf, to_is=to_is)
            return
        kwargs = {"ambiguity": ambiguity} if ambiguity else {}
        await self.station.send_position(lat, lon, self._position_comment(text), rf=rf, to_is=to_is, **kwargs)

    async def send_via_iss(self, comment: str = "") -> None:
        """Our position once over the ISS's digipeater: by radio only, with the path ARISS (no APRS-IS copy)."""
        from . import iss  # noqa: PLC0415

        self._not_in_bbs_mode()
        here = self.my_position()
        if here is None:
            raise ValueError("No position: type it in Settings › Station, or switch the GPS on")
        conf = self.config
        info = aprs_build.position(here[0], here[1], conf.symbol, comment or conf.comment,
                                   ambiguity=int(conf.position_ambiguity or 0))
        await self.station.send_info(info, rf=True, to_is=False, path=[iss.PATH])

    async def set_radio_frequency(self, mhz: float | None) -> None:
        """Tune a radio with a built-in KISS TNC (VR-N76, UV-PRO, GA-5WB, firmware 0.7.11+) to `mhz`, or (None)
        back to its own frequency. Radios without the command ignore it."""
        self._not_in_bbs_mode()
        hz = None
        if mhz is not None:
            if not 30 <= mhz <= 1300:
                raise ValueError("frequency out of range")
            hz = round(mhz * 1_000_000)
        await self.connection.send_hardware(frequency_command(hz))

    async def send_status(self, text: str) -> None:
        self._not_in_bbs_mode()
        await self.station.send_status(text)

    # ─── queries (APRS 1.01 ch. 15) and alerts about chosen stations ─────────

    async def _answer_general(self, asker: str, query: str, footprint) -> None:
        """?APRS? (our position and status), ?IGATE? (when we are an iGate) or ?WX? (when one of our objects is a
        weather station, WXNOW.TXT), heard by radio: answered by radio only, after a random wait (all the stations
        around answer the same query), and not too often."""
        if not self.station.tx_enabled or self.exclusive_mode or not queries.inside(footprint, self.my_position()):
            return
        if query == "?IGATE?" and not (self.igate_rx and self.aprsis and self.aprsis.verified):
            return
        stations = [e for e in self.objects.on() if e.get("wx_file") and not self.objects.waiting(e)]
        if query == "?WX?" and not stations:
            return
        if not self.query_limiter.allow("*", query, time.time()):
            return
        await asyncio.sleep(random.uniform(5, 30))
        try:
            if query == "?WX?":  # our weather station: its weather read fresh, the object sent by radio now
                for entry in stations:
                    try:
                        wx = wxnow.read(entry["wx_file"])
                    except ValueError as err:  # the file not updated: nothing true to say
                        _LOGGER.debug("?WX? not answered for %s: %s", entry["name"], err)
                        continue
                    entry["wx_last"] = wx
                    await self.station.send_info(objects_mod.entry_info(entry, wx=wx), to_is=False)
            elif query == "?IGATE?":
                local = sum(1 for e in self.station.heard.values() if queries.heard_directly(e)
                            and time.time() - (e.get("last_rf") or 0) <= queries.DIRECT_SECONDS)
                await self.station.send_info(queries.igate(self.igate_stats["is_to_rf"], local), to_is=False)
            else:
                position = self.my_position()
                if not position:
                    return
                await self._send_own_position(*position, to_is=False)
                await self.station.send_info(aprs_build.status(self.config.comment or f"aprs-kiss {VERSION}"),
                                             to_is=False)  # "station's position and status" (APRS 1.2 ch. 15)
        except (TransmitRefused, ConnectionError) as err:
            _LOGGER.debug("Query %s not answered: %s", query, err)
            return
        self._emit("query", {"from": asker, "query": query})

    def _keep_query(self, item: dict[str, Any]) -> None:
        """A query we got ("query": its kind), or our automatic reply to one ("auto": the kind it answers), among the
        messages with that station. Nobody is told of it, and only the latest QUERY_HISTORY are kept."""
        self.messages.append(item)
        kept = [m for m in self.messages if m.get("query") or m.get("auto")]
        for old in kept[:-QUERY_HISTORY]:
            self.messages.remove(old)
        self._schedule_save()
        self._emit("aprs_message", {"message": item})

    async def _answer_directed(self, message: dict[str, Any], kind: str) -> None:
        """A query sent to us as a message: answered the way it came (radio or internet), not too often."""
        asker = message["from"]
        internet = message.get("via") == "internet"
        if self.exclusive_mode or (not internet and not self.station.tx_enabled):
            return
        via, now = "internet" if internet else "radio", time.time()
        ours: list[Any] = []  # what one packet each goes out for
        heard = None
        if kind == "objects":  # on the air now, and meant for the way the query came; the longest not sent first
            ours = sorted((e for e in self.objects.on() if e.get("on_air") and e.get("via", "both") in ("both", via)),
                          key=lambda e: e.get("last_sent") or 0)
        elif kind == "messages":
            ours = [m for m in self.station.undelivered(asker, now) if m.via in ("both", via)]
        elif kind == "heard":
            call = queries.asked_call(message.get("text", "")) or ""
            heard = queries.heard_answer(call, self.station.heard.get(call), now)
        if (kind in ("objects", "messages") and not ours) or (kind == "heard" and not heard):
            return  # nothing to say: no answer (APRS 1.2 ch. 15)
        if not self.query_limiter.allow(asker, kind, now):
            return
        text, sent = "", []  # what the reply said; the objects or messages that really went out
        try:
            if kind == "position":
                position = self.my_position()
                if not position:
                    return
                await self._send_own_position(*position, rf=not internet, to_is=internet)
            elif kind == "status":
                text = self.config.comment or f"aprs-kiss {VERSION}"
                await self.station.send_info(aprs_build.status(text), rf=not internet, to_is=internet)
            elif kind in ("objects", "messages"):
                await self._answer_each(kind, ours[:queries.MAX_PACKETS], via, sent)
            else:
                if kind == "direct":
                    text = queries.directs(self.station.heard, time.time())
                elif kind == "heard":
                    text = heard
                elif kind == "version":
                    text = queries.version(VERSION_LABEL)
                else:  # trace: the route the query came by, as its header says ("N0CALL>APRS,DIGI*,WIDE2*")
                    head = (message.get("raw") or "").partition(":")[0]
                    text = head if ">" in head else queries.trace(asker, "APRS", list(message.get("path") or []))
                text = text[:67]
                await self.station.send_message(asker, text, want_ack=False, via=via)
        except (TransmitRefused, ConnectionError) as err:
            _LOGGER.debug("Query from %s not answered: %s", asker, err)
            if not sent:  # of several packets the first ones may be out
                return
        reply: dict[str, Any] = {"direction": "out", "from": str(self.me), "to": asker, "text": text,
                                 "time": time.time(), "via": via, "auto": kind}
        if kind in ("objects", "messages"):
            if not sent:
                return
            reply["text"] = ", ".join(e["name"] for e in sent) if kind == "objects" else ""
            reply["count"] = len(sent)
        self._keep_query(reply)
        self._emit("query", {"from": asker, "query": kind})

    async def _answer_each(self, kind: str, ours: list[Any], via: str, sent: list[Any]) -> None:
        """Our objects, or our messages the asker has not got: a packet each, with a pause between them. One switched
        off, taken over or acknowledged meanwhile is left out; `sent` gets those that went out."""
        for i, one in enumerate(ours):
            if i:
                await asyncio.sleep(queries.PACKET_GAP_SECONDS)
                if not self.query_limiter.more(time.time()):
                    return
            if kind == "messages":
                if one.state in ("pending", "failed"):
                    await self.station.send_copy(one, via)
                    sent.append(one)
            elif any(e is one for e in self.objects.on()) and one.get("on_air"):
                wx = None
                if one.get("wx_file"):
                    try:
                        wx = one["wx_last"] = wxnow.read(one["wx_file"])
                    except ValueError as err:  # the file not updated: nothing true to say
                        _LOGGER.debug("?APRSO without %s: %s", one["name"], err)
                        continue
                await self.station.send_info(objects_mod.entry_info(one, wx=wx), rf=via == "radio",
                                             to_is=via == "internet")
                sent.append(one)

    async def send_query(self, query: str) -> None:
        """A general query of ours (?APRS?, ?IGATE?) by radio: every station around that knows it answers."""
        self._not_in_bbs_mode()
        if query not in queries.GENERAL:
            raise ValueError("Unknown query")
        now = time.time()
        wait = queries.GENERAL_SECONDS - (now - self.queried.get(query, 0))
        if wait > 0:
            raise ValueError(f"Asked a moment ago; again in {int(wait // 60) + 1} min")
        await self.station.send_info(query, to_is=False)
        self.queried[query] = now

    def _station_heard(self, entry: dict[str, Any], via: str, previous: float | None) -> None:
        """A packet of a tracked callsign: an alert when it came on the air, came near or is heard directly.
        Any station: a Mic-E EMERGENCY begun or ended."""
        self._heard_dirty = True
        mine = str(self.me)
        if (lastheard.counts(self.config.last_heard_box, via) and entry["call"].upper() != mine
                and (entry.get("object_of") or "").upper() != mine  # not ours, heard back
                and entry.get("latitude") is not None and entry.get("longitude") is not None):
            # only a station or object with a position: a service (ANSRVR, …) heard only by its messages
            # would be an empty box
            self._emit("heard", dict(self.station.heard_now))
        if self.takgate:
            self.takgate.notify()
        conf = self.config
        if conf.sos_alerts and entry["call"].upper() != str(self.me):
            change = self.emergencies.heard(entry, time.time())
            if change == "new":
                _LOGGER.warning("EMERGENCY from %s", entry["call"])
                self._emit("emergency", self.emergencies.active[entry["call"].upper()])
            elif change == "ended":
                self._emit("emergency_end", {"call": entry["call"]})
        if entry.get("object_of") or not watch.watched(entry["call"], watch.calls(conf.tracked_callsigns)):
            return
        back = self.watch.heard_again(entry["call"], time.time())
        if back and conf.watch_silent_min:
            self._emit("station_alert", {"call": entry["call"], **back})
        if not (conf.watch_on_air or conf.watch_near_km or conf.watch_direct):
            return
        for alert in self.watch.check(entry, via, previous, time.time(), self.my_position(),
                                      on_air=conf.watch_on_air, near_km=conf.watch_near_km, direct=conf.watch_direct):
            self._emit("station_alert", {"call": entry["call"], **alert})

    # ─── APRS messages ────────────────────────────────────────────────────

    def _on_message(self, message: dict[str, Any]) -> None:
        if self.config.is_blocked(message["from"]):  # also through a relay (ANSRVR) and in a group
            return
        if message.get("group"):  # to a message group (CQ, QST…): read in the group's conversation, nothing more
            item = {"direction": "in", "from": message["from"], "to": message["group"], "group": message["group"],
                    "text": message["text"], "time": message["received_at"], "msg_no": message.get("msg_no"),
                    "via": message.get("via")}
            item.update(self._distance_to(message["from"]))
            self.messages.append(item)
            self._schedule_save()
            self._emit("message", message)
            self._emit("aprs_message", {"message": item})
            return
        kind = queries.directed(message.get("text", ""))
        if kind and self.config.answer_queries:  # a question for the station: in Messages to see, not to be told of
            self._keep_query({"direction": "in", "from": message["from"], "to": str(self.me),
                              "text": message["text"].strip(), "time": message["received_at"],
                              "via": message.get("via"), "query": kind, **self._distance_to(message["from"])})
            self._spawn(self._answer_directed(message, kind))
            return
        if ota.is_bot(message["from"]):
            self._ota_in(message)
            return
        if thursday.is_server(message["from"]) or thursday.is_group_text(message.get("text", "")):
            self._thursday_in(message)
            return
        item = {"direction": "in", "from": message["from"], "to": str(self.me), "text": message["text"],
                "time": message["received_at"], "msg_no": message.get("msg_no"), "via": message.get("via")}
        item.update(self._distance_to(message["from"]))  # how far the sender was when the message came
        for old in [m for m in self.messages if m.get("via") == aprsfi.VIA and aprsfi.same(m, item, self._same_window())]:
            self.messages.remove(old)  # fetched from aprs.fi, now heard here too: the live copy says more
        self.messages.append(item)
        self._schedule_save()
        self._emit("message", message)
        self._emit("aprs_message", {"message": item})

    def _distance_to(self, call: str) -> dict[str, float]:
        """{"km": …, "bearing": …} from where we are to the station's last known position, or {}."""
        here = self.my_position()
        there = self.station.heard.get(call) or self.station.heard.get(call.upper()) or {}
        if not here or there.get("latitude") is None or there.get("longitude") is None:
            return {}
        lat1, lon1, lat2, lon2 = map(math.radians, (*here, there["latitude"], there["longitude"]))
        y = math.sin(lon2 - lon1) * math.cos(lat2)
        x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
        return {"km": round(distance_m(*here, there["latitude"], there["longitude"]) / 1000, 2),
                "bearing": round(math.degrees(math.atan2(y, x)) % 360)}

    # ─── tactical callsigns ──────────────────────────────────────────────

    def _tactical_in(self, packet: dict[str, Any]) -> None:
        """A message to TACTICAL (as Xastir sends them): applied when the user lets others' assignments in,
        never over one set here. Our own coming back changes nothing."""
        if (packet.get("format") != "message" or not self.config.tactical_receive
                or (packet.get("addresse") or "").strip().upper() != tactical.ADDRESSEE
                or packet.get("response") in ("ack", "rej")):
            return
        sender = str(packet.get("from") or "").strip().upper()
        if not sender or sender == str(self.me).upper():
            return
        pairs = tactical.parse_message(sender, aprs_build.fix_mojibake(packet.get("message_text") or ""))
        changed = tactical.apply_received(self.tacticals, pairs, sender)
        if changed:
            _LOGGER.info("Tactical callsigns from %s: %s", sender, ", ".join(changed))
            self._tacticals_changed(changed, sender)

    def set_tactical(self, call: str, tac: str) -> bool:
        """The user sets ("" clears) a station's tactical callsign: a local one, which others cannot change.
        False when it cannot be a tactical (tactical.clean)."""
        key, tac_ok = tactical.valid_call(call), tactical.clean(tac)
        if not key or tac_ok is None:
            return False
        old = self.tacticals.get(key)
        if tac_ok:
            if old and old["tac"] == tac_ok and not old.get("from"):
                return True
            self.tacticals[key] = {"tac": tac_ok, "from": ""}
            if old and not old.get("from") and old.get("sent"):  # others still know the old name: a clear must go
                self.tacticals[key]["sent"] = old["sent"]
        elif old:
            del self.tacticals[key]
        else:
            return True
        self._tacticals_changed([key], "")
        return True

    def _tacticals_changed(self, calls: list[str], sender: str) -> None:
        self.tactical_names = tactical.names(self.tacticals)
        self._schedule_save()
        self._emit("tactical", {"calls": calls, "from": sender})
        if self.takgate:
            self.takgate.renamed(calls)  # TAK shows the new name now, not at the next resend
        self._on_update()

    async def send_tacticals(self, pairs: list[tuple[str, str]], via: str = "both") -> int:
        """Send tactical assignments ("CALL=TAC", "CALL=" to clear) to TACTICAL: only ever on the user's own
        tap. Each message at most 67 characters, unnumbered (nobody acknowledges TACTICAL, so it goes once).
        The way is remembered with each one of ours, for its clearing later. How many messages went."""
        texts = tactical.message_texts(pairs)
        for text in texts:
            await self.send_aprs_message(tactical.ADDRESSEE, text, via=via, want_ack=False)
        marked = False
        for call, tac in pairs:
            item = self.tacticals.get(call.upper())
            if tac and item and item["tac"] == tac and not item.get("from") and via in tactical.WAYS:
                item["sent"], marked = via, True
        if marked:
            self._schedule_save()
        return len(texts)

    def clear_sends(self, call: str) -> str:
        """The way clearing this station's tactical goes to TACTICAL: how ours was last sent; "" when it never
        went (or is someone else's)."""
        item = self.tacticals.get(str(call).upper())
        return item.get("sent", "") if item and not item.get("from") else ""

    async def clear_tactical(self, call: str) -> str:
        """The user clears a station's tactical; when ours had been sent to TACTICAL, the clearing ("CALL=") goes
        the same way – the user's own tap on Clear. Cleared here even when the sending fails. The way, or ""."""
        key = tactical.valid_call(call)
        way = self.clear_sends(key) if key else ""
        if not key or key not in self.tacticals:
            return ""
        self.set_tactical(key, "")
        if way:
            await self.send_tacticals([(key, "")], via=way)
        return way

    # ─── bulletins ───────────────────────────────────────────────────────

    def _bulletin_in(self, packet: dict[str, Any], via: str) -> None:
        item = bln.from_packet(packet)
        if not item or item["from"] == str(self.me).upper() or self.config.is_blocked(item["from"]):
            return
        if not self.config.nws_alerts and item.get("alert"):  # alerts off: an ordinary bulletin
            item = {k: v for k, v in item.items() if k not in ("alert", "key")}
        entry = self.board.add(item, packet.get("received_at") or time.time(), via,
                               self._distance_to(item["from"]).get("km"))
        if (item.get("alert") or {}).get("areas"):
            self._want_nws_areas()
        if entry:
            self._wake_bulletin()
            self._schedule_save()
            self._emit("bulletin", {"entry": entry})

    def _want_nws_areas(self) -> None:
        """The alerts' areas: the copy there is read in the background (the downloaded one, else the app's
        own), and a fresh one downloaded when that copy is a month old."""
        folder = self._folder or data_dir()
        now = time.time()
        if not self._nws_read:  # the copy there is (downloaded, else the app's own): read now, not when drawn
            self._nws_read = True
            self._spawn(self._read_nws_areas())
        if nwsareas.due(folder, now, self.nws_areas.fallback) and now - self._nws_tried >= nwsareas.RETRY_AFTER:
            self._nws_tried = now
            self._spawn(self._fetch_nws_areas(folder))

    async def _fetch_nws_areas(self, folder: Path) -> None:
        try:
            await asyncio.to_thread(nwsareas.fetch, folder, f"aprs-kiss/{VERSION}")
        except (OSError, ValueError, EOFError) as err:
            _LOGGER.debug("Weather alert areas not downloaded: %s", err)
            return
        self.nws_areas.reload()
        await self._read_nws_areas()

    async def _read_nws_areas(self) -> None:
        await asyncio.to_thread(len, self.nws_areas)
        self._emit("bulletin", {})  # the board and the map judge and draw the alerts by their areas now

    def _alert_km(self, entry: dict[str, Any]) -> float | None:
        """How far a weather alert's nearest area is (0: we are in it); None: not known (no areas, no copy of
        them yet, no position of ours)."""
        areas = (entry.get("alert") or {}).get("areas")
        here = self.my_position()
        if not areas or not here or not self.config.nws_alerts or not self.nws_areas.loaded:
            return None
        return self.nws_areas.km_to(areas, *here)

    def _alert_nowhere(self, entry: dict[str, Any]) -> bool:
        """A weather alert with areas, none of them in the outlines read (marine and fire zones are not):
        not shown within a distance – from the internet it may be from anywhere in the US."""
        areas = (entry.get("alert") or {}).get("areas")
        return bool(areas and self.config.nws_alerts and self.nws_areas.loaded and len(self.nws_areas)
                    and not any(code in self.nws_areas for code in areas))

    def bulletins_shown(self, nws: bool | None = None) -> list[dict[str, Any]]:
        """The bulletins within the board's distance (Settings: bulletin_km), newest first; the distance
        looked up again (the sender's position may have come after its bulletin). A weather alert: how far
        its areas are, when they are known. nws True: only the weather service's alerts (their own screen),
        False: only the rest (the Bulletins screen), None: all."""
        limit = units.current.reach_nearest(self.config.bulletin_km)
        out = []
        for e in sorted(self.board.heard, key=lambda e: e.get("time", 0), reverse=True):
            if nws is not None and self.is_alert_entry(e) != nws:
                continue
            km = self._alert_km(e)
            if km is None:
                if limit and e.get("via") != "radio" and self._alert_nowhere(e):
                    continue  # its areas not in the outlines (marine zones): where it is is not known
                km = self._distance_to(e["from"]).get("km")
            if km is not None:
                e["km"] = km
            if self.board.shown(e, limit):
                out.append(e)
        return out

    def alerts_on_map(self, now: float | None = None) -> list[dict[str, Any]]:
        """The weather alerts to draw: those on the board (within its distance) that are warnings, watches or
        advisories (not a cancel, not a test), not ended, with areas we know the outline of. Each the board's
        entry; their areas' outlines are in nws_areas."""
        now = time.time() if now is None else now
        return [e for e in self.bulletins_shown(nws=True) if self.alert_drawable(e, now)]

    def alert_drawable(self, e: dict[str, Any], now: float) -> bool:
        """The map can draw this board entry: a weather alert in effect with areas we know the outline of."""
        alert = e.get("alert") or {}
        return bool(self.config.nws_alerts and self.nws_areas.loaded
                    and alert.get("level") in ("warn", "watch", "advisory") and not bln.ended(e, now)
                    and any(self.nws_areas.rings(code) for code in alert.get("areas", ())))

    def weather_alerts(self) -> int:
        """How many weather service alerts (NWS-…) are on the board."""
        return sum(1 for e in self.board.heard if e.get("kind") == "nws")

    def clear_alerts(self) -> int:
        """All weather service alerts off the board and the map (Settings › Weather alerts). Those still in
        effect come back when their sender repeats them; the cancels heard are kept, so a cancelled one does
        not. Returns how many."""
        n = self.weather_alerts()
        _LOGGER.info("Weather alerts cleared: %d", n)
        self.board.heard = [e for e in self.board.heard if e.get("kind") != "nws"]
        if n:
            self._schedule_save()
            self._emit("bulletin", {})
        return n

    def is_alert_entry(self, entry: dict[str, Any]) -> bool:
        """A weather service alert, for the Weather alerts screen: with the alerts off (Settings) it is an
        ordinary bulletin, on the Bulletins screen."""
        return entry.get("kind") == "nws" and bool(self.config.nws_alerts)

    def bulletins_unread(self, nws: bool | None = None) -> int:
        return sum(1 for e in self.bulletins_shown(nws) if not e.get("read"))

    def bulletins_read(self, nws: bool | None = None) -> None:
        if self.board.mark_read(None if nws is None else lambda e: self.is_alert_entry(e) == nws):
            self._schedule_save()

    async def send_bulletin(self, line: str, group: str, text: str, via: str = "both",
                            hours: float | None = None) -> dict[str, Any]:
        """Our bulletin (line 0–9) or announcement (A–Z): sent now, then repeated – often at first, then
        every 20 minutes (an announcement every hour) – for `hours`."""
        self._not_in_bbs_mode()
        if self.exclusive_mode:
            raise TransmitRefused("Not in this mode")
        addr = bln.addressee(line, group)
        kind = bln.kind_of(addr)
        hours = hours or bln.DEFAULT_HOURS["announcement" if kind == "announcement" else "bulletin"]
        now = time.time()
        old = [m for m in self.board.mine if m["addressee"] == addr]
        entry = self.board.start(addr, text, via, hours, now)
        try:
            await self.station.send_info(aprs_build.message(addr, entry["text"], None), **STATION_VIA[via])
        except Exception:
            self.board.stop(addr)
            self.board.mine.extend(old)
            raise
        self.board.sent(entry, now)
        self._wake_bulletin()
        self._schedule_save()
        self._emit("bulletin", {"mine": entry})
        self._on_update()
        return entry

    def stop_bulletin(self, addr: str) -> None:
        self.board.stop(addr)
        self._schedule_save()
        self._emit("bulletin", {})
        self._on_update()

    def delete_bulletin(self, sender: str, addr: str, key: str | None = None) -> None:
        self.board.remove(sender, addr, key)
        self._schedule_save()
        self._emit("bulletin", {})

    async def bulletin_tick(self, now: float | None = None) -> int:
        """Our bulletins that are due go out; old ones leave the board. Returns how many were sent."""
        now = time.time() if now is None else now
        sent = 0
        for entry in self.board.due(now):
            try:
                await self.station.send_info(aprs_build.message(entry["addressee"], entry["text"], None),
                                             **STATION_VIA.get(entry.get("via"), STATION_VIA["both"]))
            except (TransmitRefused, ConnectionError) as err:
                _LOGGER.debug("Bulletin %s not sent: %s", entry["addressee"], err)
                self.board.failed(entry, now)
                continue
            self.board.sent(entry, now)
            sent += 1
        if self.board.expire(now) or sent:
            self._schedule_save()
            self._emit("bulletin", {})
        return sent

    def _wake_bulletin(self) -> None:
        wake = getattr(self, "_bulletin_wake", None)
        if wake is not None:
            wake.set()

    BULLETIN_TICK = 15.0

    async def _bulletin_loop(self) -> None:
        while True:
            if not self.board.mine and not self.objects.items:
                wake = getattr(self, "_bulletin_wake", None)
                if wake is None:
                    wake = self._bulletin_wake = asyncio.Event()
                wake.clear()
                if not self.board.mine and not self.objects.items:
                    if self.board.heard:
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(wake.wait(), timeout=60.0)
                    else:
                        await wake.wait()
            await asyncio.sleep(self.BULLETIN_TICK)
            try:
                await self.bulletin_tick()
                await self.object_tick()
            except Exception:  # noqa: BLE001 - the loop keeps going
                _LOGGER.exception("Bulletins")

    # ─── our APRS objects ────────────────────────────────────────────────

    def _note_object(self, entry: dict[str, Any], via: str) -> None:
        """Ours on our own map and list too (as others see it: "object of OUR-CALL"); a killed one off them."""
        if not self.config.configured:
            return
        self._heard_dirty = True
        line = f"{self.me}>{aprs_build.TOCALL}:{objects_mod.entry_info(entry, wx=entry.get('wx_last'))}"
        packet = parse(line)
        packet.update(raw=line, path=[] if via == "rf" else ["TCPIP"])
        self.station.remember_own(packet, via)

    def _object_heard(self, name: str, by: str, killed: bool = False) -> None:
        """Another station's object: it takes over ours of the same name, or cancels it (APRS12c ch. 11)."""
        entry = self.objects.take_over(name, by, killed)
        if entry is None:
            if self.objects.holder(name, by, killed):  # ours stopped before: the list says who has it now
                self._schedule_save()
                self._emit("objects", {})
            return
        self._schedule_save()
        if entry.get("killed"):
            return  # being deleted anyway: only its last kills are left out
        _LOGGER.info("Object %s %s by %s: ours stops", name, "cancelled" if killed else "taken over", by)
        self._emit("objects", {"entry": entry, "taken_by": by})
        self._on_update()

    async def _send_object(self, entry: dict[str, Any]) -> None:
        via = entry.get("via") if entry.get("via") in STATION_VIA else "both"
        wx = None
        if entry.get("wx_file") and not (entry.get("killed") or entry.get("off") or entry.get("retract")):
            try:
                wx = wxnow.read(entry["wx_file"])
            except ValueError as err:  # nothing fresh to say: not sent, tried again in a minute
                entry["wx_error"] = str(err)
                raise ConnectionError(str(err)) from err
            entry.pop("wx_error", None)
            entry["wx_last"] = wx
        await self.station.send_info(objects_mod.entry_info(entry, wx=wx), **STATION_VIA[via])
        if entry.get("taken_by"):
            return  # taken over meanwhile: the map keeps the other station's
        self._note_object(entry, "rf" if via != "internet" and self.station.tx_enabled else "is")

    async def send_object(self, name: str, lat: float, lon: float, symbol: str = "/r", comment: str = "", *,
                          mhz: float | None = None, tone: float | None = None, offset_khz: float | None = None,
                          via: str = "both", minutes: int = objects_mod.DEFAULT_MINUTES,
                          replaces: str | None = None, start: float | None = None,
                          until: float | None = None, enabled: bool = True,
                          wx_file: str | None = None, area: dict[str, Any] | None = None) -> dict[str, Any]:
        """Our object (new, changed or moved): sent now – or from `start` – then repeated until it is deleted,
        switched off or `until` comes. Not sent (transmitting off and no internet): nothing changes and the error
        goes up."""
        self._not_in_bbs_mode()
        if self.exclusive_mode:
            raise TransmitRefused("Not in this mode")
        before = self.objects.state()
        now = time.time()
        entry = self.objects.put(name, lat, lon, symbol, comment, mhz=mhz, tone=tone, offset_khz=offset_khz,
                                 via=via, minutes=minutes, now=now, replaces=replaces, start=start, until=until,
                                 off=not enabled, wx_file=wx_file, area=area)
        if entry["next"] is None or entry["next"] > now:  # it starts later (or is kept off): nothing on the air now
            if replaces and replaces.strip() != entry["name"]:
                await self.object_tick(now)
            self._wake_bulletin()
            self._schedule_save()
            self._emit("objects", {"entry": entry})
            self._on_update()
            return entry
        try:
            await self._send_object(entry)
        except Exception:
            self.objects.load(before)
            raise
        self.objects.sent(entry, now)
        if replaces and replaces.strip() != entry["name"]:
            await self.object_tick(now)  # the old name's kill right away
        self._wake_bulletin()
        self._schedule_save()
        self._emit("objects", {"entry": entry})
        self._on_update()
        return entry

    async def switch_object(self, name: str, on: bool) -> None:
        """Ours switched on (out again at once) or off (out as killed, off the maps; kept in the list)."""
        if self.objects.switch(name, on) is None:
            return
        await self.object_tick()
        self._wake_bulletin()
        self._schedule_save()
        self._emit("objects", {})
        self._on_update()

    async def delete_object(self, name: str) -> None:
        """Ours off the maps: sent as killed (now and twice more), off our own map at once."""
        entry = self.objects.kill(name)
        if entry is None:
            return
        await self.object_tick()
        self._wake_bulletin()
        self._schedule_save()
        self._emit("objects", {})
        self._on_update()

    async def object_tick(self, now: float | None = None) -> int:
        """Our objects that are due go out. Returns how many were sent."""
        now = time.time() if now is None else now
        sent = 0
        for entry in self.objects.expire(now):
            if entry.get("next") is None:
                self._note_object(entry, "is")  # never went out: only off our own map
        for entry in self.objects.due(now):
            if entry.get("next") is None:
                continue  # taken over while the ones before it went out
            try:
                await self._send_object(entry)
            except (TransmitRefused, ConnectionError) as err:
                _LOGGER.debug("Object %s not sent: %s", entry["name"], err)
                self.objects.failed(entry, now)
                if entry.get("killed") or entry.get("off"):  # off our map anyway: deleting it must not wait for the radio
                    self._note_object(entry, "is")
                continue
            self.objects.sent(entry, now)
            sent += 1
        if sent:
            self._schedule_save()
            self._emit("objects", {})
        return sent

    # ─── station telemetry ───────────────────────────────────────────────

    def _telemetry_heard(self, packet: dict[str, Any]) -> None:
        """The farthest station heard directly: its own position (not an object's), no digipeater used."""
        if packet.get("object_name") or any(str(p).endswith("*") for p in packet.get("path", [])):
            return
        lat, lon, here = packet.get("latitude"), packet.get("longitude"), self.my_position()
        if lat is None or lon is None or not here:
            return
        km = distance_m(*here, lat, lon) / 1000
        if km < telemetry.MAX_KM:  # a position typed wrong is not a record
            self.telemetry.heard_direct(km)

    def _telemetry_totals(self) -> dict[str, int]:
        return {"received": self.station.stats.get("received", 0), "digipeated": self.digipeated,
                "rf_to_is": self.igate_stats["rf_to_is"], "is_to_rf": self.igate_stats["is_to_rf"]}

    async def telemetry_tick(self) -> str | None:
        """One report for the interval that just ended (with the definitions when they are due); the
        T# line sent, or None when it could not go out."""
        conf = self.config
        via = STATION_VIA.get(conf.telemetry_via)
        if not via or self.exclusive_mode:
            return None
        totals = self._telemetry_totals()
        values = self.telemetry.values(totals)
        bits = [conf.digi_mode != "off", bool(self.igate_rx or self.igate_tx),
                bool(self.aprsis and self.aprsis.verified), self.station.tx_enabled]
        line = telemetry.report(self.telemetry.seq, values, bits)
        try:
            if self.telemetry.due_definitions():
                for info in telemetry.definitions(str(self.me)):
                    await self.station.send_info(info, **via)
            await self.station.send_info(line, **via)
        except (TransmitRefused, ConnectionError) as err:
            _LOGGER.debug("Telemetry not sent: %s", err)
            return None
        finally:
            self.telemetry.start(totals)  # the next interval counts from now either way
        self.telemetry.seq = (self.telemetry.seq + 1) % 1000
        self.telemetry.sent += 1
        self.telemetry.last = {"time": time.time(), "line": line, "values": values}
        self._schedule_save()
        self._on_update()
        return line

    async def _telemetry_loop(self) -> None:
        self.telemetry.start(self._telemetry_totals())
        while True:
            await asyncio.sleep(int(self.config.telemetry_minutes or telemetry.DEFAULT_MINUTES) * 60)
            try:
                await self.telemetry_tick()
            except Exception:  # noqa: BLE001 - the loop keeps going
                _LOGGER.exception("Telemetry")

    # ─── #APRSThursday ────────────────────────────────────────────────────

    def _thursday_in(self, message: dict[str, Any]) -> None:
        """A HOTG message passed on by ANSRVR (from the original sender), or ANSRVR's own answer."""
        now = message.get("received_at") or time.time()
        text = message.get("text", "")
        key = f"{message['from'].upper()}|{text}"
        for k in [k for k, t in self._thursday_recent.items() if now - t > THURSDAY_DUPLICATE_SECONDS]:
            del self._thursday_recent[k]
        if key in self._thursday_recent:  # the same relay heard by radio and over the internet
            return
        self._thursday_recent[key] = now
        server = thursday.is_server(message["from"])
        if server and text.lower().startswith("removed from"):
            self.thursday_joined = 0.0
        entry = {"time": now, "from": message["from"], "text": text if server else thursday.strip_prefix(text),
                 "kind": "server" if server else "in", "via": message.get("via")}
        self._thursday_add(entry)

    def _thursday_add(self, entry: dict[str, Any]) -> None:
        self.thursday.append(entry)
        self._schedule_save()
        self._emit("thursday", {"entry": entry})

    def thursday_member_until(self, now: float | None = None) -> float:
        """Until when ANSRVR keeps us in HOTG (0 = not a member)."""
        until = self.thursday_joined + thursday.MEMBER_SECONDS if self.thursday_joined else 0.0
        return until if until > (now or time.time()) else 0.0

    def thursday_wait(self, now: float | None = None) -> float:
        """Seconds before the server takes another CQ from us."""
        return max(0.0, self.thursday_cq + thursday.CQ_INTERVAL - (now or time.time()))

    async def send_thursday(self, text: str, via: str = "both") -> dict[str, Any]:
        """Check in: "CQ HOTG <text>" to ANSRVR, which passes it on to the group and adds us to it."""
        self._not_in_bbs_mode()
        if not text.strip():
            raise ValueError("Empty message")
        wait = self.thursday_wait()
        if wait:
            raise ValueError(f"ANSRVR takes one message every 30 minutes; wait {int(wait // 60) + 1} min")
        msg = await self.station.send_message(thursday.SERVER, thursday.compose(text), via=via)
        now = time.time()
        self.thursday_cq = self.thursday_joined = now
        self._thursday_add({"time": now, "from": str(self.me), "text": thursday.strip_prefix(msg.text),
                            "kind": "out", "msg_no": msg.msg_id, "via": via})
        return msg.as_dict()

    async def leave_thursday(self, via: str = "both") -> None:
        """Leave HOTG ("U HOTG"), so the group's messages stop coming."""
        self._not_in_bbs_mode()
        msg = await self.station.send_message(thursday.SERVER, f"U {thursday.GROUP}", via=via)
        self.thursday_joined = 0.0
        self._thursday_add({"time": time.time(), "from": str(self.me), "text": msg.text, "kind": "leave",
                            "msg_no": msg.msg_id, "via": via})

    # ─── APRS On The Air (the OTA bot) ─────────────────────────────────────

    def _ota_in(self, message: dict[str, Any]) -> None:
        """An answer of the OTA bot: kept in its own feed; the ops and our own op follow it, and when it asks
        for our position report, the position goes out at once."""
        now = message.get("received_at") or time.time()
        text = message.get("text", "").strip()
        for k in [k for k, t in self._ota_recent.items() if now - t > OTA_DUPLICATE_SECONDS]:
            del self._ota_recent[k]
        if text in self._ota_recent:  # the same answer by radio and over the internet
            return
        self._ota_recent[text] = now
        self._ota_read(text, now)
        happened = ota.follow(self.ota_state, text, now, str(self.me))
        machine = text.split(" ", 1)[0].upper() in ("CQ!", "INFO!", "CHASERS!", "TIME!")
        self._ota_add({"time": now, "from": message["from"], "text": text, "kind": "data" if machine else "in",
                       "via": message.get("via")})
        de = ota.parse_de(text)
        if happened == "qsl" and de:  # a host's QSL: one more QSO in the log
            op = next((o for k, o in self.ota_ops.items() if ota.base_call(k) == ota.base_call(de[0])), None)
            where = (op.lat, op.lon) if op and op.lat is not None and op.lon is not None else None
            self._ota_log_qso(ota.qso(now, "chase", de[0], de[2], op.grid if op else None, where,
                                      self.my_position()))
        elif de and de[1]:  # a chaser's relay with its locator: for the log when we send it our QSL
            self._ota_chaser_grids[ota.base_call(de[0])] = de[1]
        award = ota.award_of(text)
        if award:
            self.ota_awards.append({"time": now, "name": award})
        if happened == "beacon":
            self._spawn(self._ota_beacon(self.ota_state.awaiting_beacon))

    def _ota_read(self, text: str, now: float) -> None:
        """The ops on the air, from the bot's CQ! and INFO! answers (and "OK1ABC-7: <what the op is>")."""
        head, sep, rest = text.partition(": ")
        if sep and head.upper() in self.ota_ops and rest.strip():
            self.ota_ops[head.upper()].description = rest.strip()
        page = ota.parse_cq(text, now)
        if page:
            if page.number == 1:
                self.ota_ops = {}
            self.ota_ops.update({op.station: op for op in page.items})
            for op in page.items:
                self.ota_state.op_heard(op)
            self.ota_ops_heard = now
        elif text.lower().startswith("no ops on the air"):
            self.ota_ops, self.ota_ops_heard = {}, now
        info = ota.parse_info(text, now)
        if info:
            station, kind, value = info
            if kind == "nil":
                self.ota_ops.pop(station, None)
                for key in [k for k in self.ota_ops if ota.base_call(k) == ota.base_call(station)]:
                    del self.ota_ops[key]
            elif kind == "desc":
                self.ota_ops.setdefault(station, ota.Op(station, heard=now)).description = str(value)
            elif isinstance(value, ota.Op):
                old = self.ota_ops.get(station)
                value.description = old.description if old else ""
                self.ota_ops[station] = value
                self.ota_state.op_heard(value)

    async def _ota_beacon(self, why: str) -> None:
        """The position report the bot asked for, from this very station: by radio only for our own op
        (the bot takes a host's beacon only from RF); for a chase the way our CHASE went (radio, internet or
        both – then sent when either way gets it out, so a missing TNC does not stop it going by the internet)."""
        position = self.my_position()
        note = "ota_no_position"
        if position and not self.exclusive_mode:
            via = "radio" if why == "HOST" else self._ota_chase_via
            ways = {"radio": [(True, False)], "internet": [(False, True)]}.get(via, [(False, True), (True, False)])
            note = "ota_beacon_failed"
            for rf, to_is in ways:
                try:
                    await self._send_own_position(*position, to_is=to_is, rf=rf)
                    note = "ota_beacon_sent"
                except (TransmitRefused, ConnectionError) as err:
                    _LOGGER.debug("OTA beacon not sent (%s): %s", "radio" if rf else "internet", err)
        self._ota_add({"time": time.time(), "from": str(self.me), "text": "", "kind": "note", "note": note})

    def _ota_log_qso(self, entry: dict[str, Any]) -> None:
        self.ota_log.append(entry)
        if entry["role"] == "chase":  # that host's op: worked (Who is on the air)
            self.ota_state.worked[ota.base_call(entry["station"])] = entry["time"]
        self._schedule_save()

    def ota_unread(self) -> int:
        """The bot's answers (a chaser on our op, a QSL, an award…) that came since APRS OTA was last open;
        not its lists of ops or chasers, which the screen shows anyway."""
        return sum(1 for x in self.ota if x.get("kind") == "in" and x.get("time", 0) > self.ota_seen)

    def ota_logged(self, station: str) -> float | None:
        """When we last worked this host (its QSL, in the log), in any op; None when never."""
        key = ota.base_call(station)
        times = [q.get("time", 0) for q in self.ota_log if q.get("role") == "chase" and ota.base_call(str(q.get("station", ""))) == key]
        return max(times) if times else None

    def ota_adif(self, band: str | None = None) -> str:
        """The QSO log as ADIF, for other logbooks; the band ("2m") only when asked."""
        from .config import VERSION_LABEL  # noqa: PLC0415

        return ota.to_adif(self.ota_log, str(self.me), "APRS & Packet", VERSION_LABEL, band)

    # ─── the OTA log to online logbooks ───────────────────────────────

    def ota_login(self, service: str) -> bool:
        """The login for "qrz" or "eqsl" is in Settings (and a callsign of our own)."""
        c = self.config
        return bool(c.configured and (c.qrz_key if service == "qrz" else c.eqsl_password))

    def ota_pending(self, service: str) -> list[dict[str, Any]]:
        """The QSOs of the log not yet uploaded there, the oldest first."""
        return sorted((q for q in self.ota_log if not q.get(service) and q.get("station") and q.get("time")),
                      key=lambda q: q["time"])

    async def ota_upload(self, service: str, band: str) -> dict[str, Any]:
        """The pending QSOs to "qrz" or "eqsl", with this band, one a request; each taken (or there already) is
        marked in the log and not sent again. Stops when the service cannot be used (no connection, the login),
        or after three refused in a row. {"sent", "dup", "failed", "error"}."""
        from .config import VERSION  # noqa: PLC0415

        out: dict[str, Any] = {"sent": 0, "dup": 0, "failed": 0, "error": ""}
        async with self._upload_lock:
            if not self.ota_login(service):
                return out
            c, me = self.config, str(self.me)
            key, password, nickname = c.qrz_key, c.eqsl_password, c.eqsl_nickname
            user = c.eqsl_user or ota.base_call(me)
            agent = f"aprs-kiss/{VERSION} (+https://github.com/michalsiman/aprs-kiss-app)"
            refused = 0
            for q in self.ota_pending(service):
                try:
                    if service == "qrz":
                        got = await asyncio.to_thread(logupload.send_qrz, ota.adif_record(q, me, band), key, agent)
                    else:  # eQSL compares our locator with the profile's: left out
                        record = ota.adif_record(q, me, band, my_grid=False,
                                                 extra=(("APP_EQSL_QTH_NICKNAME", nickname),))
                        got = await asyncio.to_thread(logupload.send_eqsl, record, user, password, agent)
                except logupload.Rejected as err:
                    out["failed"] += 1
                    out["error"] = str(err)
                    refused += 1
                    if refused >= 3:
                        break
                    continue
                except logupload.UploadError as err:
                    out["error"] = str(err)
                    break
                refused = 0
                out["sent" if got == "added" else "dup"] += 1
                q[service] = time.time()
                self._schedule_save()
        return out

    def ota_read(self) -> None:
        if self.ota_unread():
            # the bot's last answer, not our own message: its time is when it came, ours the clock's
            self.ota_seen = max(x.get("time", 0) for x in self.ota if x.get("kind") == "in")
            self._schedule_save()

    def _ota_add(self, entry: dict[str, Any]) -> None:
        self.ota.append(entry)
        self._schedule_save()
        self._emit("ota", {"entry": entry})

    def ota_wait(self, text: str, now: float | None = None) -> float:
        """Seconds before the bot would answer this command again (0: now)."""
        return self.ota_limiter.wait(ota.command_of(text), now or time.time())

    def ota_hosting(self, now: float | None = None) -> bool:
        return self.ota_state.hosting and self.ota_state.host_until > (now or time.time())

    async def send_ota(self, text: str, via: str = "both") -> dict[str, Any]:
        """A command to the OTA bot. HOST and QSL go by radio whatever `via` says: the bot takes them from RF
        only. A command the bot would not answer now (its rate limits) is not sent."""
        self._not_in_bbs_mode()
        text = " ".join(text.split())
        if not text:
            raise ValueError("Empty message")
        command = ota.command_of(text)
        now = time.time()
        wait = self.ota_limiter.wait(command, now)
        if wait:
            raise ValueError(f"The OTA bot would not answer {command} now; wait {int(wait // 60) + 1} min")
        if command in ota.RF_ONLY:
            if not self.station.tx_enabled:
                raise TransmitRefused("Transmitting is off")
            via = "radio"
        msg = await self.station.send_message(ota.BOT, text, via=via)
        self.ota_limiter.note(command, now)
        if command == "CHASE":
            self._ota_chase_via = via
        state = self.ota_state
        words = text.split()
        target, said = "", ""
        if text.startswith("@") and len(words) > 1 and words[1].upper() == "QSL":
            target, said = words[0][1:], " ".join(words[2:])
        elif command == "QSL" and len(words) > 1:
            target, said = words[1].lstrip("@"), " ".join(words[2:])
        if target:  # our QSL to a chaser on our op: a QSO in the log
            state.chasers = [c for c in state.chasers if ota.base_call(c) != ota.base_call(target)]
            self._ota_log_qso(ota.qso(now, "host", target, said, self._ota_chaser_grids.get(ota.base_call(target)),
                                      here=self.my_position()))
        self._ota_add({"time": now, "from": str(self.me), "text": msg.text, "kind": "out", "msg_no": msg.msg_id,
                       "via": via})
        return msg.as_dict()

    def _on_connection_state(self, connected: bool) -> None:
        self._on_update()

    def _on_update(self) -> None:
        self._emit("update")

    async def send_aprs_message(self, to: str, text: str, via: str = "both", path: list[str] | None = None,
                                want_ack: bool = True) -> dict[str, Any]:
        """A message (repeated until acknowledged, unless want_ack is False; a query always goes once, without a
        message number); `path`: by radio over these digipeaters instead of the configured path."""
        self._not_in_bbs_mode()
        if self.is_group(to):  # a message group: nobody acknowledges it (APRS 1.2 ch. 14), so it goes once
            want_ack = False
        if not self.config.message_ids:  # Settings › Messaging: no message numbers (old radios, some services)
            want_ack = False
        if queries.is_query(text):  # a query goes once, without a message number, in capitals (APRS 1.2 ch. 15)
            want_ack, text = False, text.strip().upper()
        msg = await self.station.send_message(to, text, want_ack=want_ack, via=via, path=path)
        item = {"direction": "out", "from": str(self.me), "to": msg.to, "text": msg.text, "time": msg.created,
                "msg_no": msg.msg_id, "via": via}
        self.messages.append(item)
        self._schedule_save()
        self._emit("aprs_message", {"message": item})
        return msg.as_dict()

    def is_group(self, call: str) -> bool:
        """One of our message groups (Settings › Messaging)."""
        return str(call or "").strip().upper() in self.config.groups()

    @staticmethod
    def party(m: dict[str, Any]) -> str:
        """Whose conversation a message is in: the other station's, or the message group's."""
        return (m.get("group") or (m["from"] if m["direction"] == "in" else m["to"])).upper()

    def delete_conversation(self, call: str) -> int:
        """Forget all messages with this station or group (in and out); how many went. Ours still waiting are not
        sent any more: nobody could see or cancel them."""
        call = call.upper()
        self.station.cancel_pending(call)
        keep = [m for m in self.messages if self.party(m) != call]
        gone = len(self.messages) - len(keep)
        self.messages = deque(keep, maxlen=MESSAGE_HISTORY)
        if gone:
            self.messages_deleted[call] = time.time()
            self._schedule_save()
            self._on_update()
        return gone

    def message_state(self, msg_no: str | None) -> str | None:
        msg = self.station.outgoing.get(str(msg_no)) if msg_no else None
        return msg.shown_state if msg else None

    def message_queued(self, msg_no: str | None) -> bool:
        """One of our messages not sent yet: an earlier one to the same station still waits for its ack."""
        msg = self.station.outgoing.get(str(msg_no)) if msg_no else None
        return bool(msg and msg.queued and msg.state == "pending")

    def message_blocked(self, msg_no: str | None) -> str:
        """Why one of our waiting messages is on hold: its next try cannot go out; empty: it is not."""
        msg = self.station.outgoing.get(str(msg_no)) if msg_no else None
        return msg.blocked if msg and msg.state == "pending" else ""

    def pending_count(self, call: str) -> int:
        """How many of our messages to this station are still repeated, waiting for an ack."""
        return len(self.station.pending(call))

    def cancel_pending(self, call: str) -> int:
        """Stop repeating all our messages to this station (Messages › Cancel pending); how many."""
        return self.station.cancel_pending(call)

    def cancel_message(self, msg_no: str | None) -> bool:
        """Stop repeating one of our messages; True when it was still pending."""
        return bool(msg_no) and self.station.cancel(str(msg_no))

    async def resend_message(self, item: dict[str, Any]) -> dict[str, Any]:
        """Re-TX one of our messages, or start one still waiting over: with its own message number, the same way it
        went, its tries from the first one again. A station that got it before (only its ack was lost) sees a duplicate and acknowledges it
        again. A message sent without a number (a query) simply goes once more."""
        if item.get("direction") != "out":
            raise ValueError("Only our own messages are sent again")
        self._not_in_bbs_mode()
        via = item.get("via") if item.get("via") in STATION_VIA else "both"
        msg_no = str(item.get("msg_no") or "")
        if not msg_no or msg_no.startswith("noack"):
            return await self.send_aprs_message(item["to"], item["text"], via=via)
        msg = await self.station.resend(msg_no, item["to"], item["text"], via=via)
        for key in ("failed", "gave_up", "state"):
            item.pop(key, None)
        self._schedule_save()
        self._emit("update", {})
        return msg.as_dict()

    def set_message_via(self, item: dict[str, Any], via: str) -> None:
        """Another way ("radio", "internet", "both") for one of our messages: its next try, or a Re-TX, goes by it."""
        if item.get("direction") != "out" or via not in STATION_VIA:
            raise ValueError("Only our own messages, by radio, internet or both")
        item["via"] = via
        msg = self.station.outgoing.get(str(item.get("msg_no") or ""))
        if msg and msg.to.upper() == item["to"].upper():
            self.station.set_via(msg, via)
        self._schedule_save()
        self._emit("update", {})

    def _message_sent_later(self, msg: OutgoingMessage) -> None:
        """When it last went out, kept with the message: its copy at aprs.fi may be from then."""
        item = self._sent_item(msg.msg_id, msg.to)
        if item is not None:
            item["last_tx"] = time.time()
            self._schedule_save()

    def _message_settled(self, msg: OutgoingMessage) -> None:
        """No longer waiting for its ack: how it ended is kept on the saved message, to be shown after a restart too
        (one not acknowledged has "failed")."""
        item = self._sent_item(msg.msg_id, msg.to)
        if item is not None:
            item.pop("state", None)
            if msg.state in ("acked", "rejected", "cancelled"):
                item["state"] = msg.state
        self._schedule_save()

    def _sent_item(self, msg_id: str, to: str) -> dict[str, Any] | None:
        """Our saved message (in self.messages) with this number to this station, the latest one."""
        return next((m for m in reversed(self.messages) if m["direction"] == "out" and str(m.get("msg_no")) == msg_id
                     and m["to"].upper() == to.upper()), None)

    def _message_acked(self, msg) -> None:
        item = self._sent_item(msg.msg_id, msg.to)
        if item is not None and item.pop("failed", None):  # it got there after all
            self._schedule_save()
        self._emit("acked", {"to": msg.to, "msg_id": msg.msg_id})

    def _message_failed(self, msg) -> None:
        """Never acknowledged, the retries used up: marked on the saved message, so it stays highlighted (with
        Re-TX at hand) after a restart too."""
        item = self._sent_item(msg.msg_id, msg.to)
        if item is not None:
            item["failed"], item["tries"] = True, msg.tries
            if msg.expired:  # not once more after a restart
                item["gave_up"] = True
            self._schedule_save()
        self._emit("update", {})

    def message_failed(self, item: dict[str, Any]) -> bool:
        """Our message never acknowledged: failed now, or saved as failed before a restart."""
        if item.get("direction") != "out":
            return False
        state = self.message_state(item.get("msg_no"))
        return state == "failed" or (state is None and bool(item.get("failed")))

    def message_info(self, msg_no: str | None) -> dict[str, Any] | None:
        """Our message's delivery: its state, tries and the digipeater that repeated it."""
        msg = self.station.outgoing.get(str(msg_no)) if msg_no else None
        return msg.as_dict() | {"shown": msg.shown_state} if msg else None

    # ─── message history from aprs.fi ─────────────────────────────────────

    @property
    def aprsfi_on(self) -> bool:
        return bool(self.config.aprsfi_key and self.config.configured and not self.exclusive_mode)

    def _same_window(self) -> float:
        """How far apart two copies of one message may be: at least as long as its retries go on."""
        return max(aprsfi.SAME_SECONDS, 1.5 * sum(self.station.retry_delays or ()))

    def aprsfi_wanted(self, conversation: str = "") -> None:
        """The user is about to look at messages (all, or one conversation): fetch the history unless it was
        asked lately. Never on a timer: aprs.fi wants requests only when somebody needs the answer."""
        if not (self.running and self.aprsfi_on) or self.kiss_mode:
            return
        key = conversation.upper()
        wait = min(APRSFI_LONGEST, APRSFI_EVERY * 2 ** self._aprsfi_fails)
        now = time.monotonic()
        if key in self._aprsfi_asked and now - self._aprsfi_asked[key] < wait:
            return
        self._aprsfi_asked[key] = now
        self._spawn(self._aprsfi_quietly(key))

    async def _aprsfi_quietly(self, conversation: str) -> None:
        try:
            await self.sync_aprsfi(conversation, everything=not conversation)
        except aprsfi.AprsFiError as err:  # logged, and shown under the aprs.fi link (its terms: tell the user)
            _LOGGER.warning("Message history from aprs.fi: %s", err)

    async def sync_aprsfi(self, conversation: str = "", everything: bool = True) -> int:
        """Fetch from aprs.fi the messages we do not have: to our callsigns, and ours to the stations we talk
        with (`everything`), and ours to `conversation`. Nothing is acknowledged or sent. How many came."""
        if not self.aprsfi_on:
            return 0
        async with self._aprsfi_lock:
            key, me = self.config.aprsfi_key, str(self.me)
            own = aprsfi.own_calls(me, self.config.aprsfi_calls)
            agent = f"aprs-kiss/{VERSION} (+https://github.com/michalsiman/aprs-kiss-app)"
            conversation = conversation.upper()
            found: list[dict[str, Any]] = []

            async def ask(calls: list[str]) -> None:
                for i in range(0, len(calls), aprsfi.PER_REQUEST):
                    entries = await asyncio.to_thread(aprsfi.fetch, calls[i:i + aprsfi.PER_REQUEST], key, agent)
                    found.extend(m for e in entries if (m := aprsfi.to_message(e, me, own)))

            try:
                if everything:
                    await ask(own)
                    await ask(self._aprsfi_partners(found, own, conversation))
                if conversation and conversation not in own:
                    await ask([conversation])  # alone: ours to it are not crowded out by other conversations
            except aprsfi.AprsFiError as err:
                self._aprsfi_fails = min(self._aprsfi_fails + 1, 6)
                self._aprsfi_state(str(err))
                raise
            self._aprsfi_fails = 0
            self._aprsfi_state("")
            if str(self.me) != me or self.config.aprsfi_key != key:
                return 0  # the settings changed while we asked
            return self._aprsfi_merge(found, everything)

    def _aprsfi_state(self, error: str) -> None:
        if error != self.aprsfi_error:
            self.aprsfi_error = error
            self._emit("aprsfi_state", {"error": error})

    def _aprsfi_partners(self, found: list[dict[str, Any]], own: list[str], skip: str) -> list[str]:
        """The stations talked with lately (here, or on another device as the answer shows), newest first: one
        request's worth. Not the automatic services: they answer everybody, and ours would drown among that."""
        services = {s.call.upper() for s in SERVICES}
        calls: list[str] = []
        talked = [m for m in self.messages if not (m.get("query") or m.get("auto"))]  # a query is no conversation
        for m in sorted([*talked, *found], key=lambda m: -m.get("time", 0)):
            call = aprsfi.party(m)
            if call not in own and call not in services and call != skip and call not in calls:
                calls.append(call)
        return calls[:aprsfi.PER_REQUEST]

    def _aprsfi_merge(self, found: list[dict[str, Any]], everything: bool) -> int:
        # the OTA bot, #APRSThursday and queries have their own places, not the inbox
        found = [m for m in found if not ota.is_bot(aprsfi.party(m)) and not thursday.is_server(aprsfi.party(m))
                 and not thursday.is_group_text(m["text"]) and not queries.directed(m["text"])
                 and not (m["direction"] == "in" and self.config.is_blocked(m["from"]))]
        new = aprsfi.new_messages(self.messages, found, self.messages_deleted, self._same_window())
        first = not self.aprsfi_synced
        if everything:
            self.aprsfi_synced = time.time()
        if new:
            ordered = sorted([*self.messages, *new], key=lambda m: m.get("time", 0))[-MESSAGE_HISTORY:]
            self.messages = deque(ordered, maxlen=MESSAGE_HISTORY)
            new = [m for m in new if any(m is kept for kept in ordered)]  # too old to keep: not counted
        if new or everything:
            self._schedule_save()
        if new:
            self._emit("messages_synced", {"new": new, "first": first})
            self._on_update()
        return len(new)

    # ─── terminal sessions ────────────────────────────────────────────────

    def _new_session(self, remote: Address, path: list[Address]) -> Session:
        key = str(remote)
        old = self.sessions.pop(key, None)
        if old:
            old.close()

        def on_text(text: str) -> None:
            self._terminal(key, "rx", text)
            if any(is_bell(line) for line in text.split("\n")):
                self._emit("bell", {"remote": key})

        def on_data(data: bytes) -> None:
            """A file transfer once it starts (YAPP), otherwise text for the terminal."""
            if key not in self._yapp and data[:2] == yapp.SI and self.config.files_accept:
                self._start_receiving(key)
            handler = self._yapp.get(key)
            if handler is not None:
                handler.feed(data)
                return
            text = sess.codec.decode(data).replace("\r\n", "\n").replace("\r", "\n")
            if text:
                on_text(text)

        def on_state(state: str, reason: str) -> None:
            if key in self._yapp:
                if state == CONNECTED:
                    handler = self._yapp[key]
                    if isinstance(handler, yapp.Sender) and handler.state == "new":
                        handler.start()
                elif state == DISCONNECTED:
                    self._transfer_link_gone(key, reason)
            else:
                self._terminal(key, "state", reason or state)
            self._emit("state", {"remote": key, "state": state})
            self._on_update()

        sess = Session(self.me, remote, path, self.send_frame, on_text, on_state)
        sess.on_data = on_data
        sess.t2 = self.link_t2()
        self.sessions[key] = sess
        return sess

    # ─── files (YAPP over a connected link) ───────────────────────────────

    def files_folder(self) -> Path:
        return (self._folder or data_dir()) / "files"

    def _transfer(self, key: str) -> dict[str, Any] | None:
        for t in reversed(self.transfers):
            if t["remote"] == key and t["state"] in ("connecting", "waiting", "offered", "sending", "receiving"):
                return t
        return None

    def _transfer_update(self, key: str, **changes: Any) -> None:
        t = self._transfer(key) or (self.transfers[-1] if self.transfers and self.transfers[-1]["remote"] == key else None)
        if t is not None:
            t.update(changes)
            if changes.get("state") in ("done", "refused", "cancelled", "failed"):
                t["ended"] = time.time()
                self._yapp.pop(key, None)
                self._offers.pop(key, None)
        self._emit("files", {"remote": key})
        self._on_update()

    def send_file(self, remote: str, name: str, data: bytes, path: str = "", over: str = "packet") -> None:
        """Connect to the station and send it a file (YAPP): over AX.25 packet through the TNC, or over a VARA
        session (over="vara": VARA FM, VARA HF or Data2G's VARA port – faster, and the modem itself makes sure
        everything arrives)."""
        self._not_in_bbs_mode()
        if not self.station.tx_enabled:
            raise TransmitRefused("Transmitting is switched off")
        addr = Address.parse(remote)
        key = str(addr)
        if key in self._yapp:
            raise ValueError(f"A file transfer with {key} is already running")
        if over == "vara":
            self._send_file_vara(key, yapp.safe_name(name), data, path)
            return
        if not self.connection.connected:
            raise ConnectionError("The TNC is not connected")
        via = [Address.parse(p) for p in Config(path=path).paths()]
        name = yapp.safe_name(name)
        self.transfers.append({"remote": key, "direction": "out", "name": name, "size": len(data), "done": 0,
                               "offset": 0, "state": "connecting", "started": time.time(), "detail": ""})
        sess = self._new_session(addr, via)

        def on_state(state: str, detail: str) -> None:
            changes: dict[str, Any] = {"state": state, "detail": detail}
            if state == "sending":
                changes["offset"] = int(detail or 0)
                changes["data_started"] = time.time()
                changes["acked_at_start"] = sess.acked_bytes
            self._transfer_update(key, **changes)
            if state in ("done", "refused", "cancelled"):
                self._spawn(self._hang_up(key))

        self._yapp[key] = yapp.Sender(name, data, sess.send_bytes, on_state)
        sess.connect()

    def _send_file_vara(self, key: str, name: str, data: bytes, path: str) -> None:
        if not self.vara or not self.vara.link_up:
            where = f"{self.config.vara_host}:{self.config.vara_port}" if self.config.vara_host else "(not set)"
            raise ConnectionError(f"VARA is not reachable at {where}")
        if self.vara.state != vara_mod.IDLE:
            raise ConnectionError("VARA is already in a session")
        via = Config(path=path).paths()
        self.transfers.append({"remote": key, "direction": "out", "name": name, "size": len(data), "done": 0,
                               "offset": 0, "state": "connecting", "started": time.time(), "detail": "", "vara": True})
        vara = self.vara

        def on_state(state: str, detail: str) -> None:
            changes: dict[str, Any] = {"state": state, "detail": detail}
            if state == "sending":
                changes["offset"] = int(detail or 0)
                changes["data_started"] = time.time()
                changes["acked_at_start"] = vara.delivered()
            self._transfer_update(key, **changes)
            if state in ("done", "refused", "cancelled"):
                self._spawn(self._hang_up(key))

        self._yapp[key] = yapp.Sender(name, data, vara.write, on_state)
        vara.remote = key
        self._spawn(self._connect_vara_file(key, via))

    async def _connect_vara_file(self, key: str, via: list[str]) -> None:
        if not self.vara:
            self._transfer_link_gone(key, "VARA is not available")
            return
        try:
            await self.vara.connect(key, via)
        except (ConnectionError, OSError) as err:
            self._transfer_link_gone(key, f"VARA: {err}")

    def transfer_progress(self, t: dict[str, Any]) -> int:
        """Bytes of the file the other side has (sending: acknowledged by the link)."""
        if t["direction"] == "out" and t["state"] == "sending" and t.get("vara") and self.vara:
            sent = self.vara.delivered() - t.get("acked_at_start", 0)
            return max(0, min(t["size"], t.get("offset", 0) + sent))
        if t["direction"] == "out" and t["state"] == "sending":
            sess = self.sessions.get(t["remote"])
            if sess is not None:
                sent = sess.acked_bytes - t.get("acked_at_start", 0)
                return max(0, min(t["size"], t.get("offset", 0) + sent))
        return t.get("done", 0) if t["state"] != "done" else t["size"]

    def _start_receiving(self, key: str, send: Callable[[bytes], None] | None = None) -> None:
        send = send or self.sessions[key].send_bytes
        folder = self.files_folder()
        self.transfers.append({"remote": key, "direction": "in", "name": "", "size": 0, "done": 0, "offset": 0,
                               "state": "waiting", "started": time.time(), "detail": ""})

        def ask(name: str, size: int, answer: Callable[[bool], None]) -> None:
            if self.config.is_blocked(key):  # refused at once, nobody is asked
                self._transfer_update(key, name=name, size=size)
                answer(False)
                return
            self._offers[key] = answer
            self._transfer_update(key, name=name, size=size, state="offered")
            self._emit("file_offer", {"remote": key, "name": name, "size": size})
            # nobody answered in two minutes: refused (only if this exact offer is still pending)
            def expire() -> None:
                if self._offers.get(key) is answer:
                    self.answer_file(key, False)
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_later(120, expire)

        def on_state(state: str, detail: str) -> None:
            changes: dict[str, Any] = {"state": state}
            if state == "receiving":
                changes.update(offset=int(detail or 0), data_started=time.time())
            if state == "done":
                changes["path"] = detail
            elif detail and state != "offered":
                changes["detail"] = detail
            self._transfer_update(key, **changes)

        def on_progress(got: int, size: int) -> None:
            t = self._transfer(key)
            if t is not None:
                t["done"] = got
                self._emit("files", {"remote": key})

        self._yapp[key] = yapp.Receiver(folder, send, ask, on_state, on_progress)

    def answer_file(self, remote: str, accept: bool) -> None:
        answer = self._offers.pop(remote, None)
        if answer:
            answer(accept)

    def cancel_transfer(self, remote: str) -> None:
        handler = self._yapp.get(remote)
        if handler is not None:
            with contextlib.suppress(ConnectionError, OSError):
                handler.cancel()
            self._spawn(self._hang_up(remote))

    async def _hang_up(self, key: str) -> None:
        if self._vara_session(key) and self.vara.state == vara_mod.CONNECTING and key not in self._yapp:
            with contextlib.suppress(ConnectionError, OSError):
                await self.vara.disconnect()
            return
        await asyncio.sleep(3)  # the last packets and their acknowledgements first
        if self._vara_session(key):
            if self.vara.state in (vara_mod.CONNECTING, vara_mod.CONNECTED) and key not in self._yapp:
                while self.vara.buffer > 0 and self.vara.state == vara_mod.CONNECTED:
                    await asyncio.sleep(1)  # VARA still sending the end: not cut off
                with contextlib.suppress(ConnectionError, OSError):
                    await self.vara.disconnect()
            return
        sess = self.sessions.get(key)
        if sess is not None and sess.state in (CONNECTING, CONNECTED) and key not in self._yapp:
            sess.disconnect()

    def _transfer_link_gone(self, key: str, reason: str) -> None:
        handler = self._yapp.pop(key, None)
        if isinstance(handler, yapp.Receiver):
            handler._close()  # noqa: SLF001 - the part received stays, to resume later
        t = self._transfer(key)
        if t is not None:
            self._transfer_update(key, state="failed", detail=reason or "link lost")

    def _terminal(self, remote: str, kind: str, text: str) -> None:
        entry = {"time": time.time(), "remote": remote, "kind": kind, "text": text}
        self.terminal.append(entry)
        if self.config.terminal_log:
            self._log_terminal(entry)
        self._emit("terminal", {"entry": entry})

    def terminal_log_folder(self) -> Path:
        return (self._folder or data_dir()) / "logs"

    def _log_terminal(self, entry: dict[str, Any]) -> None:
        """The connection's text in a file of its own per day and station: logs/2026-12-01_OK0BBS.txt. What came
        in as it came; what we sent after ">>> ", the link's events after "*** " with the time."""
        when = time.localtime(entry["time"])
        name = f"{time.strftime('%Y-%m-%d', when)}_{entry['remote'].replace('/', '_')}.txt"
        text = entry["text"].replace("\r\n", "\n").replace("\r", "\n")
        if entry["kind"] == "tx":
            text = "".join(f">>> {line}\n" for line in text.rstrip("\n").split("\n"))
        elif entry["kind"] == "state":
            text = f"\n*** {time.strftime('%H:%M:%S', when)} {text.strip()}\n"
        try:
            folder = self.terminal_log_folder()
            if diskguard.low(folder.parent):
                return  # the disk is nearly full: the station goes on, the log waits
            folder.mkdir(parents=True, exist_ok=True)
            if name != self._log_today:  # a new day's (or station's) file: old logs pruned first
                self._log_today = name
                diskguard.trim(folder, TERMINAL_LOG_DAYS, TERMINAL_LOG_BYTES, pattern="*.txt")
            with open(folder / name, "a", encoding="utf-8") as f:
                f.write(text)
        except OSError as err:
            if not self._log_failed:
                _LOGGER.warning("Terminal log not written: %s", err)
            self._log_failed = True

    def connect(self, remote: str, path: str = "", via: str = "ax25") -> None:
        """Connect the terminal: over AX.25 packet through the TNC, or over VARA FM (via="vara")."""
        self._not_in_bbs_mode()
        if not self.station.tx_enabled:
            raise TransmitRefused("Transmitting is switched off")
        if via == "vara":
            if not self.vara or not self.vara.link_up:
                where = f"{self.config.vara_host}:{self.config.vara_port}" if self.config.vara_host else "(not set)"
                raise ConnectionError(f"VARA FM is not reachable at {where}")
            if self.vara.state != vara_mod.IDLE:
                raise ConnectionError("VARA is already in a session")
            key = str(Address.parse(remote))
            self.vara.remote = key
            self._spawn(self.vara.connect(key, Config(path=path).paths()))
            return
        if not self.connection.connected:
            raise ConnectionError("The TNC is not connected")
        addr = Address.parse(remote)
        paths = Config(path=path).paths()
        sess = self._new_session(addr, [Address.parse(p) for p in paths])
        sess.connect()

    def disconnect(self, remote: str) -> None:
        if self._vara_session(remote):
            self._spawn(self.vara.disconnect())
            return
        sess = self.sessions.get(str(Address.parse(remote)))
        if sess:
            sess.disconnect()

    def send_text(self, remote: str, text: str) -> None:
        if self._vara_session(remote):
            if self.vara.state != vara_mod.CONNECTED:
                raise ConnectionError("Not connected")
            self._spawn(self.vara.send(text))
            self._terminal(str(Address.parse(remote)), "tx", text)
            return
        key = str(Address.parse(remote))
        sess = self.sessions.get(key)
        if sess is None:
            raise ConnectionError("Not connected")
        sess.send_text(text)
        self._terminal(key, "tx", text)

    def session_states(self) -> dict[str, str]:
        states = {k: s.state for k, s in self.sessions.items() if s.state != DISCONNECTED}
        if self.vara and self.vara.state != vara_mod.IDLE and self.vara.remote:
            states[self.vara.remote] = self.vara.state
        return states

    def session_info(self, remote: str) -> dict[str, Any] | None:
        """State of a terminal connection, with its connect attempts while it is connecting."""
        if self._vara_session(remote):
            v = self.vara
            return {"state": v.state, "via": "vara", "ptt": v.ptt, "busy": v.busy, "buffer": v.buffer}
        sess = self.sessions.get(str(Address.parse(remote))) if remote else None
        if sess is None or sess.state == DISCONNECTED:
            return None
        return {"state": sess.state, "attempts": sess.attempts, "max_attempts": CONNECT_ATTEMPTS,
                "started": sess.connect_started, "last_attempt": sess.last_attempt,
                "charset": sess.codec.charset if sess.codec.legacy else ""}

    # ─── VARA FM sessions for the terminal ────────────────────────────────

    def _vara_session(self, remote: str) -> bool:
        try:
            key = str(Address.parse(remote))
        except ValueError:
            return False
        return bool(self.vara and self.vara.state != vara_mod.IDLE and self.vara.remote == key)

    def _vara_state(self, state: str, reason: str) -> None:
        key = self.vara.remote if self.vara else ""
        if key and key in self._yapp:  # a file transfer's session
            handler = self._yapp[key]
            if state == vara_mod.CONNECTED and isinstance(handler, yapp.Sender) and handler.state == "new":
                handler.start()
            elif state == vara_mod.IDLE:
                self._transfer_link_gone(key, f"VARA: {reason}")
            self._emit("files", {"remote": key})
        elif key:
            self._terminal(key, "state", f"VARA: {reason}")
            self._emit("state", {"remote": key, "state": state})
        self._on_update()

    def _vara_data(self, data: bytes) -> bool:
        """A VARA session's data: a file transfer once one starts (YAPP), else text for the terminal."""
        key = self.vara.remote if self.vara else ""
        if not key:
            return False
        if key not in self._yapp and data[:2] == yapp.SI and self.config.files_accept:
            self._start_receiving(key, self.vara.write)
        handler = self._yapp.get(key)
        if handler is None:
            return False
        handler.feed(data)
        return True

    def _vara_text(self, text: str) -> None:
        if self.vara and self.vara.remote:
            self._terminal(self.vara.remote, "rx", text)

    # ─── Winlink e-mail (B2F; over telnet to the CMS for now) ──────────────

    def winlink_call(self) -> str:
        """The Winlink account: the callsign without an SSID."""
        return self.me.call

    def winlink_mailbox(self) -> wl2k.Mailbox:
        call = self.winlink_call()
        if self._winlink_box is None or self._winlink_box.dir.name != call:
            self._winlink_box = wl2k.Mailbox((self._folder or data_dir()) / "winlink", call)
        return self._winlink_box

    def winlink_compose(self, to: list[str], subject: str, body: str, cc: list[str] | None = None,
                        files: list[wl2k.Attachment] | None = None) -> wl2k.Message:
        """A new message into the outbox; it goes out with the next exchange. ValueError when it is not valid."""
        msg = wl2k.Message.new(self.winlink_call(), to, subject, body, cc=cc, files=files)
        problem = msg.validate()
        if problem:
            raise ValueError(problem)
        self.winlink_mailbox().add(wl2k.OUTBOX, msg)
        self._emit("winlink", {"state": "outbox"})
        return msg

    async def winlink_exchange(self) -> wl2k.Stats:
        """Connect to the CMS over the internet, send the outbox and fetch what waits.

        Emits "winlink" events: state connecting / exchanging / done / error (with text)."""
        if self.winlink_busy:
            raise ConnectionError("Winlink is already connected")
        if not self.config.configured:
            raise ValueError("no callsign")
        box = self.winlink_mailbox()
        pos = self.my_position()
        session = wl2k.Session(self.winlink_call(), self.config.winlink_password,
                               locator=position_to_locator(*pos) if pos else "", version=VERSION)
        self.winlink_busy, self.winlink_log = True, session.log
        self._emit("winlink", {"state": "connecting"})

        def received(msg: wl2k.Message) -> None:
            box.add(wl2k.INBOX, msg)
            self._emit("winlink", {"state": "received", "mid": msg.mid, "from": msg.sender, "subject": msg.subject})

        def sent(mid: str, _rejected: bool) -> None:
            box.move(mid, wl2k.OUTBOX, wl2k.SENT)
            self._emit("winlink", {"state": "sent", "mid": mid})

        def status(text: str) -> None:
            self._emit("winlink", {"state": "exchanging", "text": text})

        try:
            host, port = self.winlink_server
            stats = await wl2k_telnet.connect_cms(session, box.messages(wl2k.OUTBOX), host=host, port=port,
                                                  on_received=received,
                                                  on_sent=sent, have=box.has, on_status=status)
        except wl2k.LoginFailed as err:
            self._emit("winlink", {"state": "error", "text": str(err), "login": True})
            raise
        except (wl2k.B2FError, OSError) as err:
            self._emit("winlink", {"state": "error", "text": str(err) or type(err).__name__})
            raise ConnectionError(str(err) or type(err).__name__) from err
        finally:
            self.winlink_busy = False
        self._emit("winlink", {"state": "done", "received": len(stats.received), "sent": len(stats.sent)})
        return stats

    # ─── chat (plain text in UI frames) ───────────────────────────────────

    @staticmethod
    def is_aprs(frame: Frame) -> bool:
        info = frame.info
        return frame.destination.call.startswith("AP") or (bool(info) and chr(info[0]) in APRS_TYPES)

    def _chat_frame(self, frame: Frame) -> None:
        # Packet chat only: APRS packets never show up in the chat.
        if not frame.info or frame.source == self.me or self.is_aprs(frame):
            return
        mode = self.config.chat_rx
        if mode == "direct":
            if frame.destination != self.me:
                return
        elif mode == "custom":
            if str(frame.destination) not in self.config.chat_rx_calls.split(","):
                return
        elif mode != "all" and frame.destination.call not in CHAT_DESTINATIONS and frame.destination != self.me:
            return
        if mode in ("all", "custom", "direct") and (
            frame.pid != PID_NO_LAYER3 or any(b == 127 or (b < 32 and b not in (9, 10, 13)) for b in frame.info)
            or not frame.info.strip()
        ):
            return
        if self.config.is_blocked(str(frame.source)):
            return
        now = time.time()
        key = f"{frame.source}|{frame.destination}|{frame.info!r}"
        for k in [k for k, t in self._chat_recent.items() if now - t > CHAT_DUPLICATE_SECONDS]:
            del self._chat_recent[k]
        if key in self._chat_recent:
            return
        self._chat_recent[key] = now
        text = frame.info.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n").strip()
        prefix = f"{frame.source}: "
        if text.upper().startswith(prefix.upper()):
            text = text[len(prefix):]
        entry = {"time": now, "from": str(frame.source), "to": str(frame.destination), "text": text, "out": False}
        if mode == "all" and frame.destination.call not in CHAT_DESTINATIONS and frame.destination != self.me:
            entry["quiet"] = True  # a node's beacon and the like: shown, without a sound or a notification
        self._chat_add(entry)

    # ─── MesNet ───────────────────────────────────────────────────────────

    async def _mesnet_send(self, raw: bytes) -> None:
        self._not_in_bbs_mode()
        await self.send_frame(raw)

    def _mesnet_locator(self) -> str | None:
        here = self.my_position()
        return locgrid.name(here[0], here[1], 6).upper() if here else None

    def _mesnet_changed(self, kind: str, data: dict[str, Any]) -> None:
        self._schedule_save()
        self._emit("mesnet", {"kind": kind, **data})

    def _chat_add(self, entry: dict[str, Any]) -> None:
        self.chat.append(entry)
        self._emit("chat", {"entry": entry})

    def clear_chat(self) -> int:
        """The whole packet chat forgotten (it cannot be brought back); returns how many lines went."""
        n = len(self.chat)
        self.chat.clear()
        self._emit("chat_cleared", {"count": n})
        return n

    def chat_text(self) -> str:
        """The packet chat as plain text, one line per message (date, time, callsign, text), for a .txt file."""
        out = []
        for e in self.chat:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.get("time", 0)))
            text = str(e.get("text", "")).replace("\n", "\n" + " " * 22)
            out.append(f"{when}  {e.get('from', '')}: {text}")
        return "\n".join(out) + ("\n" if out else "")

    async def send_chat(self, text: str) -> None:
        """Packet chat: just the text in UI frames to CQ, over the chosen digipeaters (config.chat_via) or direct;
        nothing of APRS."""
        self._not_in_bbs_mode()
        text = text.strip()
        if not text:
            return
        path = ",".join(map(str, self.config.via_path(self.config.chat_via)))
        for part in chat_parts(text):
            await self.send_unproto("CQ", part, path)
        self._chat_add({"time": time.time(), "from": str(self.me), "to": "CQ", "text": text, "out": True})

    async def send_unproto(self, destination: str, text: str, path: str = "") -> None:
        """A UI frame with plain text (classic unproto, e.g. to CQ or ID)."""
        self._not_in_bbs_mode()
        frame = Frame(Address.parse(destination or "CQ"), self.me,
                      [Address.parse(p) for p in Config(path=path).paths()], text.replace("\n", "\r").encode("utf-8"))
        await self.send_frame(frame.encode())
