"""Radio paths for the map: stations heard directly, what each digipeater covers, and a packet's way through them.

All from the stations heard by radio: their last path ("N0DIG-1*,WIDE2-1") and positions. A digipeater that marks
only its alias ("WIDE1*") cannot be told apart and is left out.
"""

from __future__ import annotations

import re
from typing import Any

MAX_AGE = 3600  # seconds: only stations heard by radio this recently count
_ALIAS = re.compile(r"^(WIDE\d?|RELAY|TRACE\d?|TEMP\d?|NCA\d?|ECHO|GATE|RFONLY|NOGATE|TCPIP|TCPXX|Q[A-Z]{2})(-\d+)?$")


def _call(hop: str) -> str:
    return hop.rstrip("*").upper()


def digis(path: list[str] | None) -> list[str]:
    """The digipeaters (by callsign) that repeated the packet, in order; aliases and gateway marks left out."""
    out = []
    for hop in path or ():
        if hop.endswith("*") and not _ALIAS.match(_call(hop)):
            out.append(_call(hop))
    return out


def _pos(entry: dict[str, Any] | None) -> tuple[float, float] | None:
    if entry and entry.get("latitude") is not None and entry.get("longitude") is not None:
        return float(entry["latitude"]), float(entry["longitude"])
    return None


def _by_radio(entry: dict[str, Any], now: float, max_age: float) -> bool:
    return now - (entry.get("last_rf") or 0) <= max_age and not entry.get("gated_by") and not entry.get("object_of")


def direct(heard: dict[str, dict[str, Any]], now: float, max_age: float = MAX_AGE) -> list[tuple[str, tuple[float, float]]]:
    """Stations our radio heard straight, with no digipeater on the way: (call, position)."""
    out = []
    for call, e in heard.items():
        pos = _pos(e)
        if pos and _by_radio(e, now, max_age) and not any(h.endswith("*") for h in e.get("path") or ()):
            out.append((call, pos))
    return out


def coverage(heard: dict[str, dict[str, Any]], now: float, max_age: float = MAX_AGE
             ) -> dict[str, tuple[tuple[float, float], list[tuple[float, float]]]]:
    """For each digipeater with a known position: (its position, the stations it was the first to repeat)."""
    out: dict[str, tuple[tuple[float, float], list[tuple[float, float]]]] = {}
    for e in heard.values():
        pos = _pos(e)
        if not pos or not _by_radio(e, now, max_age):
            continue
        hops = digis(e.get("path"))
        if not hops:
            continue
        first = hops[0]
        where = _pos(heard.get(first)) or _pos(heard.get(first.split("-")[0]))
        if where is None or where == pos:
            continue
        out.setdefault(first, (where, []))[1].append(pos)
    return out


def route(source: tuple[float, float], path: list[str] | None, heard: dict[str, dict[str, Any]],
          me: tuple[float, float] | None) -> list[tuple[float, float]]:
    """A packet's way: from its sender through the digipeaters whose position is known to us."""
    points = [source]
    for call in digis(path):
        where = _pos(heard.get(call))
        if where and where != points[-1]:
            points.append(where)
    if me and me != points[-1]:
        points.append(me)
    return points
