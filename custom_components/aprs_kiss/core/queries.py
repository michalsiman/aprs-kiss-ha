"""APRS queries (APRS 1.2 ch. 15): asking stations around, or one station, for what they know.

General queries go out as a packet of their own, heard by every station around (by radio):
  ?APRS?   – every station answers with its position and its status
  ?IGATE?  – iGates answer with "<IGATE,MSG_CNT=n,LOC_CNT=n" (messages gated to radio, local stations)
  ?WX?     – weather stations (we are none: not answered)
A general query may carry a footprint, "?APRS? lat,lon,radius" (radius in miles): only those inside answer.

Directed queries go as a message to one station:
  ?APRSP  – its position          ?APRSS – its status
  ?APRSD  – the stations it hears directly ("Directs= CALL CALL …")
  ?APRST, ?PING? – the route the query took to it (a message back)
  ?APRSO  – its objects           ?APRSM – messages it has waiting for the asker
  ?APRSH CALL – whether it heard CALL (the callsign padded to nine characters; the spec's example has no space
             before it, both are understood): "CALL HEARD: 1 3 . . . . . .", by radio in each of the last 8 hours
  ?APRSV – the program and its version (not in APRS 1.2, but asked by many: answered with a message)
?WX? is answered only by a weather station: ours is an object carrying a WXNOW.TXT file (objects.py).
Queries (and the answers) go once, without a message number: nobody acknowledges them.

With nothing to say (no objects, no messages, not heard) nothing goes out: "need not respond" (ch. 15).

Answers are limited: one per kind and asker in a few minutes, and only so many packets in ten minutes altogether
(objects and messages are a packet each), so a query can never make us talk much.
"""

from __future__ import annotations

import math
import re
from typing import Any

GENERAL = ("?APRS?", "?IGATE?", "?WX?")
DIRECTED = {"?APRSP": "position", "?APRSS": "status", "?APRSD": "direct", "?APRST": "trace", "?PING?": "trace",
            "?APRSV": "version", "?APRSO": "objects", "?APRSM": "messages"}
# what the app can ask one station, in the order of its menu
ASK = ("?APRSP", "?APRSS", "?APRSD")
# the directed queries of APRS 1.2 ch. 15, as (query, text key), in the order of the "All queries" dialog;
# "?APRSH <call>" (did it hear that station?) takes a callsign: heard_call(). ?PING? is the same as ?APRST.
STANDARD = (
    ("?APRSP", "q_p"), ("?APRSS", "q_s"), ("?APRSD", "q_d"), ("?APRST", "q_t"), ("?APRSO", "q_o"),
    ("?APRSM", "q_m"),
)
HEARD_CALL = "?APRSH"
# those not in the menu (ASK): the "Additional queries" dialog, with HEARD_CALL below them
EXTRA = tuple((q, key) for q, key in STANDARD if q not in ASK)
# every query of the spec a message of ours may start with: sent once, without a message number (no ack asked)
QUERY_WORDS = frozenset([q for q, _key in STANDARD] + list(DIRECTED) + list(GENERAL) + [HEARD_CALL])


def is_query(text: str) -> bool:
    """A message text that is a query ("?APRSP", "?APRSH N0CALL"): it goes once, with no message number."""
    words = (text or "").strip().upper().split(" ", 1)
    return bool(words[0]) and (words[0] in QUERY_WORDS or asked_call(text) is not None)


_ASKED = re.compile(r"^\?APRSH(?: +([A-Z0-9-]{1,9})|(?=\S*\d)([A-Z0-9-]{3,9}))$")  # without a space: a callsign, no word


def asked_call(text: str) -> str | None:
    """The callsign a "?APRSH" asks about ("?APRSHN0CALL", as in the spec, or "?APRSH N0CALL"), or None."""
    m = _ASKED.match((text or "").strip().upper())
    return (m.group(1) or m.group(2)) if m else None


def heard_call(call: str) -> str:
    """The query "did it hear this station?": "?APRSH N0CALL-9" (the callsign in capitals; padded to nine
    characters when the packet is built, see padded())."""
    return f"{HEARD_CALL} {call.strip().upper()}"


def padded(text: str) -> str:
    """A message text as it goes into the packet: "?APRSH CALL" with the callsign padded to nine characters by
    spaces (APRS 1.2 ch. 15); anything else as it is."""
    m = re.match(r"^\?APRSH (\S{1,9})$", text)
    return f"{HEARD_CALL} {m.group(1):<9}" if m else text


PER_ASKER_SECONDS = 300  # the same question from the same station: answered once in this time
MAX_ANSWERS = 6  # answers in ten minutes, altogether
GENERAL_SECONDS = 300  # a general query of ours: once in this time
DIRECT_SECONDS = 30 * 60  # "heard directly": in this time
DIRECTS_MAX = 67  # a message's text
MAX_PACKETS = 4  # objects or messages in one answer
PACKET_GAP_SECONDS = 3  # between them: room for others on the channel
MESSAGE_AGE_SECONDS = 24 * 3600  # an older message of ours that never got there: no longer news
HEARD_HOURS = 8  # ?APRSH

