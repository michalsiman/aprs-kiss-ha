"""The last station heard (Settings › App: the box over the map, as a Kenwood radio shows it): which packet
counts, and the way it came.

A packet's path as the text writes it (APRS 1.2, TNC2 format): the digipeaters that already relayed it come
first, the last of them marked "*" (those before it relayed it too); the rest is the way still asked for. Over
APRS-IS a q construct follows ("qAR,IGATE": an iGate heard it by radio; qAC, qAS…: it came from the internet)."""

from __future__ import annotations

import re
from typing import Any

MODES = ("off", "rf", "all")  # Config.last_heard_box: none, heard by radio, by radio and over the internet
# Only stations and objects with a known position count (Engine._station_heard): ANSRVR and other services heard
# only by their messages or status would make an empty box.

# the way asked for, not a station: WIDE2-1, WIDE1*, TRACE3-3, RELAY, TEMP1-1, a state's NC2-2 …
_GENERIC = re.compile(r"(WIDE|TRACE|RELAY|TEMP|ECHO|GATE)\d?(-\d{1,2})?|[A-Z]{2}\d-\d|TCPIP|TCPXX|NOGATE|RFONLY")


def counts(mode: str, via: str) -> bool:
    """Whether a packet heard `via` ("rf"/"is") goes into the box."""
    return mode == "all" or (mode == "rf" and via == "rf")


def route(path: list[str] | tuple[str, ...] | None) -> tuple[list[str], str]:
    """The digipeaters that relayed a packet and the iGate that took it to the internet ("" if none or heard
    straight off the internet). ["N1CALL-1*", "WIDE2-1"] → (["N1CALL-1"], ""); ["N2CALL-1", "WIDE1*", "qAR",
    "N1CALL-10"] → (["N2CALL-1"], "N1CALL-10")."""
    path = [str(p).strip() for p in (path or []) if str(p).strip()]
    igate = ""
    for i, hop in enumerate(path):
        if hop.startswith("qA"):
            if hop.upper() in ("QAR", "QAO") and i + 1 < len(path):  # heard by an iGate's radio
                igate = path[i + 1].rstrip("*")
            path = path[:i]
            break
    used = max((i for i, hop in enumerate(path) if hop.endswith("*")), default=-1)
    digis = [hop.rstrip("*") for hop in path[:used + 1]]
    return [d for d in digis if not _GENERIC.fullmatch(d.upper())], igate


def snapshot(packet: dict[str, Any], call: str, via: str, now: float) -> dict[str, Any]:
    """What the box needs of the packet itself (the station's entry keeps the radio path over the internet's)."""
    digis, igate = route(packet.get("path"))
    return {"call": call, "via": via, "digis": digis, "igate": igate, "at": now}
