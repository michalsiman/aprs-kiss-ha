"""Alerts about chosen stations (the callsigns highlighted on the map, Settings › Station):
- on the air: heard after an hour or more of silence (or for the first time),
- near: within N km of us (again only after it was half as far again away),
- direct: heard by radio without a digipeater (again only after an hour without that),
- silent: not heard for N minutes after it was heard in this run (and "back" when it is heard again).

And any station that sends a Mic-E EMERGENCY (Emergencies): kept until the operator acknowledges it, so it is
never missed – on the app's screen, in the web and through the API (an e-paper display).
"""

from __future__ import annotations

import math
from typing import Any

from .queries import heard_directly

QUIET_SECONDS = 3600
NEAR_KM = (0, 1, 2, 5, 10, 20, 50)  # 0: off
NEAR_AGAIN = 1.5  # away this many times the distance before "near" can come again
SILENT_MINUTES = (0, 10, 15, 30, 60, 120)  # 0: off


def calls(text: str) -> set[str]:
    return {c.strip().upper() for c in (text or "").replace(" ", ",").split(",") if c.strip()}


def watched(call: str, chosen: set[str]) -> bool:
    """A callsign without an SSID stands for all of its SSIDs."""
    call = call.upper()
    return call in chosen or call.split("-")[0] in chosen


class Watch:
    def __init__(self) -> None:
        self.near: set[str] = set()
        self.direct_at: dict[str, float] = {}
        self.silent: dict[str, float] = {}  # told as silent: callsign → when it was last heard

    def heard_again(self, call: str, now: float) -> dict[str, Any] | None:
        """A watched station heard: "back" when it was told as silent (how long it was quiet)."""
        last = self.silent.pop(call.upper(), None)
        return {"kind": "back", "minutes": round((now - last) / 60)} if last is not None else None

    def check_silent(self, entries: list[dict[str, Any]], now: float, minutes: int) -> list[dict[str, Any]]:
        """The watched stations (entries) not heard for `minutes`, each told once: [{"call", "kind", "minutes"}].
        Only those heard by radio or over the internet; an object has no one to go silent."""
        out: list[dict[str, Any]] = []
        if not minutes:
            return out
        for e in entries:
            call, last = e["call"].upper(), e.get("last_heard")
            if e.get("object_of") or not last or call in self.silent or now - last < minutes * 60:
                continue
            self.silent[call] = last
            out.append({"call": e["call"], "kind": "silent", "minutes": round((now - last) / 60)})
        return out

    def check(self, entry: dict[str, Any], via: str, previous: float | None, now: float,
              here: tuple[float, float] | None, *, on_air: bool, near_km: int, direct: bool) -> list[dict[str, Any]]:
        """What is worth telling about this station's packet just heard: [{"kind", "km"?}]."""
        call = entry["call"].upper()
        out: list[dict[str, Any]] = []
        if on_air and (not previous or now - previous >= QUIET_SECONDS):
            out.append({"kind": "on_air"})
        lat, lon = entry.get("latitude"), entry.get("longitude")
        if near_km and here and lat is not None and lon is not None:
            km = _km(here[0], here[1], lat, lon)
            if km <= near_km and call not in self.near:
                self.near.add(call)
                out.append({"kind": "near", "km": round(km, 1)})
            elif km > near_km * NEAR_AGAIN:
                self.near.discard(call)
        if direct and via == "rf" and heard_directly(entry):
            last = self.direct_at.get(call)
            if last is None or now - last >= QUIET_SECONDS:
                out.append({"kind": "direct"})
            self.direct_at[call] = now
        return out


class Emergencies:
    """Stations sending a Mic-E EMERGENCY ("000"): each kept from its first such packet until it sends another
    kind of position (it ended) – and until the operator acknowledges it, so that it is not missed."""

    def __init__(self) -> None:
        self.active: dict[str, dict[str, Any]] = {}

    def heard(self, entry: dict[str, Any], now: float) -> str:
        """A station heard: "new" (an EMERGENCY began), "ended", or "" (nothing new)."""
        call = entry["call"].upper()
        on = entry.get("mic_e") == "000" and not entry.get("object_of")
        known = self.active.get(call)
        if on:
            item = known or {"call": entry["call"], "since": now, "acked": False}
            item.update(last=now, latitude=entry.get("latitude"), longitude=entry.get("longitude"))
            self.active[call] = item
            return "" if known else "new"
        track = entry.get("track") or []
        if known and track and track[-1][0] == entry.get("last_heard"):  # a position of another kind: it ended
            del self.active[call]
            return "ended"
        return ""

    def acknowledge(self, call: str | None = None) -> int:
        """The operator saw it (one callsign, or all): how many were acknowledged now."""
        n = 0
        for key, item in self.active.items():
            if (call is None or key == call.upper()) and not item["acked"]:
                item["acked"] = True
                n += 1
        return n

    def waiting(self) -> list[dict[str, Any]]:
        """Not acknowledged yet, the newest first."""
        return sorted((dict(i) for i in self.active.values() if not i["acked"]), key=lambda i: -i["since"])

    def all(self) -> list[dict[str, Any]]:
        return sorted((dict(i) for i in self.active.values()), key=lambda i: -i["since"])


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))
