"""Services on APRS-IS that answer an APRS message (from the registry at aprs.hemna.com).

Each is a callsign to write to, with the commands worth a button; the answer comes back as a message in that
conversation. Sent by radio like any message: an iGate in range passes it on.

- FIND: the callsign of a station → when and where it was last heard, through which iGate, its locator.
- REPEAT (RepeaterBook): "n [count] [band] [+filter]" → the repeaters nearest to our last position beacon,
  e.g. "n 3 70cm", "n 5 2m +echolink"; the band is 2m when left out, 1 repeater, 10 at most.
- WXNOW: "nearest" → the weather from the nearest weather station.
- UTC: "TIME" → the exact time.
- CA2RXU-15 (APRS_WX_REPORT_STATION): "WRH" → the weather at our position (as aprs.fi knows it), "W <city>" → in a
  city, "?EQ" → earthquakes near us (USGS, the last 24 h), "?HFR NE 3000" → HF bands towards a direction and
  distance (VOACAP), "HELP" → the rest. One station: it may be off the air now and then.
- 9M2PJU-4: "satpass iss" (passes of a satellite over us), "riseset" (sun and moon), "whereami", "help".
- MAILMY (9M2PJU): "EMAIL <address> <text>", ended by "SEND" → an e-mail; 5 an hour.
- WLNK-1 (Winlink APRSLink): Winlink e-mail; log in first (see winlink.py), then L, R1, SP … /EX.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Service:
    call: str
    key: str  # the description's message key
    commands: tuple[str, ...]  # put into the message field; "" = type it (a callsign, an address)


SERVICES = (
    Service("FIND", "svc_find", ("",)),
    Service("REPEAT", "svc_repeat", ("n 3 2m", "n 3 70cm", "n 3 2m +echolink")),
    Service("WXNOW", "svc_wxnow", ("nearest",)),
    Service("UTC", "svc_utc", ("TIME",)),
    Service("CA2RXU-15", "svc_wxreport", ("WRH", "W ", "?EQ", "?HFR NE 3000", "HELP")),
    Service("9M2PJU-4", "svc_sat", ("satpass iss", "riseset", "whereami", "help")),
    Service("MAILMY", "svc_mail", ("EMAIL ", "SEND")),
    Service("MAIL", "svc_aprsmail", ("APRSM", "@", "#", "join ", "unjoin ", "del")),  # aprs.wiki/mail (NA7Q)
    Service("WLNK-1", "svc_winlink", ("L", "R1", "Y1", "K1", "SP ", "SMS ", "/EX", "?")),
)
