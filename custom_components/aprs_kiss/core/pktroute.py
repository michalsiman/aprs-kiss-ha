"""The way a station's last packet came to us: the station, the digipeaters that repeated it (each puts its own
callsign in the path, marked used: "OK0ABC-1*"), the iGate that took it to the internet or to our radio, and us.

From the station's last packet by radio when there is one (its path then is the radio one), else from APRS-IS
("…,qAR,IGATE": an iGate heard it by radio). Only stations whose position we know are on the map; the others
are still named.
"""

from __future__ import annotations

import re
from typing import Any

_GENERIC = re.compile(r"^(WIDE\d?|RELAY|TRACE\d?|TEMP\d?|TCPIP|TCPXX|NOGATE|RFONLY|NOHUB|GATE|ECHO|BEACON|"
                      r"Q[A-Z]{2}|DSTAR|LORA|WIRES|APRS)$", re.IGNORECASE)
_CALL = re.compile(r"^[A-Z0-9]{3,7}(-\d{1,2})?$")
_GATED = ("QAR", "QAO")  # an iGate heard it by radio (the next one in the path is the iGate)


def is_call(name: str) -> bool:
    """A real callsign in a path, not an alias (WIDE2, RELAY, qAR, TCPIP …)."""
    name = name.rstrip("*").strip().upper()
    base = name.split("-")[0]
    return bool(_CALL.match(name)) and not _GENERIC.match(base) and any(c.isdigit() for c in base) \
        and any(c.isalpha() for c in base)


def route(entry: dict[str, Any], heard: dict[str, dict[str, Any]], here: tuple[float, float] | None,
          me: str) -> list[dict[str, Any]]:
    """[{"call", "kind" ("station", "digi", "igate", "me"), "lat", "lon"}] from the station to us; lat/lon None
    where not known. Empty when the station's position is unknown or its packet never was on the air (sent
    straight to the internet)."""
    if entry.get("latitude") is None or entry.get("longitude") is None:
        return []
    hops = [{"call": entry["call"], "kind": "station", "lat": entry["latitude"], "lon": entry["longitude"]}]
    path = [str(p) for p in entry.get("path") or ()]

    def hop(call: str, kind: str) -> None:
        call = call.rstrip("*").upper()
        if call == me.upper():
            return
        place = heard.get(call) or {}
        hops.append({"call": call, "kind": kind, "lat": place.get("latitude"), "lon": place.get("longitude")})

    def end_at_me() -> None:
        hops.append({"call": me, "kind": "me", "lat": here[0] if here else None, "lon": here[1] if here else None})

    if entry.get("last_rf"):  # our radio heard it (or an iGate's relay of it)
        for p in path:
            if p.endswith("*") and is_call(p):
                hop(p, "digi")
        if entry.get("gated_by"):
            hop(entry["gated_by"], "igate")
        end_at_me()
        return hops
    # APRS-IS only: the digipeaters before the q-construct, then the iGate that heard it by radio
    upper = [p.upper() for p in path]
    q = next((i for i, p in enumerate(upper) if p.startswith("QA")), None)
    if q is None or upper[q] not in _GATED or q + 1 >= len(path):
        return []  # sent to the internet by the station itself (qAC, qAS, TCPIP): no way on the air to draw
    for p in path[:q]:
        if p.endswith("*") and is_call(p):
            hop(p, "digi")
    hop(path[q + 1], "igate")
    return hops
