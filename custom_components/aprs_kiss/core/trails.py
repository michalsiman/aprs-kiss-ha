"""Station trails on the map: each station its own colour, a colour chosen by hand, the stations always tracked.

The automatic colour comes from the callsign itself (CRC-32, the same on every start and every device), out of
colours of middle lightness that show on the light, the dark and the muted map alike: no yellow (lost on the light
map), nothing near black (lost on the dark one), none of the colours the map uses for other lines (the packet's
way in teal, the navigation in dark blue, the measured line in deep purple, the leaders in grey).
"""

from __future__ import annotations

import zlib

PALETTE = ("#E53935", "#1E88E5", "#43A047", "#FB8C00", "#8E24AA", "#00ACC1",
           "#D81B60", "#3949AB", "#7CB342", "#F4511E", "#039BE5", "#9E9D24")


def auto_color(call: str) -> str:
    """The station's own trail colour, by its callsign with the SSID (OK1ABC-9 and OK1ABC-7 differ)."""
    return PALETTE[zlib.crc32(call.strip().upper().encode()) % len(PALETTE)]


def parse_colors(text: str) -> dict[str, str]:
    """Colours chosen by hand, "OK1ABC-9=#1E88E5,…", by callsign."""
    out = {}
    for item in text.split(","):
        call, _sep, color = item.partition("=")
        if call.strip() and color.strip().startswith("#"):
            out[call.strip().upper()] = color.strip()
    return out


def parse_calls(text: str) -> set[str]:
    """The tracked stations, "OK1ABC-9,OK2XYZ": their trails on the map even with the trails off."""
    return {c.strip().upper() for c in text.replace(" ", ",").split(",") if c.strip()}


def color_for(call: str, chosen: dict[str, str]) -> str:
    """The colour chosen by hand, or else the station's own."""
    return chosen.get(call.upper()) or auto_color(call)
