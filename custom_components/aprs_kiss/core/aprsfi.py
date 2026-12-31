"""Message history from aprs.fi: what was written while this device was off, or on another device.

aprs.fi's API (https://aprs.fi/page/api, with the user's own key) gives the latest 10 messages *to* up to 10
callsigns; there is no search by sender. Our messages from another device are therefore found by asking for the
messages to the stations we talk with and keeping those from our callsigns.

Its terms: credit aprs.fi and link to it, name the program in the User-Agent, ask only when the user needs it (no
polling in the background).
"""

from __future__ import annotations

import json
import re
import ssl
import unicodedata
import urllib.parse
import urllib.request
from collections.abc import Iterable
from typing import Any

from . import aprs

URL = "https://api.aprs.fi/api/get"
SITE = "https://aprs.fi/"
ACCOUNT = "https://aprs.fi/account/"
VIA = "aprs.fi"  # how a message fetched from there is marked
PER_REQUEST = 10  # callsigns aprs.fi takes in one request
TIMEOUT = 6  # seconds: aprs.fi answers in tens of milliseconds and asks for a timeout of a few seconds
MAX_OWN = 20
SAME_SECONDS = 15 * 60  # the same text between the same two within this time: one message (retries, other iGates)
_ACK = re.compile(r"(ack|rej)[A-Za-z0-9}]{1,6}")
_CALL = re.compile(r"[A-Z0-9]{1,6}(-[A-Z0-9]{1,2})?")
_TELEMETRY = ("PARM.", "UNIT.", "EQNS.", "BITS.")


class AprsFiError(Exception):
    """aprs.fi could not be asked, or said no."""


def own_calls(me: str, others: str = "") -> list[str]:
    """Our callsigns: the one in use, the same without SSID, and those of the other devices listed in Settings.
    Only SSIDs of our own base callsign: messages of somebody else are not ours to collect."""
    me = me.strip().upper()
    base = me.split("-")[0]
    out = [me, base]
    for call in re.split(r"[\s,;]+", (others or "").upper()):
        call = call.removesuffix("-0")
        if _CALL.fullmatch(call) and call.split("-")[0] == base:
            out.append(call)
    return list(dict.fromkeys(out))[:MAX_OWN]


def parse(payload: Any) -> list[dict[str, Any]]:
    """The messages of an answer: [{"time", "src", "dst", "text"}]; raises AprsFiError when it says it failed."""
    if not isinstance(payload, dict) or payload.get("result") != "ok":
        why = payload.get("description") if isinstance(payload, dict) else None
        raise AprsFiError(str(why or "unexpected answer"))
    out = []
    for e in payload.get("entries") or []:
        try:
            item = {"time": float(e["time"]), "src": str(e["srccall"]).strip().upper(),
                    "dst": str(e["dst"]).strip().upper(), "text": aprs.fix_mojibake(str(e["message"]))}
        except (KeyError, TypeError, ValueError):
            continue
        if item["src"] and item["dst"] and item["text"].strip():
            out.append(item)
    return out


def _tls() -> ssl.SSLContext:
    try:
        import certifi  # noqa: PLC0415

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def fetch(calls: list[str], key: str, user_agent: str) -> list[dict[str, Any]]:
    """The latest messages to these callsigns (at most PER_REQUEST of them). Blocks; raises AprsFiError.
    The key is part of the address, so the address never goes into an error or a log."""
    query = urllib.parse.urlencode({"what": "msg", "dst": ",".join(calls[:PER_REQUEST]), "apikey": key,
                                    "format": "json"})
    req = urllib.request.Request(f"{URL}?{query}", headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=_tls()) as resp:  # noqa: S310 - a fixed https address
            payload = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
    except (OSError, ValueError) as err:
        raise AprsFiError(str(err).replace(key, "…") or type(err).__name__) from None
    return parse(payload)


def party(message: dict[str, Any]) -> str:
    """The other station of a stored message."""
    return str(message["from"] if message["direction"] == "in" else message["to"]).upper()


def _fold(text: str) -> str:
    """For comparing: the same message may be stored without accents, or cut at the 67 characters."""
    plain = unicodedata.normalize("NFKD", aprs.plain_ascii(text or ""))
    return " ".join("".join(c for c in plain if not unicodedata.combining(c)).casefold().split())


def same(a: dict[str, Any], b: dict[str, Any], window: float = SAME_SECONDS) -> bool:
    """One message: ours may have been sent long after it was written ("last_tx": queued, or sent again later)."""
    return (a["direction"] == b["direction"] and party(a) == party(b)
            and a.get("time", 0) - (b.get("last_tx") or b.get("time", 0)) <= window
            and b.get("time", 0) - (a.get("last_tx") or a.get("time", 0)) <= window and _fold(a["text"]) == _fold(b["text"]))


def to_message(entry: dict[str, Any], me: str, own: Iterable[str]) -> dict[str, Any] | None:
    """An aprs.fi entry as one of our messages, or None when it is not one to show (an ack, telemetry names,
    a query, neither from nor to us)."""
    text = entry["text"].strip()
    if _ACK.fullmatch(text) or text.startswith(_TELEMETRY) or text.startswith("?"):
        return None
    src, dst = entry["src"], entry["dst"]
    mine, me = set(own), me.upper()
    if src == dst:
        return None
    if dst in mine and (src not in mine or dst == me):
        direction = "in"
    elif src in mine:
        direction = "out"
    else:
        return None
    return {"direction": direction, "from": src, "to": dst, "text": text, "time": entry["time"],
            "msg_no": None, "via": VIA}


def new_messages(stored: Iterable[dict[str, Any]], found: Iterable[dict[str, Any]],
                 deleted: dict[str, float] | None = None, window: float = SAME_SECONDS) -> list[dict[str, Any]]:
    """Those of `found` we do not have yet, oldest first; none from a conversation deleted since."""
    have = list(stored)
    out: list[dict[str, Any]] = []
    for m in sorted(found, key=lambda m: m["time"]):
        if m["time"] <= (deleted or {}).get(party(m), 0):
            continue
        if any(same(m, old, window) for old in have):
            continue
        have.append(m)
        out.append(m)
    return out
