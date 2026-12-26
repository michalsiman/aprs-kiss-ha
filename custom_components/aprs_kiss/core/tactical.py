"""Tactical callsigns: a name for a station during an event ("MEDIC1", "Aid 3", "Net Control") shown on the map, in the
station list, the last-heard box and the messages in place of its callsign. Its real callsign stays in its details.

Kept by callsign with the SSID in the engine's state (state.json "tactical"): {"N0CALL-9": {"tac": "MEDIC1"},
"N1CALL": {"tac": "AID3", "from": "N2CALL"}}. "from" is missing for one set here (local), else it names the station
whose TACTICAL message set it (received). In the state, not the settings: a received one is saved by the engine
itself (also on a station server nobody looks at), and the Settings form never writes an old copy over it.

Over the air, the way Xastir does it (db.c, tactical_data_add; APRS 1.2 has nothing on tactical calls): an APRS
message to the addressee TACTICAL –
- ":TACTICAL :MEDIC1" gives the sending station itself that tactical;
- ":TACTICAL :N0CALL-9=MEDIC1;N1CALL=AID3" gives several stations theirs;
- "N0CALL-9=" (nothing after the =) clears one.
"=" and ";" cannot be in a tactical (nor "{", "|", "~": not in an APRS message). Up to 57 characters (Xastir's
MAX_TACTICAL_CALL). Received ones are applied only when the user lets them (Config.tactical_receive), and never
over one set here. Sending is always the user's own action: unnumbered, so never acknowledged nor retried.
"""

from __future__ import annotations

import re

ADDRESSEE = "TACTICAL"
WAYS = ("radio", "internet", "both")  # how one of ours was last sent ("sent"), so clearing it goes the same way
MAX_LEN = 57  # Xastir's MAX_TACTICAL_CALL
MESSAGE_LEN = 67  # APRS 1.2 ch. 14: the most text in a message
FORBIDDEN = set("=;{|~")
_CALL = re.compile(r"[A-Z0-9][A-Z0-9/\-]{0,8}")  # a callsign with its SSID, or an object's name without spaces


def clean(text: str | None) -> str | None:
    """The tactical as kept: trimmed; "" (none: clear it); None when it cannot be one (a forbidden character, too
    long, not printable)."""
    tac = " ".join(str(text or "").split())
    if len(tac) > MAX_LEN or any(c in FORBIDDEN or not c.isprintable() for c in tac):
        return None
    return tac


def valid_call(call: str | None) -> str | None:
    """The callsign as a key (upper case), or None when it is not one."""
    call = str(call or "").strip().upper()
    return call if _CALL.fullmatch(call) else None


def from_state(data: object) -> dict[str, dict[str, str]]:
    """The assignments as saved (state.json "tactical"): callsign → {"tac": …, "from": …} (and "sent": the way
    one set here last went to TACTICAL); anything broken left out."""
    out: dict[str, dict[str, str]] = {}
    if not isinstance(data, dict):
        return out
    for call, item in data.items():
        if isinstance(item, str):
            item = {"tac": item}
        if not isinstance(item, dict):
            continue
        key, tac = valid_call(call), clean(item.get("tac"))
        if key and tac:
            out[key] = {"tac": tac, "from": str(item.get("from") or "").strip().upper()}
            if not out[key]["from"] and item.get("sent") in WAYS:
                out[key]["sent"] = item["sent"]
    return out


def to_state(assignments: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """For state.json: a local one without its empty "from" (with "sent" once it went to TACTICAL)."""
    def one(item: dict[str, str]) -> dict[str, str]:
        if item.get("from"):
            return {"tac": item["tac"], "from": item["from"]}
        return {"tac": item["tac"], **({"sent": item["sent"]} if item.get("sent") in WAYS else {})}
    return {call: one(item) for call, item in sorted(assignments.items()) if item.get("tac")}


def names(assignments: dict[str, dict[str, str]]) -> dict[str, str]:
    """Callsign → tactical, for drawing."""
    return {call: item["tac"] for call, item in assignments.items()}


def label(call: str, tacs: dict[str, str]) -> str:
    """What a station is called on screen: its tactical, else its callsign."""
    return tacs.get(call.upper()) or call


def both(call: str, tacs: dict[str, str]) -> str:
    """"MEDIC1 · N0CALL-9" where it has a tactical, else just the callsign."""
    tac = tacs.get(call.upper())
    return f"{tac} · {call}" if tac else call


def matches(call: str, tacs: dict[str, str], needle: str) -> bool:
    """A search (upper case) finds a station by its callsign or by its tactical."""
    return needle in call.upper() or needle in (tacs.get(call.upper()) or "").upper()


def parse_message(sender: str, text: str) -> list[tuple[str, str]]:
    """A message to TACTICAL read as (callsign, tactical) pairs, "" to clear; [] when it says nothing usable.
    As Xastir: without "=" the whole text is the sender's own tactical; with it, "CALL=TAC" pairs between ";"."""
    text = (text or "").strip()
    if len(text) <= 1:  # as Xastir: one character is no assignment
        return []
    if "=" not in text:
        call, tac = valid_call(sender), clean(text)
        return [(call, tac)] if call and tac else []
    out = []
    for item in text.split(";"):
        call, sep, tac = item.partition("=")
        call, tac = valid_call(call), clean(tac)
        if sep and call and tac is not None:
            out.append((call, tac))
    return out


def apply_received(assignments: dict[str, dict[str, str]], pairs: list[tuple[str, str]],
                   sender: str) -> list[str]:
    """Received pairs put into the assignments (changed in place): set or cleared, but never one set here.
    The callsigns that changed."""
    sender = sender.strip().upper()
    changed = []
    for call, tac in pairs:
        old = assignments.get(call)
        if old and not old.get("from"):
            continue  # set here: only the user changes it
        if tac:
            if not old or old["tac"] != tac or old["from"] != sender:
                assignments[call] = {"tac": tac, "from": sender}
                changed.append(call)
        elif old:
            del assignments[call]
            changed.append(call)
    return changed


def message_texts(pairs: list[tuple[str, str]]) -> list[str]:
    """The texts of the messages to TACTICAL that send these pairs: "CALL=TAC;CALL=TAC", each at most 67
    characters (APRS 1.2), split between pairs."""
    out: list[str] = []
    line = ""
    for call, tac in pairs:
        item = f"{call}={tac}"
        if line and len(line) + 1 + len(item) <= MESSAGE_LEN:
            line += ";" + item
        else:
            if line:
                out.append(line)
            line = item  # one pair is at most 9 + 1 + 57 = 67
    if line:
        out.append(line)
    return out
