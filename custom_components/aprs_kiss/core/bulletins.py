"""APRS bulletins (APRS 1.01, chapter 14): messages to everybody, with no acknowledgement.

The addressee says what it is: BLN0–BLN9 a bulletin (news for the next few hours), BLNA–BLNZ an
announcement (something coming, kept for days), BLNn plus up to five characters a bulletin to a group
("BLN1WX", "BLN2CLUB"), NWS-… a weather service alert. The sender repeats it – often at first, then
less often – because nobody confirms it; a newer text with the same addressee replaces the older one.

A weather alert (nwsalert.py) is one per sender, kind and areas – one sender has several warnings out at
once, all to NWS-WARN. It leaves the board when it ends or is cancelled. Where it is: the areas, not the
sender (a name like HUNTOR, with no position) – so while the sender's position is not known it is shown
whatever the board's distance.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable

from . import aprs, nwsalert

_LOGGER = logging.getLogger(__name__)

LINES = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GROUP_RE = re.compile(r"[A-Z0-9]{0,5}")
MAX_TEXT = aprs.MAX_MESSAGE_TEXT
# How long received ones stay on the board after they were last heard.
KEEP_SECONDS = {"bulletin": 12 * 3600, "group": 12 * 3600, "announcement": 4 * 86400, "nws": 12 * 3600}
MAX_KEPT = 300
# Our own: the gaps between the copies (seconds) – quick at first for those who missed it, then steady.
FIRST_GAPS = (60, 300, 600)
STEADY_GAP = {"bulletin": 1200, "announcement": 3600}
HOURS = (1, 4, 12, 24, 48)  # how long ours goes out (picked when sending)
DEFAULT_HOURS = {"bulletin": 4, "announcement": 24}


def addressee(line: str, group: str = "") -> str:
    """'BLN1', 'BLNA', 'BLN2WX'."""
    line, group = line.strip().upper(), group.strip().upper()
    if len(line) != 1 or line not in LINES:
        raise ValueError("The bulletin line is one character, 0–9 or A–Z")
    if not GROUP_RE.fullmatch(group):
        raise ValueError("The group is up to five letters or digits")
    if group and not line.isdigit():
        raise ValueError("A group bulletin has a digit (BLN0–BLN9)")
    return f"BLN{line}{group}"


# the weather service's statements, the full text of an alert (aprs-is.net/wx): SKY and the office's three
# letters, "SKYFWD" (not a callsign: those have a digit after the prefix)
SKY_RE = re.compile(r"SKY[A-Z]{3}")


def kind_of(addr: str) -> str:
    """'bulletin', 'announcement', 'group', 'nws' or '' (not a bulletin)."""
    addr = addr.strip().upper()
    if addr.startswith("NWS-") or addr.startswith("NWS_") or SKY_RE.fullmatch(addr):
        return "nws"
    if not addr.startswith("BLN") or len(addr) < 4 or addr[3] not in LINES:
        return ""
    if len(addr) > 4:
        return "group" if addr[3].isdigit() and GROUP_RE.fullmatch(addr[4:]) else ""
    return "bulletin" if addr[3].isdigit() else "announcement"


def from_packet(packet: dict[str, Any]) -> dict[str, Any] | None:
    """A received bulletin as {"from", "addressee", "kind", "line", "group", "text"}, or None."""
    fmt = packet.get("format")
    if fmt in ("bulletin", "announcement", "group-bulletin"):
        line = str(packet.get("bid") or packet.get("aid") or "")
        group = str(packet.get("identifier") or "").strip().upper()
        if not line:
            return None
        addr = f"BLN{line}{group}"
    elif fmt == "message" and kind_of(packet.get("addresse") or "") == "nws":
        addr, line, group = nws_addressee(packet["addresse"]), "", ""
    else:
        return None
    sender = str(packet.get("from") or "").upper()
    text = aprs.fix_mojibake(str(packet.get("message_text") or "")).strip()
    if not sender or not text:
        return None
    alert = nwsalert.parse(addr, text, packet.get("received_at")) if kind_of(addr) == "nws" else None
    text = re.sub(r"\{[A-Za-z0-9]{1,5}\}?$", "", text).rstrip()  # a message number some senders add anyway
    item = {"from": sender, "addressee": addr, "kind": kind_of(addr), "line": line, "group": group, "text": text}
    if alert:
        item["alert"] = alert
        item["key"] = f"{addr}|{nwsalert.key(alert)}"
    return item


def nws_addressee(addr: str) -> str:
    """NWS_WARN and NWS-WARN are one: the same alerts reach APRS-IS in both forms (the underscore marks the
    compressed area list, which is read either way), so they are kept as one, NWS-WARN."""
    addr = addr.strip().upper()
    return "NWS-" + addr[4:] if addr.startswith("NWS_") else addr


def key_of(entry: dict[str, Any]) -> str:
    """What tells one bulletin of a sender from another: the addressee (a weather alert: its kind and areas too)."""
    return entry.get("key") or entry["addressee"]


def ended(entry: dict[str, Any], now: float) -> bool:
    """A weather alert whose end time has passed."""
    ends = (entry.get("alert") or {}).get("ends")
    return bool(ends) and ends <= now


def _about(entry: dict[str, Any], now: float) -> str:
    """A weather alert in one line for the log: sender, addressee, kind, areas, when it ends, when last heard."""
    alert = entry.get("alert") or {}
    ends = alert.get("ends")
    return (f"{entry.get('from')} {entry.get('addressee')} {alert.get('kind', '') or '-'} "
            f"{len(alert.get('areas', ()))} areas, ends "
            f"{time.strftime('%d %H:%MZ', time.gmtime(ends)) + (' (guessed)' if alert.get('guessed') else '') if ends else '-'}"
            f", heard {int((now - entry.get('last', entry.get('time', now))) // 60)} min ago, now "
            f"{time.strftime('%d %H:%M:%SZ', time.gmtime(now))}")


class Board:
    """The bulletins heard (one per sender and addressee: the newest text) and our own, still going out."""

    def __init__(self) -> None:
        self.heard: list[dict[str, Any]] = []
        self.mine: list[dict[str, Any]] = []
        # the weather alerts' cancels heard (the cancel's alert, its sender, until when it counts): a copy of
        # the alert heard later (senders repeat them) must not bring a cancelled area back
        self.cancels: list[dict[str, Any]] = []

    # ─── heard ───────────────────────────────────────────────────────────

    def add(self, item: dict[str, Any], now: float, via: str, km: float | None = None) -> dict[str, Any] | None:
        """A bulletin heard; returns the entry when it is new or its text changed (worth showing), else None
        (a repeat: only its time moves). A weather alert's cancel ends the alerts it names in its areas (the
        alert leaves the board when none of its areas is left); an alert heard after its cancel keeps only
        the areas not cancelled (None when there are none)."""
        alert = item.get("alert")
        if alert and alert.get("level") == "cancel":
            self._cancel(item, now)
        elif alert and alert.get("areas"):
            left = self._not_cancelled(item["from"], alert)
            if not left:
                return None  # all its areas cancelled already: a late copy
            if left != alert["areas"]:
                alert = {**alert, "areas": left}
                item = {**item, "alert": alert}  # its key stays the full one: its next copies find it
        for e in self.heard:
            if e["from"] == item["from"] and key_of(e) == key_of(item):
                e["last"], e["count"] = now, e.get("count", 1) + 1
                if via == "radio":
                    e["via"] = "radio"  # heard by radio once: it is local
                if km is not None:
                    e["km"] = km
                if e["text"] == item["text"]:
                    return None
                e.update(text=item["text"], time=now, read=False)
                if alert:
                    e["alert"] = alert
                self.heard.remove(e)
                self.heard.append(e)
                return e
        entry = {**item, "time": now, "last": now, "count": 1, "via": via, "read": False}
        if km is not None:
            entry["km"] = km
        self.heard.append(entry)
        if entry.get("kind") == "nws":
            _LOGGER.info("Weather alert in: %s", _about(entry, now))
        del self.heard[:-MAX_KEPT]
        return entry

    def _cancel(self, item: dict[str, Any], now: float) -> None:
        cancel = item["alert"]
        self.cancels.append({"from": item["from"], "alert": cancel,
                             "until": max(cancel.get("ends") or 0, now + nwsalert.NO_END_LASTS)})
        keep = []
        for e in self.heard:
            alert = e.get("alert")
            if alert and e["from"] == item["from"] and nwsalert.cancels(cancel, alert):
                left = [a for a in alert["areas"] if a not in cancel["areas"]]
                if not left:
                    _LOGGER.info("Weather alert cancelled: %s", _about(e, now))
                    continue  # all its areas cancelled: off the board
                e["alert"] = {**alert, "areas": left}
            keep.append(e)
        self.heard = keep

    def _not_cancelled(self, sender: str, alert: dict[str, Any]) -> list[str]:
        gone = {a for c in self.cancels if c["from"] == sender and nwsalert.cancels(c["alert"], alert)
                for a in c["alert"]["areas"]}
        return [a for a in alert["areas"] if a not in gone]

    def expire(self, now: float) -> bool:
        keep = [e for e in self.heard if now - e.get("last", e.get("time", 0)) < KEEP_SECONDS.get(e.get("kind"), 43200)
                and not ended(e, now)]
        if len(keep) != len(self.heard):
            for e in self.heard:
                if e.get("kind") == "nws" and not any(k is e for k in keep):
                    _LOGGER.info("Weather alert expired (%s): %s", "ended" if ended(e, now) else "not heard again",
                                 _about(e, now))
        changed = len(keep) != len(self.heard)
        self.heard = keep
        mine = [m for m in self.mine if m.get("until", 0) > now]
        changed |= len(mine) != len(self.mine)
        self.mine = mine
        self.cancels = [c for c in self.cancels if c.get("until", 0) > now]
        return changed

    def remove(self, sender: str, addr: str, key: str | None = None) -> None:
        """That sender's bulletin to `addr` (`key`: only that weather alert)."""
        if addr.upper().startswith("NWS"):
            _LOGGER.info("Weather alert deleted: %s %s %s", sender, addr, key or "")
        self.heard = [e for e in self.heard if not (e["from"] == sender and e["addressee"] == addr
                                                    and (key is None or key_of(e) == key))]

    @staticmethod
    def shown(entry: dict[str, Any], km_limit: int) -> bool:
        """On the board with this distance limit (0 = all): heard by radio – near by nature – or the sender
        known to be within the limit. A weather alert from a sender with no known position: shown (where it is
        are its areas)."""
        if not km_limit or entry.get("via") == "radio":
            return True
        km = entry.get("km")
        if km is None and entry.get("kind") == "nws":
            return True
        return km is not None and km <= km_limit

    def unread(self, km_limit: int) -> int:
        return sum(1 for e in self.heard if not e.get("read") and self.shown(e, km_limit))

    def mark_read(self, which: Callable[[dict[str, Any]], bool] | None = None) -> bool:
        """All read, or those `which` picks (the weather alerts, or the rest)."""
        changed = False
        for e in self.heard:
            if not e.get("read") and (which is None or which(e)):
                e["read"], changed = True, True
        return changed

    # ─── ours ────────────────────────────────────────────────────────────

    def start(self, addr: str, text: str, via: str, hours: float, now: float) -> dict[str, Any]:
        """Our bulletin, from now for `hours` (replaces ours with the same addressee)."""
        text = aprs.clean_text(text, MAX_TEXT).strip()
        if not text:
            raise ValueError("The bulletin has no text")
        if not 0 < hours <= 7 * 24:
            raise ValueError("Hours out of range")
        self.mine = [m for m in self.mine if m["addressee"] != addr]
        entry = {"addressee": addr, "kind": kind_of(addr), "text": text, "via": via, "created": now,
                 "until": now + hours * 3600, "sent": 0, "next": now, "last_sent": None}
        self.mine.append(entry)
        return entry

    def stop(self, addr: str) -> None:
        self.mine = [m for m in self.mine if m["addressee"] != addr]

    def due(self, now: float) -> list[dict[str, Any]]:
        return [m for m in self.mine if m["next"] <= now < m["until"]]

    @staticmethod
    def gap(entry: dict[str, Any]) -> float:
        """Seconds to the next copy after `entry["sent"]` copies."""
        n = entry["sent"]
        if n - 1 < len(FIRST_GAPS):
            return FIRST_GAPS[max(0, n - 1)]
        return STEADY_GAP["announcement" if entry.get("kind") == "announcement" else "bulletin"]

    def sent(self, entry: dict[str, Any], now: float) -> None:
        entry["sent"] += 1
        entry["last_sent"] = now
        entry["next"] = now + self.gap(entry)

    def failed(self, entry: dict[str, Any], now: float) -> None:
        """Not sent (transmitting off, the limit): tried again in a minute."""
        entry["next"] = now + 60

    # ─── storage ─────────────────────────────────────────────────────────

    def state(self) -> dict[str, Any]:
        return {"heard": list(self.heard), "mine": list(self.mine), "cancels": list(self.cancels)}

    def load(self, stored: dict[str, Any] | None, now: float | None = None) -> None:
        stored = stored or {}
        self.heard = []
        for e in stored.get("heard", []):
            if not (isinstance(e, dict) and e.get("from")):
                continue
            if e.get("kind") == "nws":
                if str(e.get("addressee", "")).upper().startswith("NWS_"):
                    # kept twice by the first versions (NWS_WARN and NWS-WARN): one, as heard now
                    addr = nws_addressee(e["addressee"])
                    e = {**e, "addressee": addr}
                    if e.get("alert"):
                        e["key"] = f"{addr}|{nwsalert.key(e['alert'])}"
                if any(o["from"] == e["from"] and key_of(o) == key_of(e) for o in self.heard):
                    continue
            self.heard.append(e)
        self.mine = [m for m in stored.get("mine", []) if isinstance(m, dict) and m.get("addressee")]
        self.cancels = [c for c in stored.get("cancels", []) if isinstance(c, dict) and c.get("from")
                        and isinstance(c.get("alert"), dict)]
        self.expire(time.time() if now is None else now)
