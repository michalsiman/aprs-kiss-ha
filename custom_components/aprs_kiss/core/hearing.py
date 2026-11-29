"""Who hears us: our own packets sent by radio, and who passed them on.

  by radio:     our packet comes back with digipeaters marked in its path (OK0XY-1*,WIDE2-1): they repeated it
  over APRS-IS: our packet comes from the internet with the iGate that took it from the air (…,qAR,OK1KPL-10)

A packet is matched to what we sent by its information field (digipeaters and iGates do not change it).
Only what we sent by radio counts: one sent over the internet ourselves comes back from nobody.
"""

from __future__ import annotations

import re
import time
from collections import deque
from typing import Any

KEEP = 50  # our packets remembered
MATCH_SECONDS = 1800  # a copy heard later than this is not matched to the packet any more
# names a digipeater answers to without being itself: the path keeps them, the digipeater's call is not there
_GENERIC = re.compile(r"^(WIDE|TRACE|RELAY|ECHO|GATE|TEMP|HOP|RFONLY|NOGATE|TCPIP|TCPXX)\d?(-\d{1,2})?$")
# APRS-IS q constructs that name the iGate after them: qAR (heard by radio), qAo / qAO (gated by a client)
_Q_IGATE = ("qAR", "qAo", "qAO", "qAr")


def digipeaters(path: list[str]) -> list[str]:
    """The digipeaters that repeated a frame, in order: the path entries marked used ('*'), not the generic
    aliases (WIDE1, WIDE2-1…); when only an alias is marked (a digipeater that does not insert its call), the
    alias in brackets, so it still shows that a digipeater was heard."""
    marked = max((i for i, p in enumerate(path) if p.endswith("*")), default=-1)  # TNC2 may mark only the last
    if marked < 0:
        return []
    calls = [p.rstrip("*") for p in path[:marked + 1]]
    named = [c for c in calls if not _GENERIC.match(c.upper())]
    if named:
        return named
    return [f"({calls[-1].split('-')[0]})"] if calls else []


def igate(path: list[str]) -> str | None:
    """The iGate that put a packet on APRS-IS: the call after qAR / qAo in its path."""
    for i, p in enumerate(path[:-1]):
        if p in _Q_IGATE:
            return path[i + 1].rstrip("*")
    return None


class Hearing:
    def __init__(self) -> None:
        self.sent: deque[dict[str, Any]] = deque(maxlen=KEEP)

    def sent_packet(self, info: str, now: float | None = None) -> None:
        self.sent.append({"time": time.time() if now is None else now, "info": info, "digis": {}, "igates": {}})

    def _match(self, info: str, now: float) -> dict[str, Any] | None:
        for entry in reversed(self.sent):
            if entry["info"] == info and now - entry["time"] <= MATCH_SECONDS:
                return entry
        return None

    def heard_by_radio(self, info: str, path: list[str], now: float | None = None) -> list[str]:
        """Our packet back from the air; the digipeaters noted (and returned)."""
        now = time.time() if now is None else now
        entry = self._match(info, now)
        calls = digipeaters(path)
        if entry is not None:
            for c in calls:
                entry["digis"][c] = entry["digis"].get(c, 0) + 1
        return calls if entry is not None else []

    def heard_on_internet(self, info: str, path: list[str], now: float | None = None) -> str | None:
        """Our packet from APRS-IS; the iGate noted (and returned)."""
        now = time.time() if now is None else now
        entry = self._match(info, now)
        gate = igate(path)
        if entry is None or not gate:
            return None
        entry["igates"][gate] = entry["igates"].get(gate, 0) + 1
        return gate

    def summary(self, seconds: float = 3600, now: float | None = None) -> dict[str, Any]:
        """The last `seconds`: how many of ours went out and how many were heard, and per digipeater and iGate
        how many of ours it passed on and when last: {"sent", "heard", "digis": {call: {"count", "last"}},
        "igates": {…}}."""
        now = time.time() if now is None else now
        recent = [e for e in self.sent if now - e["time"] <= seconds]
        out: dict[str, Any] = {"sent": len(recent), "heard": sum(1 for e in recent if e["digis"] or e["igates"]),
                               "digis": {}, "igates": {}}
        for e in recent:
            for kind in ("digis", "igates"):
                for call in e[kind]:
                    d = out[kind].setdefault(call, {"count": 0, "last": 0.0})
                    d["count"] += 1
                    d["last"] = max(d["last"], e["time"])
        return out
