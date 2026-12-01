"""APRS queries (APRS 1.01 ch. 15): asking stations around, or one station, for what they know.

General queries go out as a packet of their own, heard by every station around (by radio):
  ?APRS?   – every station answers with its position (or status)
  ?IGATE?  – iGates answer with "<IGATE,MSG_CNT=n,LOC_CNT=n" (messages gated to radio, local stations)
  ?WX?     – weather stations (we are none: not answered)
A general query may carry a footprint, "?APRS? lat,lon,radius" (radius in miles): only those inside answer.

Directed queries go as a message to one station:
  ?APRSP  – its position          ?APRSS – its status
  ?APRSD  – the stations it hears directly ("Directs= CALL CALL …")
  ?APRST, ?PING? – the route the query took to it (a message back)

Answers are limited: one per kind and asker in a few minutes, and only so many in ten minutes altogether, so a
query can never make us talk much.
"""

from __future__ import annotations

import math
import re
from typing import Any

GENERAL = ("?APRS?", "?IGATE?", "?WX?")
DIRECTED = {"?APRSP": "position", "?APRSS": "status", "?APRSD": "direct", "?APRST": "trace", "?PING?": "trace"}
# what the app can ask one station, in the order of its menu
ASK = ("?APRSP", "?APRSS", "?APRSD", "?APRST")

PER_ASKER_SECONDS = 300  # the same question from the same station: answered once in this time
MAX_ANSWERS = 6  # answers in ten minutes, altogether
GENERAL_SECONDS = 300  # a general query of ours: once in this time
DIRECT_SECONDS = 30 * 60  # "heard directly": in this time
DIRECTS_MAX = 67  # a message's text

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
    """A message's text as a directed query: "position", "status", "direct", "trace", or None."""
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
