"""Weather service alerts sent as APRS messages (NWS-WARN, NWS-WATCH, …): what they say and where.

The US National Weather Service's alerts go out on APRS (WXSVR and the like) as messages to "NWS-" plus a
level, the text: when it ends, what it is, then the areas it covers –

    HUNTOR>APRS::NWS-WARN :061930z,TORNADO,ALC043,ALC095{H00AA

- the end: ddhhmmz, day and time in UTC (the month: the nearest one to when it was heard). Some alerts come
  without it: they last a day from when they were heard (as in Xastir), and say so ("guessed");
- the kind: TORNADO, SEVERE_THUNDERSTORM, WINTER_STORM, … (underscores for spaces);
- the areas: a state, C (county) or Z (forecast zone, also marine and fire zones), a number. Written plain
  (AL_C043), compressed (ALC043), with ranges and lists (ARZ003>007-012 = ARZ003 … ARZ007 and ARZ012;
  AL_C043>C045 too). The numbers may come without their leading zeros, and one list may go on into another
  state (aprs-is.net/wx: COZ91-92-KSZ27>29-41-42, TXC67-183-203-315-459-LAC17). Every area of every field
  is kept.

The level is the addressee's: WARN and CIVIL (red), WATCH (yellow), ADVIS (blue), CANCL, TEST; a kind
with CANCEL in it is a cancel too (NWS-ADVIS …,WIND_ADVIS_CANCEL,…). A cancel ends the alerts it names: the
same sender and areas, and the same first four characters of the message number ({H00AA and its cancel
{H00AC) – the kind of a cancel often differs from its alert's (WIND, WIND_ADVIS_CANCEL), so it is not
compared unless there is no message number (see `cancels`).
"""

from __future__ import annotations

import calendar
import re
import time
from typing import Any

PREFIXES = ("NWS-", "NWS_", "SKY", "CWA", "BOM")
# the addressee's level: its first letters (senders cut it to fit the nine characters)
LEVELS = (("WARN", "warn"), ("CIVI", "warn"), ("WATC", "watch"), ("ADVI", "advisory"), ("CANC", "cancel"),
          ("TEST", "test"))
MAX_RANGE = 200  # one range covers at most this many areas (a typo must not make thousands)
END_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})z$", re.IGNORECASE)
# one step of an area list: "-" (another area) or ">" (up to this one), then a number – with a new state and
# kind before it ("KSZ27", "KS_Z27"), with a kind alone ("C045": AL_C043>C045), or bare ("29")
AREA_RE = re.compile(r"([>-]?)(?:([A-Z]{2})_?([A-Z])|([A-Z]))?(\d{1,3})")
SEQ_RE = re.compile(r"\{([A-Za-z0-9]{1,5})\}?\s*$")
KIND_RE = re.compile(r"^[A-Z0-9_]{2,40}$")
NO_END_LASTS = 24 * 3600  # an alert without its end time: a day from when it was heard


# Where the NWS alerts are for (rough boxes: the states, Alaska, Hawaii, Puerto Rico, Guam and the islands
# around, and some 500 km of sea and Canada around them): a station elsewhere does not ask APRS-IS for them.
US_BOXES = ((17.0, 55.0, -130.0, -60.0),  # the lower 48, Puerto Rico and the Virgin Islands
            (50.0, 73.0, -180.0, -128.0),  # Alaska
            (50.0, 56.0, 170.0, 180.0),  # the Aleutians west of 180°
            (16.0, 25.0, -162.0, -152.0),  # Hawaii
            (11.0, 22.0, 142.0, 148.0),  # Guam and the Northern Marianas
            (-16.0, -12.0, -173.0, -168.0))  # American Samoa


def near_us(lat: float, lon: float) -> bool:
    """In or near the US, where its weather service's alerts are worth asking for."""
    return any(s <= lat <= n and w <= lon <= e for s, n, w, e in US_BOXES)


def is_alert(addressee: str) -> bool:
    return addressee.strip().upper().startswith(PREFIXES)


def level_of(addressee: str) -> str:
    """'warn', 'watch', 'advisory', 'cancel', 'test' or '' (not known)."""
    addr = addressee.strip().upper()
    for prefix in PREFIXES:
        if addr.startswith(prefix):
            addr = addr[len(prefix):]
            break
    else:
        return ""
    return next((level for start, level in LEVELS if addr.startswith(start)), "")


