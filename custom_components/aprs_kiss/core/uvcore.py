"""UV-CORE: the ATAK plugin for BTECH UV-PRO radios (github.com/atakmaps/TAK-UV-CORE), its packets on the air.

ATAK with UV-CORE does not send TAK Protocol over the radio but packets of its own: an AX.25 UI frame to
OPENRL whose information field is one TLV packet, [type (1 byte)] [length (2 bytes, big-endian)] [value]:

    0x01  a CoT event, its XML gzipped              0x05  a chat acknowledgment (delivered / read)
    0x02  a chat message                             0x06  a fragment of a CoT too long for one frame
    0x03  a position, 22 bytes and the names         0x07  the net's slot settings (not used here)
    0x04  a ping (who is there)                      0x08  a CoT acknowledgment (not used here)

Names on the air ("wire callsigns") are 6 characters: the ATAK callsign in capitals, letters and digits
only, the vowels after the first letter left out (UV-CORE's CallsignUtil). A chat goes to a room: ALL for
everybody, or the wire callsign of the one it is for. The plugin can also encrypt its packets; that is
not done here (amateur radio: nothing encrypted), so such packets are not understood.

Written from the plugin's description of its format, for talking to it; no code of it is used.
"""

from __future__ import annotations

import math
import re
import struct
import time
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass

DESTINATION = "OPENRL"

COT, CHAT, GPS, PING, ACK, COT_FRAGMENT, NET_SLOT, COT_ACK = range(1, 9)
DELIVERED, READ = 1, 2
ALL = "ALL"
FRAGMENT_SECONDS = 30.0  # an unfinished CoT in fragments is dropped after this
MAX_COT_BYTES = 64 * 1024  # cap decompressed CoT XML payload


def wire_callsign(name: str) -> str:
    """'Alpha Lead' → 'ALPHLD'; 'OK1SIM-7' → 'OK1SM7' (as UV-CORE writes a name on the air)."""
    cs = re.sub(r"[^A-Z0-9]", "", (name or "").upper())
    if len(cs) > 1:
        cs = cs[0] + re.sub(r"[AEIOU]", "", cs[1:])
    return cs[:6]


def _six(text: str) -> bytes:
    return (text[:6] + "      ")[:6].encode("ascii", "replace")


def _tlv(kind: int, value: bytes) -> bytes:
    return struct.pack(">BH", kind, len(value)) + value


def is_broadcast(room: str) -> bool:
    upper = (room or "").strip().upper()
    return not upper or upper in (ALL, "ALL CHAT ROOMS") or upper.startswith(("ALL ", "BLN"))


# ─── what we send ──────────────────────────────────────────────────────────

def gps_packet(wire: str, callsign: str, lat: float, lon: float, alt_m: float | None = None,
               speed_ms: float = 0.0, course: float = 0.0, battery: int = -1, team: str = "") -> bytes:
    """Our position: the 22 bytes, then '|' + the whole callsign + NUL + the team."""
    flags = 0x01 | (0x04 if battery >= 0 else 0)
    base = struct.pack(">6siihHHBB", _six(wire), int(lat * 1e7), int(lon * 1e7),
                       max(-32768, min(32767, int(alt_m or 0))), max(0, min(65535, int(speed_ms * 100))),
                       max(0, min(36000, int(course * 100))), flags, max(0, min(100, battery)) if battery >= 0 else 0)
    tail = b"|" + callsign.encode("utf-8") + ((b"\0" + team[:48].encode("utf-8")) if team else b"")
    return _tlv(GPS, base + tail)


def chat_packet(sender_wire: str, room: str, message_id: int, text: str) -> bytes:
    return _tlv(CHAT, _six(sender_wire) + _six(room) + struct.pack(">i", message_id) + text.encode("utf-8"))


def ack_packet(message_id: int, kind: int = DELIVERED) -> bytes:
    return _tlv(ACK, struct.pack(">iB", message_id, kind))


def ping_packet(sender_wire: str, target_wire: str = "") -> bytes:
    return _tlv(PING, _six(sender_wire) + (_six(target_wire) if target_wire else b""))


def new_message_id() -> int:
    """A chat's id: from the clock, never 0 (UV-CORE seeds its own from the clock too)."""
    return (int(time.time() * 1000) & 0x7FFFFFFF) or 1


# ─── what we hear ──────────────────────────────────────────────────────────

@dataclass
class Packet:
    kind: int
    value: bytes


def decode(info: bytes) -> Packet | None:
    if len(info) < 3:
        return None
    kind, length = struct.unpack(">BH", info[:3])
    if len(info) - 3 < length:
        return None
    return Packet(kind, info[3:3 + length])


def read_gps(value: bytes) -> dict | None:
    if len(value) < 22:
        return None
    wire, lat, lon, alt, speed, course, flags, battery = struct.unpack(">6siihHHBB", value[:22])
    out = {"wire": wire.decode("ascii", "replace").strip(), "lat": lat / 1e7, "lon": lon / 1e7, "alt": alt,
           "speed": speed / 100, "course": course / 100, "battery": battery if flags & 0x04 else None, "team": ""}
    out["callsign"] = out["wire"]
    extra = value[22:].decode("utf-8", "replace")
    if extra.startswith("|"):
        name, _sep, team = extra[1:].partition("\0")
        out["callsign"] = name.strip() or out["wire"]
        out["team"] = team.strip()
    return out


