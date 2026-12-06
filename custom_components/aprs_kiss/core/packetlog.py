"""Every AX.25 frame heard and sent, raw: shown field by field with a hex dump, saved as a capture for Wireshark.

The capture is a classic pcap file with link type AX.25 (3): Wireshark decodes AX.25 and APRS in it. A capture
can be opened again and looked through in the same way; it is only shown, nothing in it is acted on or transmitted.
"""

from __future__ import annotations

import struct
import time
from collections import deque
from dataclasses import dataclass

from .ax25 import Frame

LIMIT = 2000
LINKTYPE_AX25 = 3
LINKTYPE_AX25_KISS = 202
_MAGIC = 0xA1B2C3D4


@dataclass
class Entry:
    time: float
    out: bool  # sent by us
    raw: bytes
    seq: int = 0  # numbered as logged (from 1): the API's "after"


class PacketLog:
    def __init__(self, limit: int = LIMIT) -> None:
        self.entries: deque[Entry] = deque(maxlen=limit)
        self.seq = 0

    def add(self, raw: bytes, out: bool = False, when: float | None = None) -> None:
        self.seq += 1
        self.entries.append(Entry(time.time() if when is None else when, out, bytes(raw), self.seq))

    def clear(self) -> None:
        self.entries.clear()


def to_pcap(entries) -> bytes:
    out = [struct.pack("<IHHiIII", _MAGIC, 2, 4, 0, 0, 65535, LINKTYPE_AX25)]
    for e in entries:
        sec = int(e.time)
        out.append(struct.pack("<IIII", sec, int((e.time - sec) * 1e6), len(e.raw), len(e.raw)))
        out.append(e.raw)
    return b"".join(out)


def from_pcap(data: bytes) -> list[Entry]:
    """The frames in a pcap capture (AX.25, or AX.25 with the KISS byte in front); raises ValueError if it is not one."""
    if len(data) < 24:
        raise ValueError("Not a pcap capture")
    magic = struct.unpack("<I", data[:4])[0]
    if magic == _MAGIC:
        end = "<"
    elif magic == 0xD4C3B2A1:
        end = ">"
    elif magic in (0xA1B23C4D, 0x4D3CB2A1):  # nanosecond timestamps
        end = "<" if magic == 0xA1B23C4D else ">"
    else:
        raise ValueError("Not a pcap capture (pcapng is not supported: save as pcap in Wireshark)")
    nano = magic in (0xA1B23C4D, 0x4D3CB2A1)
    link = struct.unpack(end + "I", data[20:24])[0]
    if link not in (LINKTYPE_AX25, LINKTYPE_AX25_KISS):
        raise ValueError(f"Not an AX.25 capture (link type {link})")
    entries, pos = [], 24
    while pos + 16 <= len(data):
        sec, frac, incl, _orig = struct.unpack(end + "IIII", data[pos:pos + 16])
        pos += 16
        raw = data[pos:pos + incl]
        pos += incl
        if link == LINKTYPE_AX25_KISS:
            raw = raw[1:]
        entries.append(Entry(sec + frac / (1e9 if nano else 1e6), False, raw))
    return entries


def hexdump(raw: bytes, width: int = 16) -> str:
    lines = []
    for i in range(0, len(raw), width):
        chunk = raw[i:i + width]
        hexes = " ".join(f"{b:02x}" for b in chunk).ljust(width * 3 - 1)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{i:04x}  {hexes}  {text}")
    return "\n".join(lines)


def fields(raw: bytes) -> list[tuple[str, str]]:
    """The frame field by field (an undecodable one says why)."""
    try:
        f = Frame.decode(raw)
    except ValueError as err:
        return [("error", str(err)), ("length", f"{len(raw)} B")]
    out = [("destination", str(f.destination)), ("source", str(f.source))]
    if f.path:
        out.append(("path", ",".join(f"{d}{'*' if d.repeated else ''}" for d in f.path)))
    out.append(("type", f.kind))
    if f.pid is not None:
        out.append(("pid", f"0x{f.pid:02x}"))
    if f.info:
        out.append(("info", f.info.decode("utf-8", "replace")))
    out.append(("length", f"{len(raw)} B"))
    return out


def summary(raw: bytes) -> str:
    try:
        return Frame.decode(raw).tnc2()
    except ValueError as err:
        return f"? {err}"