def end_time(text: str, now: float) -> float | None:
    """ddhhmmz as a time: on that day of this month, the month before or the next – the nearest to now."""
    m = END_RE.match(text.strip())
    if not m:
        return None
    day, hour, minute = map(int, m.groups())
    if not (1 <= day <= 31 and hour < 24 and minute < 60):
        return None
    t = time.gmtime(now)
    best = None
    for shift in (-1, 0, 1):
        year, month = t.tm_year, t.tm_mon + shift
        if month < 1:
            year, month = year - 1, 12
        elif month > 12:
            year, month = year + 1, 1
        if day > calendar.monthrange(year, month)[1]:
            continue
        when = calendar.timegm((year, month, day, hour, minute, 0))
        if best is None or abs(when - now) < abs(best - now):
            best = when
    return best


def areas_of(field: str) -> list[str]:
    """One field's areas, each as state + type + three digits ('ALC043'); [] when it is not areas."""
    field = field.strip().upper()
    state = kind = ""
    last: int | None = None
    seen: dict[str, None] = {}
    pos = 0
    while pos < len(field):
        m = AREA_RE.match(field, pos)
        if not m or m.end() == pos:
            return []
        sign, new_state, new_kind, kind_only, number = m.groups()
        if (pos == 0) == bool(sign) or (pos == 0 and not new_state):
            return []  # a list starts with a state and goes on with "-" or ">"
        n = int(number)
        if sign == ">":
            if new_state and (new_state, new_kind) != (state, kind) or kind_only and kind_only != kind:
                return []  # a range from one state or kind into another: not an area list
            if last is None or not 0 < n - last <= MAX_RANGE:
                return []  # backwards or huge: not trusted
            numbers = range(last + 1, n + 1)
        else:
            if new_state:
                state, kind = new_state, new_kind
            elif kind_only:
                kind = kind_only
            numbers = (n,)
        for k in numbers:
            seen[f"{state}{kind}{k:03d}"] = None
        last, pos = n, m.end()
    return list(seen)


def parse(addressee: str, text: str, now: float | None = None) -> dict[str, Any] | None:
    """An alert as {"level", "kind", "ends", "guessed", "areas", "seq"}, or None (not to NWS-…, or not in this
    form). "guessed": no end time was given ("ends" a day from now); "areas" may be empty (none given: the
    alert is for no area we can draw)."""
    if not is_alert(addressee):
        return None
    now = time.time() if now is None else now
    seq = ""
    m = SEQ_RE.search(text)
    if m:
        seq, text = m.group(1), text[:m.start()]
    fields = [f.strip() for f in text.split(",")]
    if not fields or not fields[0]:
        return None
    ends, guessed = end_time(fields[0], now), False
    if ends is None:  # no end time: the fields one to the left (as Xastir reads them)
        if not KIND_RE.match(fields[0].upper()) and not areas_of(fields[0]):
            return None  # not an alert's text at all
        fields, ends, guessed = ["", *fields], now + NO_END_LASTS, True
    kind = fields[1].upper() if len(fields) > 1 and not areas_of(fields[1]) else ""
    areas: dict[str, None] = {}
    for field in fields[2 if kind else 1:]:
        for area in areas_of(field):
            areas[area] = None
    level = level_of(addressee)
    if "CANCL" in kind or "CANCEL" in kind:
        level = "cancel"
    return {"level": level, "kind": kind, "ends": ends, "guessed": guessed, "areas": list(areas), "seq": seq}


def cancels(cancel: dict[str, Any], alert: dict[str, Any]) -> bool:
    """Does this cancel (of the same sender) end this alert in the areas they share? The same first four
    characters of the message number; with no number on either, the same kind (or the cancel's kind starting
    with the alert's: WIND → WIND_ADVIS_CANCEL)."""
    if alert.get("level") == "cancel" or not set(cancel.get("areas", ())) & set(alert.get("areas", ())):
        return False
    a, b = cancel.get("seq", ""), alert.get("seq", "")
    if a and b:
        return a[:4].upper() == b[:4].upper()
    ck, ak = cancel.get("kind", ""), alert.get("kind", "")
    return bool(ak) and (ck == ak or ck.startswith(ak + "_"))


def kind_text(kind: str) -> str:
    """'SEVERE_THUNDERSTORM' → 'Severe thunderstorm'."""
    return kind.replace("_", " ").strip().capitalize()


def key(alert: dict[str, Any]) -> str:
    """The same alert whatever its level (a warning and its cancel): kind and areas."""
    return f"{alert.get('kind', '')}|{','.join(sorted(alert.get('areas', [])))}"