def read_chat(value: bytes) -> dict | None:
    if len(value) < 16:
        return None
    sender, room = value[:6].decode("ascii", "replace").strip(), value[6:12].decode("ascii", "replace").strip()
    (message_id,) = struct.unpack(">i", value[12:16])
    return {"sender": sender, "room": room, "id": message_id, "text": value[16:].decode("utf-8", "replace")}


def read_ack(value: bytes) -> tuple[int, int] | None:
    if len(value) < 5:
        return None
    message_id, kind = struct.unpack(">iB", value[:5])
    return (message_id, kind) if kind in (DELIVERED, READ) else None


def read_ping(value: bytes) -> tuple[str, str] | None:
    """(who asks, whom: '' for everybody)."""
    if len(value) < 6:
        return None
    target = value[6:12].decode("ascii", "replace").strip() if len(value) >= 12 else ""
    return value[:6].decode("ascii", "replace").strip(), target


class Reassembler:
    """CoT in fragments: [id (2 bytes)] [number (1)] [how many (1)] [part]; the whole once all are in."""

    def __init__(self) -> None:
        self._parts: dict[int, tuple[float, int, dict[int, bytes]]] = {}

    def add(self, value: bytes, now: float | None = None) -> bytes | None:
        now = time.time() if now is None else now
        for key in [k for k, (t, _n, _p) in self._parts.items() if now - t > FRAGMENT_SECONDS]:
            del self._parts[key]
        if len(value) < 4:
            return None
        fid, seq, total = struct.unpack(">HBB", value[:4])
        if not total or seq >= total:
            return None
        started, expected, parts = self._parts.setdefault(fid, (now, total, {}))
        if expected != total:
            self._parts.pop(fid, None)
            return None
        parts[seq] = value[4:]
        if len(parts) < total:
            return None
        del self._parts[fid]
        return b"".join(parts[i] for i in range(total))


def read_cot(compressed: bytes) -> dict | None:
    """A gzipped CoT event: its uid, type, callsign, place, team; a GeoChat's text, room and sender."""
    try:
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decomp.decompress(compressed, MAX_COT_BYTES + 1)
        if not decomp.eof or len(raw) > MAX_COT_BYTES or decomp.unconsumed_tail:
            return None
        root = ET.fromstring(raw.decode("utf-8", "replace"))
    except (OSError, EOFError, zlib.error, ET.ParseError, ValueError):
        return None
    if root.tag != "event":
        return None
    out: dict = {"uid": root.get("uid", ""), "type": root.get("type", ""), "callsign": "", "team": "", "role": ""}
    point = root.find("point")
    if point is not None:
        try:
            lat, lon = float(point.get("lat", "0")), float(point.get("lon", "0"))
            if math.isfinite(lat) and math.isfinite(lon):
                out["lat"], out["lon"] = lat, lon
            hae = float(point.get("hae", "9999999"))
            out["hae"] = None if (not math.isfinite(hae) or hae >= 9999999) else hae
        except ValueError:
            pass
    detail = root.find("detail")
    if detail is not None:
        contact = detail.find("contact")
        if contact is not None:
            out["callsign"] = contact.get("callsign", "")
        group = detail.find("__group")
        if group is not None:
            out["team"], out["role"] = group.get("name", ""), group.get("role", "")
        track = detail.find("track")
        if track is not None:
            try:
                speed, course = float(track.get("speed", "0")), float(track.get("course", "0"))
                if math.isfinite(speed) and math.isfinite(course):
                    out["speed"], out["course"] = speed, course
            except ValueError:
                pass
        chat = detail.find("__chat")
        if chat is not None:
            out["chat"] = {"room": chat.get("chatroom", ""), "sender": chat.get("senderCallsign", ""),
                           "id": chat.get("id", ""), "text": (detail.findtext("remarks") or "").strip()}
    return out


def monitor_text(info: bytes) -> str | None:
    """What an OPENRL frame says, for the Monitor."""
    packet = decode(info)
    if packet is None:
        return None
    if packet.kind == GPS and (g := read_gps(packet.value)):
        return f"UV-CORE position {g['callsign']} {g['lat']:.5f} {g['lon']:.5f}"
    if packet.kind == CHAT and (c := read_chat(packet.value)):
        return f"UV-CORE chat {c['sender']} → {c['room']}: {c['text']}"
    if packet.kind == PING and (p := read_ping(packet.value)):
        return f"UV-CORE ping from {p[0]}" + (f" to {p[1]}" if p[1] else "")
    if packet.kind == ACK and (a := read_ack(packet.value)):
        return f"UV-CORE ack {a[0]}"
    if packet.kind in (COT, COT_FRAGMENT):
        return f"UV-CORE CoT ({len(packet.value)} bytes)"
    return f"UV-CORE packet type {packet.kind} ({len(packet.value)} bytes)"
