"""APRS packet parsing with aprslib, as plain dicts."""

from __future__ import annotations

import re
from typing import Any

import aprslib
from aprslib.exceptions import ParseError, UnknownFormat

from . import area, deviceid

KEEP = (
    "from", "to", "via", "format", "latitude", "longitude", "symbol", "symbol_table", "comment",
    "speed", "course", "altitude", "posambiguity", "messagecapable", "status", "addresse",
    "message_text", "msgNo", "response", "object_name", "alive", "weather", "telemetry", "mbits",
    "mtype", "timestamp", "raw_timestamp", "text", "bid", "aid", "identifier", "tPARM", "tUNIT", "tEQNS",
)


def parse(tnc2: str) -> dict[str, Any]:
    """The packet as a plain dict; unknown formats keep at least sender and text."""
    try:
        packet = aprslib.parse(tnc2)
    except (ParseError, UnknownFormat) as err:
        even = _longitude_as_latitude(tnc2)
        if even:
            return parse(even)
        packet = _item(tnc2)
        if packet is None:
            src, _, rest = tnc2.partition(">")
            return {"from": src, "format": "unknown", "text": rest.partition(":")[2], "error": str(err)}
    out = _keep(packet)
    _area(out, tnc2.partition(":")[2])
    _mic_e_comment(out, tnc2.partition(":")[2])
    _reply_ack(packet, out)
    inner = packet.get("subpacket")
    if packet.get("format") == "thirdparty" and isinstance(inner, dict) and inner.get("from"):
        # "}" third-party traffic, typically an iGate putting an internet packet on the air:
        # the station that matters, its position or a message for us, is inside.
        out["thirdparty"] = {**_keep(inner), "raw": inner.get("raw", ""), "path": list(inner.get("path") or [])}
        _mic_e_comment(out["thirdparty"], str(inner.get("raw", "")).partition(":")[2])
        _reply_ack(inner, out["thirdparty"])
    return out


_LAT_LON = re.compile(r"^((?:[!=]|[/@][^:]{7}|;.{9}[*_].{7}|\)[^!_]{3,9}[!_])\d\d)([\d ]{2}\.[\d ]{2})([NSns].\d{3})([\d ]{2}\.[\d ]{2})(?=[EWew])",
                      re.S)


def _longitude_as_latitude(tnc2: str) -> str | None:
    """A position with digits left out in the latitude only ('4903.  N/07201.75W'): that is allowed and says the same of
    the longitude (APRS12c ch. 6), but aprslib refuses it. The packet with the longitude's digits left out too, or None."""
    head, sep, info = tnc2.partition(":")
    m = _LAT_LON.match(info) if sep else None
    if not m:
        return None
    lat, lon = m.group(2), m.group(4)
    if lat.count(" ") <= lon.count(" "):
        return None
    lon = "".join(" " if hidden == " " else c for hidden, c in zip(lat, lon))
    return f"{head}:{m.group(1)}{lat}{m.group(3)}{lon}{info[m.end():]}"


_ITEM = re.compile(r"\)([^!_]{3,9})([!_])(.*)", re.S)


def _item(tnc2: str) -> dict[str, Any] | None:
    """An item report (`)NAME!position…`, `_` when killed: APRS12c ch. 11), which aprslib does not read: its
    position read as a plain position report, then named like an object (format "item")."""
    head, sep, info = tnc2.partition(":")
    m = _ITEM.fullmatch(info) if sep else None
    if not m:
        return None
    try:
        packet = aprslib.parse(f"{head}:!{m.group(3)}")
    except (ParseError, UnknownFormat):
        return None
    if packet.get("latitude") is None:
        return None
    packet.update(format="item", object_name=m.group(1), alive=m.group(2) == "!", messagecapable=False)
    return packet


def _area(out: dict[str, Any], info: str) -> None:
    """An area object or item (symbol `\\l`, APRS12c ch. 11): its shape from the 'Tyy/Cxx' extension, which
    aprslib takes for a course and speed ('710/310'), or leaves in the comment ('8101310'). The comment is
    what follows it (and a line's '{corridor}')."""
    if out.get("format") not in ("object", "item") or out.get("symbol_table") != "\\" or out.get("symbol") != "l":
        return
    found = area.from_info(info)
    if not found:
        return
    shape, rest = found
    out["area"] = shape.as_dict()
    out.pop("course", None)
    out.pop("speed", None)
    rest = re.sub(r"/A=-?\d{5,6}", "", rest).strip() if "altitude" in out else rest.strip()
    if rest:
        out["comment"] = rest
    else:
        out.pop("comment", None)


def _mic_e_comment(out: dict[str, Any], info: str) -> None:
    """A Mic-E comment without the device's prefix and suffix (">…^" from a TH-D74 is not the station's text)."""
    if out.get("format") == "mic-e" and out.get("comment"):
        text = deviceid.mic_e_comment(info, out["comment"])
        if text.strip():
            out["comment"] = text
        else:
            out.pop("comment")


# the new message number format (APRS 1.2 ch. 14, "{MM}AA"): a message "text{MM}AA", an ack "ackMM}AA"
_MSG_REPLY = re.compile(r"\{[A-Za-z0-9]{1,5}\}([A-Za-z0-9]{0,5})\s*$")
_ACK_REPLY = re.compile(r"^(?:ack|rej)[A-Za-z0-9]{1,5}\}([A-Za-z0-9]{0,5})\s*$")


def _reply_ack(packet: dict[str, Any], out: dict[str, Any]) -> None:
    """A message in the new number format: "replyAck" = its AA (the sender's free ack of one of our messages;
    "" when it has none) and "replyLine" = the whole line number as sent ("MM}AA"), to be acknowledged as is.
    Not set for the old format ("{MM")."""
    if packet.get("format") != "message":
        return
    body = str(packet.get("raw", "")).partition(":")[2][11:]  # after ":ADDRESSEE:"
    m = (_ACK_REPLY if packet.get("response") in ("ack", "rej") else _MSG_REPLY).search(body)
    if m and packet.get("msgNo"):
        out["replyAck"] = m.group(1)
        out["replyLine"] = f"{packet['msgNo']}}}{m.group(1)}"


def _keep(packet: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in KEEP:
        if key in packet and packet[key] is not None:
            value = packet[key]
            if isinstance(value, bytes):
                value = value.decode("latin-1")
            out[key] = value
    table = out.get("symbol_table")
    if isinstance(table, str) and len(table) == 1 and "a" <= table <= "j":
        # a compressed position's numeric overlay: a-j stand for 0-9 (APRS12c ch. 9), which aprslib leaves as is
        out["symbol_table"] = str(ord(table) - ord("a"))
    _object_wind(out)
    return out


KNOT_KMH, MPH_MS = 1.852, 0.44704


def _object_wind(out: dict[str, Any]) -> None:
    """A weather object (`;NAME…*…_ccc/sss…`, a WXNOW.TXT station): aprslib reads its 'ccc/sss' as course and
    speed (knots), but after the weather symbol they are the wind's direction and speed (mph). Moved into the
    weather as a weather station's own report has them (wind_direction, wind_speed in m/s)."""
    weather = out.get("weather")
    if out.get("format") != "object" or out.get("symbol") != "_" or not isinstance(weather, dict):
        return
    if "course" in out and "wind_direction" not in weather:
        weather["wind_direction"] = out.pop("course")
    if "speed" in out and "wind_speed" not in weather:
        weather["wind_speed"] = round(out.pop("speed") / KNOT_KMH * MPH_MS, 4)
