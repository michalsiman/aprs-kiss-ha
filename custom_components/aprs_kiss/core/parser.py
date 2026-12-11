"""APRS packet parsing with aprslib, as plain dicts."""

from __future__ import annotations

import re
from typing import Any

import aprslib
from aprslib.exceptions import ParseError, UnknownFormat

from . import deviceid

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
        src, _, rest = tnc2.partition(">")
        return {"from": src, "format": "unknown", "text": rest.partition(":")[2], "error": str(err)}
    out = _keep(packet)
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
