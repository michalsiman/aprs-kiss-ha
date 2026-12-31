"""The APRS station: receive, acknowledge, send with retries.

The engine (engine.py) gives it callbacks for packets,
messages and state changes, and a way to send frames.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import logging
import re
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from . import aprs, deadreckon, deviceid, history, lastheard, multiline, queries
from .ax25 import Address, Frame

_LOGGER = logging.getLogger(__name__)

# A packet heard again (digipeated copies) within this time is a duplicate.
DUPLICATE_SECONDS = 30
# A message heard again (the sender retrying) within this time is not shown again.
MESSAGE_DUPLICATE_SECONDS = 600
# Outgoing message retries until an ack: seconds after the previous try.
RETRY_DELAYS = (30, 60, 120, 240)
HOLD_CHECK_SECONDS = 2  # a message that could not go out: how often to look whether it can now
HOLD_AGAIN_SECONDS = 10  # refused although nothing seems to be in the way: tried again after this
# Transmit limits: at least this gap between frames, at most this many per 10 minutes.
MIN_TX_GAP = 3.0
MAX_TX_PER_10_MIN = 30
MAX_HEARD = 500
HEARD_KEEP = 24 * 3600  # stations heard in the last day come back after a restart (an update, the phone)
IS_COPIES_SECONDS = 60  # copies of one packet through several iGates arrive within this time
TRACK_SECONDS = 24 * 3600  # where each station was in the last day (the map's trails: 15 min to 24 h)
TRACK_POINTS = 240  # a heard station's at most; past that the points that add least to its shape go (_thin)
MY_TRACK_POINTS = 1000  # our own, from a GPS that moves a point every 30 m: a day's drive keeps its turns
TRACK_MIN_MOVE_DEG = 0.0003  # about 30 m: a new point only when the station really moved


@dataclass
class StationConfig:
    callsign: str
    path: list[str] = field(default_factory=lambda: ["WIDE1-1", "WIDE2-1"])
    symbol: str = "/-"
    comment: str = ""


@dataclass
class OutgoingMessage:
    msg_id: str
    to: str
    text: str
    created: float
    tries: int = 0
    state: str = "pending"  # pending, acked, rejected, failed, cancelled (its retries stopped by the user)
    acked_at: float | None = None
    via: str = "both"  # radio, internet or both
    digipeated_by: str = ""  # the digipeater heard repeating it (before the ack): it is on its way
    path: list[str] | None = None  # by radio over these digipeaters, not the configured path
    round: int = 0  # bumped when it starts over: an older retry loop of this message then stops without a word
    attempt: int = 0  # which try of the schedule it is at
    delays: tuple[int, ...] = ()  # the schedule: seconds between its tries, as set when it started
    queued: bool = False  # not sent yet: an earlier message to the same station still waits for its ack
    blocked: str = ""  # its next try is due but cannot go out, and why: tx_off, limit, no_is, no_tnc
    listening: bool = False  # all its tries used up, sent once more whenever the station is heard (retry_heard_seconds)
    listen_from: float = 0  # … heard after this (time.monotonic()); the gap doubles with each such try
    listen_until: float = 0  # … and given up then
    heard: bool = False  # … it was: the next try is due
    heard_tries: int = 0
    expired: bool = False  # given up because the station was not heard (or never acknowledged) in all that time
    next_at: float | None = None  # when the next try goes, or it is given up (time.monotonic())

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.msg_id, "to": self.to, "text": self.text, "state": self.state,
                "tries": self.tries, "created": self.created, "acked_at": self.acked_at, "via": self.via,
                "digipeated_by": self.digipeated_by, "attempt": self.attempt, "attempts": self.attempts,
                "next_in": self.next_in, "blocked": self.blocked, "queued": self.queued,
                "listening": self.listening and self.state == "pending"}

    @property
    def attempts(self) -> int:
        """How many tries the schedule has: the first one and one after each wait."""
        return len(self.delays) + 1 if self.delays else 0

    @property
    def next_in(self) -> float | None:
        """Seconds to the next try (after the last one: to giving up); None when nothing more is coming, it is on
        hold (blocked), or waits until the station is heard."""
        if self.state != "pending" or self.next_at is None or self.blocked or self.listening:
            return None
        return max(0.0, self.next_at - time.monotonic())

    @property
    def shown_state(self) -> str:
        """What the user sees: pending splits into not sent yet (pending), sent (nothing heard yet) and digipeated
        (a digipeater repeated it)."""
        if self.state == "pending" and self.tries:
            return "digipeated" if self.digipeated_by else "sent"
        return self.state


# Where a message goes: arguments for send_info.
VIA = {"radio": {"rf": True, "to_is": False}, "internet": {"rf": False, "to_is": True}, "both": {"rf": True, "to_is": True}}


class TransmitRefused(Exception):
    """Transmitting is switched off or the limit was reached; `code` says which, where the app shows it."""

    def __init__(self, text: str = "", code: str = "tx_off") -> None:
        super().__init__(text)
        self.code = code


class Station:
    """One APRS station on one TNC."""

    def __init__(
        self,
        config: StationConfig,
        send_frame: Callable[[bytes], Awaitable[None]],
        parse: Callable[[str], dict[str, Any]],
        on_packet: Callable[[dict[str, Any]], None],
        on_message: Callable[[dict[str, Any]], None],
        on_update: Callable[[], None],
        next_msg_number: Callable[[], int],
    ) -> None:
        self.config = config
        self.me = Address.parse(config.callsign)
        self._path = [Address.parse(p) for p in config.path if p.strip()]
        self._send_frame = send_frame
        self._parse = parse
        self._on_packet = on_packet
        self._on_message = on_message
        self._on_update = on_update
        self._next_msg_number = next_msg_number
        self.tx_enabled = False
        # Set by the hub when APRS-IS is connected: sends one info field from us to APRS-IS.
        self.send_is: Callable[[str], Awaitable[bool]] | None = None
        # who hears us (set by the engine): one of ours went out by radio; one of ours came back from the air
        self.on_own_sent: Callable[[str], None] | None = None
        self.on_own_heard: Callable[[str, list[str]], None] | None = None
        # another station's object or item: (its name, the station, killed) – ours of that name stops
        self.on_object: Callable[[str, str, bool], None] | None = None
        # a station's packet noted (set by the engine): (its entry, "rf"/"is", when it was heard before or None)
        self.on_acked: Callable[[OutgoingMessage], None] | None = None  # our message acknowledged
        self.ascii_messages = False  # messages (":…" packets) sent without accents
        self.retry_delays: tuple[int, ...] = ()  # seconds between a message's tries (empty: RETRY_DELAYS)
        # Message Groups (APRS 1.2 ch. 14): messages to these addressees are read too, never acknowledged
        self.groups: frozenset[str] = frozenset()
        self.on_heard: Callable[[dict[str, Any], str, float | None], None] | None = None
        # the packet on_heard is called for: the way it came (lastheard.snapshot), for the last-heard box
        self.heard_now: dict[str, Any] = {}
        self.heard: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.retry_heard_seconds: float = 0  # after the last try: once more whenever the station is heard, this long
        self.outgoing: OrderedDict[str, OutgoingMessage] = OrderedDict()
        self._starting: set[str] = set()  # stations a message is just being sent to for the first time
        # the new message number format (APRS 1.2 ch. 14): per station, the latest message number it sent us in
        # that format – the "AA" (free ack) put on our next message to it, at the moment it is transmitted
        self.reply_acks: dict[str, str] = {}
        self.on_failed: Callable[[OutgoingMessage], None] | None = None  # never acknowledged, retries used up
        self.tnc_ready: Callable[[], bool] = lambda: True  # the radio is there
        self.is_ready: Callable[[], bool] = lambda: self.send_is is not None  # APRS-IS takes our packets
        self.on_later_try: Callable[[OutgoingMessage], None] | None = None  # a message sent (again), not as it was written
        self.on_settled: Callable[[OutgoingMessage], None] | None = None  # a message is no longer waiting, whatever the reason
        self.last_packet: dict[str, Any] | None = None
        self.last_message: dict[str, Any] | None = None
        self.stats = {"received": 0, "duplicates": 0, "decode_errors": 0, "sent": 0,
                      "refused": 0, "digipeated_own": 0, "messages_received": 0}
        self.rf_missed = ""  # the last send_info: why the radio did not get it while APRS-IS did
        self._recent: dict[str, float] = {}
        self._recent_msgs: dict[tuple[str, str], float] = {}
        self._tx_times: deque[float] = deque()
        self._tx_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    # ─── receive ──────────────────────────────────────────────────────────

    def handle_frame(self, raw: bytes) -> None:
        try:
            frame = Frame.decode(raw)
        except ValueError as err:
            self.stats["decode_errors"] += 1
            _LOGGER.debug("Undecodable AX.25 frame (%s): %s", err, raw.hex())
            return
        now = time.time()
        if frame.source == self.me and self.on_own_heard:  # every copy counts (each digipeater's), not just the first
            self.on_own_heard(frame.info.decode("latin-1", "replace"),
                              [f"{d}{'*' if d.repeated else ''}" for d in frame.path])
        if frame.source == self.me:
            self._own_message_repeated(frame)
        tnc2 = frame.tnc2()
        key = f"{frame.source}>{frame.info!r}"
        self._expire(now)
        if key in self._recent:
            self.stats["duplicates"] += 1
            return
        self._recent[key] = now
        if frame.source == self.me:
            # Our own packet coming back from a digipeater.
            self.stats["digipeated_own"] += 1
            self._on_update()
            return
        self.stats["received"] += 1
        packet = self._parse(tnc2)
        packet.setdefault("from", str(frame.source))
        packet.setdefault("to", str(frame.destination))
        packet["raw"] = tnc2
        packet["path"] = [f"{d}{'*' if d.repeated else ''}" for d in frame.path]
        packet["received_at"] = now
        self.last_packet = packet
        self._remember_station(packet, now)
        self._heard_from(packet, "radio")
        self._on_packet(packet)
        if packet.get("format") == "message" and self._for_me(packet.get("addresse")):
            self._handle_message(packet, now, via_is=False)
        elif packet.get("format") == "message" and (group := self._group_of(packet.get("addresse"))):
            self._handle_group_message(packet, group, now, via_is=False)
        inner = packet.get("thirdparty")
        if isinstance(inner, dict) and inner.get("from") and inner["from"].strip().upper() != str(self.me):
            # An iGate (or a gateway) relayed this station to our radio. Its position goes on the
            # map and a message for us is ours: the ack goes back by radio for the iGate to pass on.
            inner = {**inner, "gated_by": str(frame.source), "received_at": now}
            self._remember_station(inner, now)
            self._heard_from(inner, "radio")
            if inner.get("format") == "message" and self._for_me(inner.get("addresse")):
                self._handle_message(inner, now, via_is=False)
            elif inner.get("format") == "message" and (group := self._group_of(inner.get("addresse"))):
                self._handle_group_message(inner, group, now, via_is=False)
        self._on_update()

    def handle_is_packet(self, packet: dict[str, Any]) -> bool:
        """A packet from APRS-IS; True when it was a message for us (handled here).
        Other packets only add the sender to the stations heard, marked as heard over the internet."""
        now = time.time()
        packet.setdefault("path", ["TCPIP"])
        self._heard_from(packet, "internet")
        if packet.get("from") and packet.get("format") != "message":
            self._remember_station(packet, now, via="is")
            self._on_update()
        if packet.get("format") == "message" and (group := self._group_of(packet.get("addresse"))):
            self._handle_group_message(packet, group, now, via_is=True)
            self._on_update()
            return False  # read, and otherwise a message like any other (an iGate still judges it)
        if packet.get("format") != "message" or not self._for_me(packet.get("addresse")):
            return False
        self._handle_message(packet, now, via_is=True)
        self._on_update()
        return True

    def _heard_from(self, packet: dict[str, Any], via: str) -> None:
        """A station heard this way: our message to it that ran out of tries is due once more, if it goes this way."""
        call = str(packet.get("from") or "").strip().upper()
        if packet.get("garbled"):
            return
        for msg in self.outgoing.values():
            if (msg.listening and not msg.queued and msg.state == "pending" and msg.to.upper() == call and msg.via in (via, "both")
                    and time.monotonic() >= msg.listen_from):
                msg.heard = True

    def remember_own(self, packet: dict[str, Any], via: str = "rf") -> None:
        """One of our own packets (an object we sent) noted like a heard one: it shows on the map and in the list."""
        self._remember_station(packet, time.time(), via=via)
        self._on_update()

    def _for_me(self, addressee: str | None) -> bool:
        return bool(addressee) and addressee.strip().upper() == str(self.me)

    def _group_of(self, addressee: str | None) -> str:
        """The message group this addressee is (ALL, QST, CQ…), or ""."""
        name = (addressee or "").strip().upper()
        return name if name in self.groups else ""

    def _remember_station(self, packet: dict[str, Any], now: float, via: str = "rf") -> None:
        """Note a station; `via` is "rf" (heard by the radio) or "is" (seen on APRS-IS).

        An APRS object (a repeater, an event, …) is a place of its own, under its own name: kept under
        the sender's callsign it moved the sender between all its objects (and drew trails across the
        country). A killed object goes away."""
        call = packet["from"]
        owner = None
        if packet.get("format") in ("object", "item") and (packet.get("object_name") or "").strip():
            owner, call = call, packet["object_name"].strip()
            if self.on_object and not packet.get("garbled") and owner.strip().upper() != str(self.me):
                self.on_object(call, owner, packet.get("alive") is False)
            if packet.get("alive") is False:
                self.heard.pop(call, None)
                return
        entry = self.heard.pop(call, None) or {"call": call, "count": 0, "first_heard": now}
        heard_before = entry.get("last_heard")
        if owner:
            entry["object_of"] = owner
        entry["count"] += 1
        previous = max(entry.get("last_is") or 0, entry.get("last_rf") or 0)
        entry["last_heard"] = now
        entry[f"last_{via}"] = now
        if not packet.get("garbled"):
            # before the copies are skipped: telemetry names, units and values come several in a minute
            self._note_telemetry(entry, packet, now)
        key = _copy_key(packet)
        same = entry.get("copy_key") == key
        if packet.get("garbled") or (via == "is" and previous and now - previous < IS_COPIES_SECONDS and same):
            # A packet received with bit errors, or another copy of the same packet that a
            # different iGate sent a few seconds later (often with its own additions, such
            # as LoRa signal reports): keep what the first copy said. A new position is no
            # copy, however soon it comes: a tracker on the move may beacon every few seconds.
            self.heard[call] = entry
            return
        entry["copy_key"] = key
        if via == "rf" or "last_rf" not in entry:
            # The radio path says more about the station than an internet path.
            entry["last_raw"] = packet["raw"]
            entry["path"] = packet["path"]
        if via == "rf":
            if packet.get("gated_by"):
                entry["gated_by"] = packet["gated_by"]  # heard only as relayed by this iGate
            else:
                entry.pop("gated_by", None)
                if not owner:
                    entry["last_own_rf"] = now  # its own transmission, directly or over digipeaters
                    queries.note_heard(entry, now)
        if not owner:  # an object: the device is its owner's, not the place's
            device = deviceid.from_raw(packet.get("raw") or "")
            if device:
                entry["device"] = device
        for k in ("latitude", "longitude", "symbol", "symbol_table", "comment", "speed", "course", "altitude", "status", "weather"):
            if packet.get(k) not in (None, {}, ""):
                entry[k] = packet[k]
        if packet.get("latitude") is not None and packet.get("longitude") is not None:
            # a weather warning's area (multiline object, issue #27): kept as points, the comment without it
            shape = multiline.parse(packet.get("comment"), packet["latitude"], packet["longitude"])
            if shape:
                entry["shape"] = shape.as_dict()
                entry["comment"] = shape.text
            else:
                entry.pop("shape", None)
            # an area object (APRS12c ch. 11: a circle, box, line… drawn by its owner, symbol \l)
            if isinstance(packet.get("area"), dict):
                entry["area"] = dict(packet["area"])
                if not packet.get("comment"):
                    entry.pop("comment", None)
            else:
                entry.pop("area", None)
        if packet.get("latitude") is not None and packet.get("longitude") is not None:
            # how much of it was left out on purpose (1–4, APRS12c ch. 6: a circle on the map); an exact one ends that
            if packet.get("posambiguity"):
                entry["posambiguity"] = packet["posambiguity"]
            else:
                entry.pop("posambiguity", None)
            _track(entry, now, packet["latitude"], packet["longitude"])
            # where it would be now (the map's dead reckoning): only from a position that says it moves
            dr = deadreckon.fix(packet, now)
            if dr:
                entry["dr"] = dr
            else:
                entry.pop("dr", None)
            # a Mic-E position says a status ("000" = EMERGENCY); another kind of position ends it
            if packet.get("format") == "mic-e" and packet.get("mbits"):
                entry["mic_e"] = packet["mbits"]
            else:
                entry.pop("mic_e", None)
        weather = packet.get("weather")
        if isinstance(weather, dict):
            weather = dict(weather)
            # In a weather report "course/speed" is wind direction and speed in mph;
            # aprslib reads it as course and knots converted to km/h.
            if packet.get("course") is not None:
                weather.setdefault("wind_direction", packet["course"])
            if packet.get("speed") is not None:
                weather.setdefault("wind_speed", round(packet["speed"] / 1.852 * 0.44704, 2))
            entry["weather"] = weather
            entry["weather_at"] = now  # the weather report itself: a station may also send other packets
            entry.pop("speed", None)
            entry.pop("course", None)
            history.note_weather(entry, weather, now)
        self.heard[call] = entry
        while len(self.heard) > MAX_HEARD:
            self.heard.popitem(last=False)
        if self.on_heard:
            self.heard_now = lastheard.snapshot(packet, call, via, now)
            try:
                self.on_heard(entry, via, heard_before)
            except Exception:  # noqa: BLE001 - an alert must not stop the receiving
                _LOGGER.exception("Station heard")

    def _note_telemetry(self, entry: dict[str, Any], packet: dict[str, Any], now: float) -> None:
        """Telemetry for the graphs: a "T#" report, base-91 telemetry in a position's comment, or the channels'
        names, units and equations (a message the station sends to itself, or to another station it speaks for)."""
        if packet.get("format") == "telemetry-message":
            target = (packet.get("addresse") or "").strip().upper()
            history.note_definition(self.heard.get(target, entry) if target and target != entry["call"] else entry, packet)
            return
        tel = packet.get("telemetry")
        if isinstance(tel, dict) and isinstance(tel.get("vals"), list):
            history.note_telemetry(entry, tel["vals"], str(tel.get("bits") or ""), now)
            return
        if packet.get("format") == "unknown":
            found = history.parse_t(packet.get("text") or "")
            if found:
                history.note_telemetry(entry, found[0], found[1], now)

    def _own_message_repeated(self, frame: Frame) -> None:
        """Our message heard back through a digipeater: it left our radio and is on its way (state digipeated)."""
        repeated = [str(d) for d in frame.path if d.repeated]
        if not repeated:
            return
        info = frame.info.decode("utf-8", "replace")
        if not info.startswith(":") or "{" not in info:
            return
        msg_id = info.rsplit("{", 1)[1].split("}")[0].strip()
        msg = self.outgoing.get(msg_id)
        if msg and msg.state == "pending" and not msg.digipeated_by:
            msg.digipeated_by = repeated[-1]
            self._on_update()

    def heard_state(self, now: float | None = None) -> list[dict[str, Any]]:
        """The stations heard in the last HEARD_KEEP, oldest first, to be saved."""
        now = time.time() if now is None else now
        return [e for e in self.heard.values() if now - (e.get("last_heard") or 0) <= HEARD_KEEP]

    def restore_heard(self, entries: list[dict[str, Any]], now: float | None = None) -> int:
        """Stations saved before the last stop, back in the list (those heard since stay as they are); their
        trails as they were (the map shows as much of them as its trail length). How many came back."""
        now = time.time() if now is None else now
        fresh = sorted((e for e in entries if now - (e.get("last_heard") or 0) <= HEARD_KEEP),
                       key=lambda e: e.get("last_heard") or 0)
        back: OrderedDict[str, dict[str, Any]] = OrderedDict()
        for e in fresh[-MAX_HEARD:]:
            if e["call"] not in self.heard:
                e["track"] = [list(p) for p in e.get("track") or () if isinstance(p, (list, tuple)) and len(p) >= 3]
                back[e["call"]] = e
        added = len(back)
        back.update(self.heard)  # heard after the start: newer, last in the order
        self.heard = back
        return added

    def _handle_message(self, packet: dict[str, Any], now: float, via_is: bool = False) -> None:
        sender = packet["from"]
        text = aprs.fix_mojibake(packet.get("message_text", ""))
        response = packet.get("response")
        if response in ("ack", "rej"):  # "ackMM" or "ackMM}AA": MM is ours
            self._acked(self.outgoing.get(str(packet.get("msgNo", ""))), sender, now, response)
            return
        msg_no = packet.get("msgNo")
        if packet.get("replyAck"):  # "text{MM}AA": AA acknowledges one of our messages to this station
            self._acked(self.outgoing.get(str(packet["replyAck"])), sender, now, "ack")
        if packet.get("replyLine") is not None and msg_no:  # it knows the format: its MM is our next AA
            self.reply_acks[sender.upper()] = str(msg_no)
        if not msg_no and re.fullmatch(r"(ack|rej)\S{1,6}", text.strip()):
            # an ack/rej whose message number is broken (non-ASCII, too long): not a message to show
            _LOGGER.debug("Malformed %s from %s: %r", text[:3], sender, text)
            return
        if msg_no and not queries.is_query(text):
            # Acknowledge every copy, also repeated ones: the sender did not hear our ack. A query is never
            # acknowledged, even one that came with a message number (APRS 1.2 ch. 15).
            # (an exact copy of its line number: "ackMM}AA" for "{MM}AA", APRS 1.2 ch. 14)
            self._spawn(self._send_ack(sender, str(packet.get("replyLine") or msg_no), via_is))
            dkey = (sender.upper(), str(msg_no))
            if dkey in self._recent_msgs:
                return
            self._recent_msgs[dkey] = now
        self.stats["messages_received"] += 1
        self.last_message = {"from": sender, "text": text, "msg_no": msg_no, "received_at": now,
                             "path": packet["path"], "raw": packet.get("raw", ""), "via": "internet" if via_is else "radio"}
        self._on_message(self.last_message)

    def _acked(self, msg: OutgoingMessage | None, sender: str, now: float, response: str) -> None:
        """One of our messages acknowledged (or rejected) by the station it went to. Also a cancelled or failed
        one: a copy did get there after all."""
        if not msg or msg.to.upper() != sender.upper() or msg.state not in ("pending", "cancelled", "failed"):
            return
        msg.state = "acked" if response == "ack" else "rejected"
        msg.acked_at = now
        if msg.state == "acked" and self.on_acked:
            self.on_acked(msg)
        self._settled(msg)
        _LOGGER.debug("Message %s to %s %s", msg.msg_id, msg.to, msg.state)

    def _handle_group_message(self, packet: dict[str, Any], group: str, now: float, via_is: bool = False) -> None:
        """A message to one of our message groups (APRS 1.2 ch. 14): read, never acknowledged – only a message
        to our own callsign is. Each one once: a numbered one by its number, the rest by their text."""
        sender = packet["from"]
        if packet.get("response") in ("ack", "rej") or sender.strip().upper() == str(self.me):
            return  # acks go between two stations; our own group message coming back
        text = aprs.fix_mojibake(packet.get("message_text", ""))
        msg_no = packet.get("msgNo")
        dkey = (sender.upper(), group, str(msg_no) if msg_no else text.strip())
        if dkey in self._recent_msgs:
            return
        self._recent_msgs[dkey] = now
        self.stats["messages_received"] += 1
        self.last_message = {"from": sender, "text": text, "msg_no": msg_no, "received_at": now, "group": group,
                             "path": packet["path"], "raw": packet.get("raw", ""), "via": "internet" if via_is else "radio"}
        self._on_message(self.last_message)

    def _expire(self, now: float) -> None:
        for k in [k for k, t in self._recent.items() if now - t > DUPLICATE_SECONDS]:
            del self._recent[k]
        for k in [k for k, t in self._recent_msgs.items() if now - t > MESSAGE_DUPLICATE_SECONDS]:
            del self._recent_msgs[k]

    # ─── transmit ─────────────────────────────────────────────────────────

    def _limit_reached(self, now: float) -> bool:
        while self._tx_times and now - self._tx_times[0] > 600:
            self._tx_times.popleft()
        return len(self._tx_times) >= MAX_TX_PER_10_MIN

    def limit_wait(self) -> int:
        """Seconds until the transmit limit lets the next frame out; 0: it does now."""
        now = time.monotonic()
        return max(1, round(self._tx_times[0] + 600 - now)) if self._limit_reached(now) else 0

    def _check_limit(self, now: float) -> None:
        if self._limit_reached(now):
            raise TransmitRefused(f"Transmit limit reached ({MAX_TX_PER_10_MIN} frames per 10 minutes)", "limit")

    async def send_info(self, info: str, rf: bool = True, to_is: bool = True, dest: str | None = None,
                        path: list[str] | None = None) -> None:
        """Send one APRS information field from our callsign: on RF (over the configured
        path) while transmitting is on, and to APRS-IS while connected. Third-party
        packets from the internet go on RF only; acks to internet messages only to APRS-IS.

        Transmitting on but the radio not reachable (no TNC connected): what went to APRS-IS still
        counts – sent, not refused – and `rf_missed` says why the radio did not get it.
        """
        self.rf_missed = ""
        if self.ascii_messages and info.startswith(":"):
            info = aprs.plain_ascii(info)
        sent_is = False
        if to_is and self.send_is is not None:
            try:
                sent_is = await (self.send_is(info) if dest is None else self.send_is(info, dest))
            except (OSError, ConnectionError) as err:
                _LOGGER.debug("Not sent to APRS-IS: %s", err)
        if not rf or not self.tx_enabled:
            if sent_is:
                self.stats["sent_is"] = self.stats.get("sent_is", 0) + 1
                self._on_update()
                return
            self.stats["refused"] += 1
            raise (TransmitRefused("Transmitting is switched off") if rf
                   else TransmitRefused("APRS-IS is not connected", "no_is"))
        async with self._tx_lock:
            now = time.monotonic()
            self._check_limit(now)
            if self._tx_times and now - self._tx_times[-1] < MIN_TX_GAP:
                await asyncio.sleep(MIN_TX_GAP - (now - self._tx_times[-1]))
            # dest: Mic-E carries the position in the destination address; else our software's TOCALL
            hops = [Address.parse(h) for h in path] if path is not None else list(self._path)
            frame = Frame(Address.parse(dest or aprs.TOCALL), self.me, hops,
                          info.encode("utf-8", "replace"))
            try:
                await self._send_frame(frame.encode())
            except ConnectionError as err:
                if not sent_is:
                    raise
                self.rf_missed = str(err)  # the internet has it; the radio is not there (no TNC)
                self.stats["sent_is"] = self.stats.get("sent_is", 0) + 1
                self._on_update()
                return
            if self.on_own_sent:
                self.on_own_sent(info)
            self._tx_times.append(time.monotonic())
            self.stats["sent"] += 1
            _LOGGER.debug("Sent %s", frame.tnc2())
        self._on_update()

    async def _send_ack(self, to: str, msg_no: str, via_is: bool = False) -> None:
        try:
            await self.send_info(aprs.ack(to, msg_no), rf=not via_is, to_is=via_is)
        except (TransmitRefused, ConnectionError) as err:
            _LOGGER.debug("Ack to %s not sent: %s", to, err)

    async def send_message(self, to: str, text: str, want_ack: bool = True, via: str = "both",
                           path: list[str] | None = None) -> OutgoingMessage:
        """Send a message; with an id it is repeated until the recipient acknowledges it. One such message at a time to
        a station, so they arrive in order: while an earlier one waits for its ack, this one is queued.
        `via`: "radio" (RF only), "internet" (APRS-IS only) or "both"; `path`: by radio over these digipeaters."""
        if via not in VIA:
            raise ValueError(f"via must be one of {', '.join(VIA)}")
        try:
            to = str(Address.parse(to))
        except ValueError:
            # an unacknowledged message may go to a name longer than a callsign (TACTICAL, up to 9 characters)
            name = to.strip().upper()
            if want_ack or not 0 < len(name) <= 9 or not all(c.isalnum() or c == "-" for c in name):
                raise
            to = name
        msg_id = aprs.message_id(self._next_msg_number()) if want_ack else ""
        if self.ascii_messages:
            text = aprs.plain_ascii(text)
        msg = OutgoingMessage(msg_id or f"noack-{time.time():.0f}", to, aprs.clean_text(text, aprs.MAX_MESSAGE_TEXT), time.time(), via=via,
                              path=path)
        if not want_ack:
            await self.send_info(aprs.message(to, msg.text, None), **VIA[via], path=path)
            msg.tries, msg.state = 1, "sent"
        elif self._in_flight(msg):
            self._queue(msg)
        else:
            await self._first_try(msg)
            msg.tries = 1
            self._keep_outgoing(msg)
            self._begin(msg)
        self._on_update()
        return msg

    def _in_flight(self, msg: OutgoingMessage) -> bool:
        """Another message to the same station was sent and waits for its ack (or is just being sent)."""
        return msg.to.upper() in self._starting or any(m is not msg and not m.queued for m in self.pending(msg.to))

    def _queue(self, msg: OutgoingMessage) -> None:
        """Sent once the messages to this station before it are settled (see _next)."""
        msg.state, msg.queued, msg.digipeated_by, msg.blocked = "pending", True, "", ""
        msg.tries, msg.attempt, msg.next_at, msg.round = 0, 0, None, msg.round + 1
        msg.listening, msg.heard, msg.heard_tries = False, False, 0
        msg.delays = tuple(self.retry_delays or RETRY_DELAYS)
        self._keep_outgoing(msg)

    async def _first_try(self, msg: OutgoingMessage) -> None:
        """Send it now; others to the same station are queued meanwhile. Refused: raises, and the next one goes."""
        to = msg.to.upper()
        self._starting.add(to)
        try:
            await self.send_info(self._message_info(msg), **VIA[msg.via], path=msg.path)
        except BaseException:
            self._starting.discard(to)
            self._next(to)
            raise
        self._starting.discard(to)

    def listen_again(self, msg: OutgoingMessage, seconds: float) -> None:
        """A message given up before (the app was closed, or retrying on heard was off): once more when its station is
        heard within this time; several to one station one after another, as ever."""
        now = time.monotonic()
        msg.state, msg.blocked, msg.heard, msg.expired = "pending", "", False, False
        msg.delays = tuple(self.retry_delays or RETRY_DELAYS)
        msg.attempt, msg.next_at, msg.round = msg.attempts, now, msg.round + 1
        msg.listening, msg.listen_from, msg.listen_until = True, now, now + seconds
        msg.queued = self._in_flight(msg)
        self._keep_outgoing(msg)
        if not msg.queued:
            self._spawn(self._retry(msg, msg.round))

    def _next(self, to: str, there: bool = False) -> None:
        """The oldest queued message to this station goes, unless one before it still waits for its ack. `there`: the
        station has just answered, so one that waited to hear it need not wait."""
        waiting = self.pending(to)
        if not waiting or to.upper() in self._starting or any(not m.queued for m in waiting):
            return
        msg = waiting[0]
        msg.queued, msg.next_at, msg.round = False, time.monotonic(), msg.round + 1
        msg.heard = there and msg.listening and msg.next_at < msg.listen_until
        self._spawn(self._retry(msg, msg.round))

    def _message_info(self, msg: OutgoingMessage) -> str:
        """The packet of one of our messages as it goes now: "{MM}AA", AA the latest number that station sent us
        (APRS 1.2 ch. 14: attached at the instant of transmission, so it may change between retries)."""
        return aprs.message(msg.to, msg.text, aprs.line_number(msg.msg_id, self.reply_acks.get(msg.to.upper(), "")))

    def _keep_outgoing(self, msg: OutgoingMessage) -> None:
        self.outgoing[msg.msg_id] = msg
        self.outgoing.move_to_end(msg.msg_id)
        while len(self.outgoing) > 50:  # the oldest goes, one still waiting only when all are
            del self.outgoing[next((i for i, m in self.outgoing.items() if m.state != "pending"), next(iter(self.outgoing)))]

    async def resend(self, msg_id: str, to: str, text: str, via: str = "both") -> OutgoingMessage:
        """Re-TX one of our messages with its own number (a station that has it already only acknowledges it
        again) and start its tries over, as if it had not been sent yet: now, then the whole schedule. One still
        waiting for its ack too. Known still (sent in this run) or not (after a restart: as it was saved). While
        another message to that station waits for its ack, it is queued."""
        if via not in VIA:
            via = "both"
        msg = self.outgoing.get(str(msg_id))
        if msg is None or msg.to.upper() != to.upper():
            msg = OutgoingMessage(str(msg_id), str(Address.parse(to)), text, time.time(), via=via)
        if self._in_flight(msg):
            if not (msg.state == "pending" and msg.queued):  # else it keeps its place
                self._queue(msg)
            self._on_update()
            return msg
        before = msg.state
        await self._first_try(msg)  # refused: all stays as it was
        self._keep_outgoing(msg)
        if msg.state in (before, "failed"):  # not acknowledged or cancelled while this copy waited for its turn
            msg.state, msg.digipeated_by, msg.tries = "pending", "", 1
            self._begin(msg)
        self._next(msg.to)  # it was settled meanwhile
        self._on_update()
        return msg

    def undelivered(self, to: str, now: float) -> list[OutgoingMessage]:
        """Our messages to this station it has not acknowledged, oldest first: still repeated, or given up lately."""
        to = to.strip().upper()
        return [m for m in self.outgoing.values() if m.to.upper() == to and m.state in ("pending", "failed")
                and now - m.created <= queries.MESSAGE_AGE_SECONDS]

    async def send_copy(self, msg: OutgoingMessage, via: str) -> None:
        """One more copy of our message, asked for by the station it is for (?APRSM): with its own number, so that its
        ack counts; the retries go on (or stay stopped) as they were."""
        await self.send_info(self._message_info(msg), **VIA[via], path=msg.path if via == "radio" else None)
        msg.tries += 1
        if self.on_later_try:  # when it last went out: aprs.fi's copy may be from now
            self.on_later_try(msg)
        self._on_update()

    def cancel(self, msg_id: str) -> bool:
        """Stop repeating one of our messages (nothing more is sent; an ack that still comes is noted). True when
        it was still waiting for its ack."""
        msg = self.outgoing.get(str(msg_id))
        if not msg or msg.state != "pending":
            return False
        msg.state = "cancelled"
        self._settled(msg)
        self._on_update()
        return True

    def pending(self, to: str) -> list[OutgoingMessage]:
        """Our messages to this station still repeated, waiting for an ack."""
        to = to.strip().upper()
        return [m for m in self.outgoing.values() if m.to.upper() == to and m.state == "pending"]

    def cancel_pending(self, to: str) -> int:
        """Stop repeating all our messages to this station; how many."""
        waiting = self.pending(to)
        for msg in waiting:  # all of them first, so that no queued one goes
            msg.state = "cancelled"
        for msg in waiting:
            self._settled(msg)
        if waiting:
            self._on_update()
        return len(waiting)

    def _begin(self, msg: OutgoingMessage) -> None:
        """The first try is out: the waits for the others start."""
        msg.delays = tuple(self.retry_delays or RETRY_DELAYS)
        msg.blocked = ""
        msg.listening, msg.heard, msg.heard_tries = False, False, 0
        msg.attempt, msg.next_at, msg.round = 1, time.monotonic() + msg.delays[0], msg.round + 1
        self._spawn(self._retry(msg, msg.round))

    def carry_on(self, old: "Station") -> None:
        """Our messages of the station before new settings: known still, and those waiting for their ack repeated
        on as they were."""
        self.outgoing, self.reply_acks = old.outgoing, old.reply_acks
        for msg in self.outgoing.values():
            if msg.state == "pending" and not msg.queued:
                msg.round += 1
                self._spawn(self._retry(msg, msg.round))
        for msg in list(self.outgoing.values()):
            self._next(msg.to)

    def give_up(self) -> None:
        """Nothing repeats our waiting messages any more (another callsign, another mode): not acknowledged."""
        waiting = [m for m in self.outgoing.values() if m.state == "pending"]
        for msg in waiting:  # all of them first, so that no queued one goes
            msg.state = "failed"
        for msg in waiting:
            self._fail(msg)

    def _fail(self, msg: OutgoingMessage) -> None:
        msg.state = "failed"
        if self.on_failed:
            self.on_failed(msg)
        self._settled(msg)

    def _settled(self, msg: OutgoingMessage) -> None:
        """No longer waiting, whatever the reason: the next message to that station goes."""
        if self.on_settled:
            self.on_settled(msg)
        self._next(msg.to, there=msg.state in ("acked", "rejected"))

    def set_via(self, msg: OutgoingMessage, via: str) -> None:
        """Another way for one of our messages, from its next try on; one on hold goes at once if it can that way."""
        if via not in VIA:
            raise ValueError(f"via must be one of {', '.join(VIA)}")
        msg.via = via
        if msg.state == "pending" and msg.blocked:
            msg.round += 1
            self._spawn(self._retry(msg, msg.round))
        self._on_update()

    async def _retry(self, msg: OutgoingMessage, round_: int) -> None:
        """The rest of its schedule, from where it is; after the last try one more wait, as long as the one before, and
        then, if wanted, once more whenever the station is heard.
        A try that cannot go out is not counted: all holds until it can, then it goes."""
        while True:
            await asyncio.sleep(max(0.0, (msg.next_at or 0) - time.monotonic()))
            if msg.state != "pending" or msg.round != round_:  # settled, or started over: the newer loop decides
                return
            if msg.heard and msg.blocked and time.monotonic() >= msg.listen_until:  # on hold too long
                msg.expired = True
                break
            if msg.attempt >= msg.attempts and not msg.heard:
                if await self._until_heard(msg, round_):
                    continue
                if msg.state != "pending" or msg.round != round_:
                    return
                break
            try:
                await self.send_info(self._message_info(msg), **VIA[msg.via], path=msg.path)
            except (TransmitRefused, ConnectionError) as err:
                if not (msg.via == "both" and self.is_ready()):  # else the internet has it, only the radio not
                    if msg.state != "pending" or msg.round != round_:
                        return
                    _LOGGER.debug("Message %s on hold: %s", msg.msg_id, err)
                    msg.blocked = getattr(err, "code", "no_tnc")
                    self._on_update()
                    await self._hold(msg, round_)
                    continue
            if msg.round != round_:
                return
            msg.blocked = ""
            first = not msg.tries
            msg.tries += 1
            if self.on_later_try:
                self.on_later_try(msg)
            now = time.monotonic()
            if msg.heard and first:  # never sent before: now its regular tries
                msg.heard, msg.listening, msg.attempt = False, False, 1
                msg.next_at = now + msg.delays[0]
            elif msg.heard:
                msg.heard, msg.heard_tries = False, msg.heard_tries + 1
                msg.listen_from = now + msg.delays[-1] * 2 ** (msg.heard_tries - 1)
                msg.listen_until = max(msg.listen_until, now + msg.delays[-1])  # time for its ack
                msg.next_at = now
            else:
                msg.attempt += 1
                msg.next_at = now + msg.delays[min(msg.attempt, len(msg.delays)) - 1]
            self._on_update()
        self._fail(msg)
        self._on_update()

    async def _until_heard(self, msg: OutgoingMessage, round_: int) -> bool:
        """All its tries are used up: wait until the station is heard (APRS 1.2 "message on heard"). True: it was, one
        more try is due; False: not wanted, too long ago, or settled or started over meanwhile."""
        now = time.monotonic()
        if self.retry_heard_seconds and not msg.listening:
            msg.listening, msg.listen_from, msg.listen_until = True, now, now + self.retry_heard_seconds
            self._on_update()
        msg.blocked = ""
        while msg.state == "pending" and msg.round == round_:
            if msg.heard:
                return True
            if not self.retry_heard_seconds:
                return False
            if time.monotonic() >= msg.listen_until:
                msg.expired = True
                return False
            await asyncio.sleep(HOLD_CHECK_SECONDS)
        return False

    async def _hold(self, msg: OutgoingMessage, round_: int) -> None:
        """Until nothing is in the way of this message any more (or it is settled, or started over)."""
        if not self.why_blocked(msg.via):
            await asyncio.sleep(HOLD_AGAIN_SECONDS)
            return
        while msg.state == "pending" and msg.round == round_ and (why := self.why_blocked(msg.via)):
            if msg.heard and time.monotonic() >= msg.listen_until:
                return
            if why != msg.blocked:
                msg.blocked = why
                self._on_update()
            await asyncio.sleep(HOLD_CHECK_SECONDS)

    def why_blocked(self, via: str) -> str:
        """What is in the way of a message going this way now (see OutgoingMessage.blocked); empty: nothing."""
        radio = "tx_off" if not self.tx_enabled else "limit" if self._limit_reached(time.monotonic()) \
            else "" if self.tnc_ready() else "no_tnc"
        net = "" if self.is_ready() else "no_is"
        if via == "both":  # one of them is enough
            return radio and net and radio
        return radio if via == "radio" else net

    async def send_position(self, lat: float, lon: float, comment: str | None = None,
                            rf: bool = True, to_is: bool = True, ambiguity: int = 0) -> None:
        await self.send_info(aprs.position(lat, lon, self.config.symbol, self.config.comment if comment is None else comment,
                                           ambiguity=ambiguity), rf=rf, to_is=to_is)

    async def send_status(self, text: str) -> None:
        await self.send_info(aprs.status(text))

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


TRACK_MAX_KMH = 400  # faster than this between two positions: not one moving station
TRACK_SLACK_KM = 2  # GPS jitter and rounding allowed on top


def _copy_key(packet: dict[str, Any]) -> tuple:
    """What two copies of one packet share, whichever iGates they came through: the kind of packet and
    the position (an iGate may add to the comment, not move the station)."""
    lat, lon = packet.get("latitude"), packet.get("longitude")
    return (packet.get("format"), None if lat is None else round(float(lat), 5),
            None if lon is None else round(float(lon), 5))


def _impossible(last: list, now: float, lat: float, lon: float) -> bool:
    dlat = math.radians(lat - last[1])
    dlon = math.radians(lon - last[2]) * math.cos(math.radians((lat + last[1]) / 2))
    km = 6371.0 * math.hypot(dlat, dlon)
    return km > TRACK_SLACK_KM + TRACK_MAX_KMH * max(0.0, now - last[0]) / 3600


def _track(entry: dict[str, Any], now: float, lat: float, lon: float, points: int = TRACK_POINTS) -> None:
    """Add a position to the station's last day, when it moved; older points drop out. Over `points`, the
    ones that add least to its shape go, down to three quarters (so not with every new point); the newest
    quarter stays whole: the whole day keeps its way, the last minutes all of it."""
    track = entry.setdefault("track", [])
    if track and _impossible(track[-1], now, lat, lon):
        track.clear()  # a jump no vehicle makes (a wrong position, a shared callsign): start again here
    if track and abs(track[-1][1] - lat) < TRACK_MIN_MOVE_DEG and abs(track[-1][2] - lon) < TRACK_MIN_MOVE_DEG:
        track[-1][0] = now  # still there: just when it was last seen there
    else:
        track.append([now, lat, lon])
    while track and now - track[0][0] > TRACK_SECONDS:
        track.pop(0)
    if len(track) > points:
        _thin(track, points * 3 // 4, points // 4)


def _thin(track: list, target: int, keep_recent: int) -> None:
    """Drop points until `target` are left, each time the one nearest to the line between its neighbours:
    a straight road loses its points, a turn keeps them, and so does the far end of a way out and back
    the same road (its neighbours lie on each other, so a triangle's area would call it flat). The first
    point and the newest `keep_recent` stay. Halving the older part blindly instead, again and again on a
    long drive, left a few points of the morning and so a straight line across the map."""
    if len(track) <= target:
        return
    lat0 = math.radians(sum(p[1] for p in track) / len(track))
    kx, ky = 111_320.0 * math.cos(lat0), 110_540.0  # metres per degree here, east and north

    def off(i: int) -> float:  # how far the point lies from the way straight from its neighbour to the next
        (ay, ax), (by, bx), (cy, cx) = (track[k][1:3] for k in (i - 1, i, i + 1))  # saved points may carry more
        dx, dy, px, py = (cx - ax) * kx, (cy - ay) * ky, (bx - ax) * kx, (by - ay) * ky
        length = dx * dx + dy * dy
        u = 0.0 if not length else min(1.0, max(0.0, (px * dx + py * dy) / length))
        return math.hypot(px - u * dx, py - u * dy)

    last = len(track) - max(1, keep_recent)  # points from here on stay
    offs = [off(i) for i in range(1, last)]  # offs[j] is the point track[j + 1]'s
    while len(track) > target and offs:
        j = min(range(len(offs)), key=offs.__getitem__)
        del track[j + 1]
        del offs[j]
        last -= 1
        for i in (j, j + 1):  # the neighbours now lie between other points
            if 1 <= i < last:
                offs[i - 1] = off(i)
