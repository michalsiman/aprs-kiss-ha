"""NET/ROM frames (PID 0xCF) in words, for the monitor: the nodes' routing broadcasts and their network packets.

NODES broadcast (a UI frame to "NODES"): 0xFF, the sender's alias (6 bytes), then 21 bytes per route: the node's
callsign (7, AX.25 address), its alias (6) and the best neighbour to it (7), and the route's quality (1).

Network packet (in I or UI frames): origin and destination callsigns (7 + 7), time to live (1), then the transport
header: circuit index and id, send and receive numbers, opcode with flags (5), and the data.

Format from the NET/ROM documentation (Software 2000, 1987) as Linux, BPQ and XNET read it. Only the standard
library.
"""

from __future__ import annotations

from .ax25 import Address

PID_NETROM = 0xCF
ROUTE_BYTES = 21
OPCODES = {0: "PROT EXT", 1: "CONN REQ", 2: "CONN ACK", 3: "DISC REQ", 4: "DISC ACK", 5: "INFO", 6: "INFO ACK"}
CHOKE, NAK, MORE = 0x80, 0x40, 0x20


def _alias(data: bytes) -> str:
    return data.decode("ascii", "replace").strip()


def _call(data: bytes) -> str:
    return str(Address.decode(data)[0])


def nodes(info: bytes) -> str | None:
    """A NODES broadcast: 'NODES PILSEN: OK0NAB-7:BRNO via OK0NAA-7 q192, …'; None if it is not one."""
    if info[:1] != b"\xff" or len(info) < 7 or (len(info) - 7) % ROUTE_BYTES:
        return None
    routes = []
    for i in range(7, len(info), ROUTE_BYTES):
        e = info[i:i + ROUTE_BYTES]
        alias = _alias(e[7:13])
        routes.append(f"{_call(e[0:7])}{':' + alias if alias else ''} via {_call(e[13:20])} q{e[20]}")
    head = f"NODES {_alias(info[1:7])}".rstrip()
    return f"{head}: {', '.join(routes)}" if routes else head


def packet(info: bytes) -> str | None:
    """A network packet: 'NET/ROM OK0NAA-7>OK0NAB-7 ttl7 c0102 INFO s3 r2: text'; None if too short."""
    if len(info) < 20:
        return None
    ttl, index, ident, tx, rx, op = info[14], info[15], info[16], info[17], info[18], info[19]
    name = OPCODES.get(op & 0x0F, f"op{op & 0x0F}")
    flags = "".join(f" {n}" for bit, n in ((CHOKE, "CHOKE"), (NAK, "NAK"), (MORE, "MORE")) if op & bit)
    head = f"NET/ROM {_call(info[0:7])}>{_call(info[7:14])} ttl{ttl} c{index:02X}{ident:02X} {name}"
    data = info[20:]
    code = op & 0x0F
    if code == 1 and len(data) >= 15:  # window, the user's callsign, the node it comes from
        return f"{head} win{data[0]} user {_call(data[1:8])} at {_call(data[8:15])}{flags}"
    if code == 2 and data:
        return f"{head} win{data[0]}{flags}"
    if code in (5, 6):
        head += f" s{tx} r{rx}"
    text = data.decode("utf-8", "replace").replace("\r", "\n").strip() if code == 5 else ""
    return f"{head}{flags}" + (f": {text}" if text else "")


def describe(info: bytes, destination: str) -> str | None:
    """The info field of a frame with PID 0xCF in words, or None when it does not read as NET/ROM."""
    try:
        if destination == "NODES" or info[:1] == b"\xff":
            return nodes(info)
        return packet(info)
    except (IndexError, ValueError):
        return None
