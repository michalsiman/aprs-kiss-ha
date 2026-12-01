"""Alerts about chosen stations (the callsigns highlighted on the map, Settings › Station):
- on the air: heard after an hour or more of silence (or for the first time),
- near: within N km of us (again only after it was half as far again away),
- direct: heard by radio without a digipeater (again only after an hour without that).
"""

from __future__ import annotations

import math
from typing import Any

from .queries import heard_directly

QUIET_SECONDS = 3600
NEAR_KM = (0, 1, 2, 5, 10, 20, 50)  # 0: off
NEAR_AGAIN = 1.5  # away this many times the distance before "near" can come again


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


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))