_FOOTPRINT = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*$")


def general(text: str) -> tuple[str, tuple[float, float, float] | None] | None:
    """A general query packet's info: ("?APRS?", (lat, lon, radius_km) or None), or None for no query."""
    text = (text or "").strip()
    for q in GENERAL:
        if text.upper().startswith(q):
            rest = text[len(q):]
            m = _FOOTPRINT.match(rest)
            footprint = (float(m.group(1)), float(m.group(2)), float(m.group(3)) * 1.609344) if m else None
            return q, footprint
    return None


def directed(text: str) -> str | None:
    """A message's text as a directed query: "position", "status", "direct", "trace", "version", "objects",
    "messages", "heard" (with a callsign: asked_call()), or None."""
    if asked_call(text):
        return "heard"
    word = (text or "").strip().upper().split(" ", 1)[0]
    for q, kind in DIRECTED.items():
        if word == q or (q != "?PING?" and word == q + "?"):
            return kind
    return None


def inside(footprint: tuple[float, float, float] | None, here: tuple[float, float] | None) -> bool:
    """Whether we are inside a query's footprint (no footprint: everyone; our position unknown: no)."""
    if footprint is None:
        return True
    if here is None:
        return False
    lat, lon, radius_km = footprint
    return _km(lat, lon, *here) <= radius_km


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def heard_directly(entry: dict[str, Any]) -> bool:
    """The station's last packet by radio came without a digipeater (none of its path marked used)."""
    if not entry.get("last_rf") or entry.get("gated_by") or entry.get("object_of"):
        return False
    return not any(str(p).endswith("*") for p in entry.get("path") or ())


def directs(heard: dict[str, dict[str, Any]], now: float) -> str:
    """The answer to ?APRSD: the stations heard directly lately, the latest first, as many as fit."""
    calls = [e["call"] for e in sorted(heard.values(), key=lambda e: e.get("last_rf") or 0, reverse=True)
             if heard_directly(e) and now - (e.get("last_rf") or 0) <= DIRECT_SECONDS]
    text = "Directs="
    for call in calls:
        if len(text) + 1 + len(call) > DIRECTS_MAX:
            break
        text += " " + call
    return text


def note_heard(entry: dict[str, Any], now: float) -> None:
    """One packet of this station's own transmission: counted in its hour, kept as long as ?APRSH looks back."""
    hour = int(now // 3600)
    hours = [h for h in entry.get("rf_hours") or () if 0 <= hour - h[0] < HEARD_HOURS]
    if hours and hours[-1][0] == hour:
        hours[-1] = [hour, hours[-1][1] + 1]
    else:
        hours.append([hour, 1])
    entry["rf_hours"] = hours


def heard_answer(call: str, entry: dict[str, Any] | None, now: float) -> str | None:
    """The answer to ?APRSH, "N0CALL HEARD: 1 3 2 . . 4 5 6": packets heard by radio in each of the last 8 hours
    of the clock, this one first (the spec does not say which end is now); None: not heard."""
    hour = int(now // 3600)
    counts = {hour - h: n for h, n in (entry or {}).get("rf_hours") or ()}
    row = [counts.get(ago, 0) for ago in range(HEARD_HOURS)]
    return f"{call} HEARD: " + " ".join(str(n) if n else "." for n in row) if any(row) else None


def version(label: str) -> str:
    """The answer to ?APRSV: the program and its version."""
    return f"APRS & Packet {label} (aprs-kiss)"


def trace(sender: str, to: str, path: list[str]) -> str:
    """The answer to ?APRST / ?PING? when the packet's own header is not known: "N0CALL>APRS,DIGI1*,DIGI2*"."""
    return (f"{sender}>{to}" + "".join(f",{p}" for p in path if p))[:67]


def igate(messages_gated: int, local_stations: int) -> str:
    """The answer of an iGate to ?IGATE?."""
    return f"<IGATE,MSG_CNT={messages_gated},LOC_CNT={local_stations}"


class Limiter:
    """Answers to queries: one per (asker, kind) in PER_ASKER_SECONDS, MAX_ANSWERS in ten minutes."""

    def __init__(self) -> None:
        self.asked: dict[tuple[str, str], float] = {}
        self.sent: list[float] = []

    def allow(self, asker: str, kind: str, now: float) -> bool:
        self.sent = [t for t in self.sent if now - t < 600]
        self.asked = {k: t for k, t in self.asked.items() if now - t < PER_ASKER_SECONDS}
        key = (asker.upper(), kind)
        if key in self.asked or len(self.sent) >= MAX_ANSWERS:
            return False
        self.asked[key] = now
        self.sent.append(now)
        return True

    def more(self, now: float) -> bool:
        """Another packet of an answer already allowed: only while there is room in the ten minutes."""
        self.sent = [t for t in self.sent if now - t < 600]
        if len(self.sent) >= MAX_ANSWERS:
            return False
        self.sent.append(now)
        return True
