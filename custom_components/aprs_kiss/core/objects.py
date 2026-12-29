"""Our own APRS objects (APRS 1.01, chapter 11): a place sent under its own name – a repeater, an event,
a meeting point – that others see on their maps as "object of OUR-CALL".

  ;NAME_____*DDHHMMzDDMM.mmN/DDDMM.mmEsComment       a live object (the name padded to 9 characters)
  ;NAME_____*…                                       '_' instead of '*': killed, it goes off the maps

Nobody confirms an object, so it is repeated: soon after it is made or changed, then at a steady rate. A killed
one is sent a few times more so that the stations which missed the first copy drop it too. A switched-off one
goes out as killed the same way, but stays in our list with all it says, to be switched on again.
An area object (APRS12c ch. 11, aprs_kiss_core.area) has the symbol '\\l' and its shape right after it:
  ;NAME_____*DDHHMMzDDMM.mmN\\DDDMM.mmEl710/310Comment
Any station may take an object over by sending the same name (APRS12c ch. 11): ours then stops, quietly – a kill
would take the other station's off the maps too – and stays in our list, switched off, with who has it now.
An object may have dates: it goes out only from `start` and is switched off by itself at `until` (both optional).
"""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Any

from . import aprs
from . import area as area_mod

NAME_MAX = 9
COMMENT_MAX = aprs.MAX_COMMENT  # the frequency, tone and offset count in it
MINUTES = (5, 10, 15, 30, 60, 120)  # how often ours go out (picked when making one)
MIN_RADIO_MINUTES = 10  # more often only over the internet: on the radio channel everybody shares it
DEFAULT_MINUTES = 30
FIRST_GAPS = (60, 300)  # the copies right after a change, for those who missed the first one (seconds)
KILL_GAPS = (60, 300)  # a killed object: sent again after these gaps, then forgotten
MAX_OBJECTS = 20
_TYPOGRAPHY = str.maketrans({"–": "-", "—": "-", "„": '"', "“": '"', "”": '"', "‚": "'", "‘": "'", "’": "'",
                             "…": "...", "°": " ", "\u00a0": " "})
_NAME_OK = re.compile(r"[\x20-\x7e]+")


def plain(text: str) -> str:
    """Without accents ('Plzeň' → 'Plzen'): an object goes out in ASCII, and others' radios and maps show that."""
    text = unicodedata.normalize("NFKD", (text or "").translate(_TYPOGRAPHY))
    return "".join(c for c in text if not unicodedata.combining(c) and " " <= c <= "~")


def clean_name(name: str) -> str:
    """The name as sent: printable ASCII (accents dropped), no '|' or '~', at most 9 characters (no spaces at its
    ends)."""
    name = plain(name).strip()
    if not name:
        raise ValueError("The object has no name")
    if len(name) > NAME_MAX:
        raise ValueError(f"The name is at most {NAME_MAX} characters")
    if not _NAME_OK.fullmatch(name) or any(c in name for c in "|~"):
        raise ValueError("The name may only have letters without accents, digits and simple characters")
    return name


def frequency_text(mhz: float | None, tone: float | None = None, offset_khz: float | None = None) -> str:
    """APRS frequency spec, the way maps and radios read it: '145.600MHz T088 -060' (the tone in Hz, the
    offset in tens of kHz with its sign). '' without a frequency."""
    if not mhz:
        return ""
    if not 0.1 <= mhz < 10000:
        raise ValueError("Frequency out of range")
    out = f"{mhz:07.3f}MHz"
    if tone:
        if not 60 <= tone <= 260:
            raise ValueError("Tone out of range")
        out += f" T{round(tone):03d}"
    elif offset_khz:
        out += " Toff"
    if offset_khz:
        tens = round(abs(offset_khz) / 10)
        if tens > 999:
            raise ValueError("Offset out of range")
        out += f" {'+' if offset_khz > 0 else '-'}{tens:03d}"
    return out


def comment_text(entry: dict[str, Any]) -> str:
    """What follows the symbol: the frequency spec (if any), then the comment, at most 43 characters (an area's
    36, after its 7-byte extension; a line's corridor counts in them)."""
    freq = frequency_text(entry.get("mhz"), entry.get("tone"), entry.get("offset_khz"))
    room = comment_room(entry)
    text = aprs.clean_text(plain(entry.get("comment") or ""), room)
    return aprs.clean_text(f"{freq} {text}" if freq and text else freq or text, room)


def area_of(entry: dict[str, Any]) -> area_mod.Area | None:
    return area_mod.Area.from_dict(entry.get("area"))


def comment_room(entry: dict[str, Any]) -> int:
    """How long the comment may be: 43, or what an area's extension leaves of 43 (36, less a corridor)."""
    a = area_of(entry)
    return COMMENT_MAX if a is None else COMMENT_MAX - len(a.ext())


def info(name: str, lat: float, lon: float, symbol: str = "/r", comment: str = "", alive: bool = True,
         now: float | None = None) -> str:
    """The information field of an object report, timestamped in UTC (day, hour, minute)."""
    pos = aprs.position(lat, lon, symbol, "", messaging=False)[1:]  # 'DDMM.mmN/DDDMM.mmEs'
    stamp = time.strftime("%d%H%Mz", time.gmtime(time.time() if now is None else now))
    return f";{clean_name(name).ljust(NAME_MAX)}{'*' if alive else '_'}{stamp}{pos}{aprs.clean_text(plain(comment), COMMENT_MAX)}"


WX_SYMBOL = "/_"


def entry_info(entry: dict[str, Any], now: float | None = None, wx: str | None = None) -> str:
    """The object's information field. A weather object (`wx_file`) carries `wx`, the weather line read from its
    file, right after the symbol, then its comment (the weather does not count in the comment's 43 characters)."""
    alive = not (entry.get("killed") or entry.get("off") or entry.get("retract"))
    text = comment_text(entry)
    if entry.get("wx_file") and wx:
        text = f"{wx}{text}"
        pos = aprs.position(entry["lat"], entry["lon"], WX_SYMBOL, "", messaging=False)[1:]
        stamp = time.strftime("%d%H%Mz", time.gmtime(time.time() if now is None else now))
        return f";{clean_name(entry['name']).ljust(NAME_MAX)}{'*' if alive else '_'}{stamp}{pos}{text}"
    a = area_of(entry)
    if a is not None:  # the symbol '\l', the shape right after it (the comment's room already made for it)
        pos = aprs.position(entry["lat"], entry["lon"], area_mod.SYMBOL, "", messaging=False)[1:]
        stamp = time.strftime("%d%H%Mz", time.gmtime(time.time() if now is None else now))
        return f";{clean_name(entry['name']).ljust(NAME_MAX)}{'*' if alive else '_'}{stamp}{pos}{a.ext()}{text}"
    return info(entry["name"], entry["lat"], entry["lon"], entry["symbol"], text, alive=alive, now=now)


class Objects:
    """Our objects: the live ones going out at their rate, and the killed ones until their last copy."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def load(self, stored: Any) -> None:
        self.items = [dict(e) for e in stored if isinstance(e, dict) and e.get("name")] if isinstance(stored, list) else []

    def state(self) -> list[dict[str, Any]]:
        return [dict(e) for e in self.items]

    def live(self) -> list[dict[str, Any]]:
        return [e for e in self.items if not e.get("killed")]

    def on(self) -> list[dict[str, Any]]:
        """Ours that are switched on (going out)."""
        return [e for e in self.live() if not e.get("off")]

    def get(self, name: str) -> dict[str, Any] | None:
        name = (name or "").strip()
        return next((e for e in self.live() if e["name"] == name), None)

    def put(self, name: str, lat: float, lon: float, symbol: str = "/r", comment: str = "", *,
            mhz: float | None = None, tone: float | None = None, offset_khz: float | None = None,
            via: str = "both", minutes: int = DEFAULT_MINUTES, now: float | None = None,
            replaces: str | None = None, start: float | None = None, until: float | None = None,
            off: bool = False, wx_file: str | None = None, area: dict[str, Any] | None = None) -> dict[str, Any]:
        """A new object, or one of ours changed (the same name, or `replaces` when it was renamed: the old name is
        killed then). `start`/`until` (epoch seconds, optional): when it goes on and off the air. `wx_file`: a
        weather object, its weather read from that WXNOW.TXT each time it goes out (the symbol is then '/_').
        `area`: an area object (aprs_kiss_core.area.Area.as_dict()), the symbol then '\\l'.
        Checked here: a wrong value raises ValueError before anything is sent."""
        now = time.time() if now is None else now
        name = clean_name(name)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Position out of range")
        if len(symbol or "") != 2:
            raise ValueError("Symbol must be two characters: table and code")
        if minutes not in MINUTES:
            raise ValueError("Interval out of range")
        if minutes < MIN_RADIO_MINUTES and via != "internet":
            raise ValueError(f"More often than every {MIN_RADIO_MINUTES} minutes only over the internet")
        frequency_text(mhz, tone, offset_khz)  # checks them
        wx_file = (wx_file or "").strip() or None
        if wx_file:
            symbol = WX_SYMBOL
        shape = None
        if area is not None:
            shape = area_mod.Area.from_dict(area)
            if shape is None or wx_file:
                raise ValueError("Not an area")
            symbol = area_mod.SYMBOL
        if until and until <= now:
            raise ValueError("The end date has passed")
        if start and until and until <= start:
            raise ValueError("The end comes before the start")
        old = self.get(name)
        replacing = self.get(replaces) if replaces and replaces.strip() != name else None
        if old is None and replacing is None and len(self.live()) >= MAX_OBJECTS:
            raise ValueError(f"At most {MAX_OBJECTS} objects")
        room = COMMENT_MAX if shape is None else COMMENT_MAX - len(shape.ext())
        entry = {"name": name, "lat": round(lat, 6), "lon": round(lon, 6), "symbol": symbol,
                 "comment": aprs.clean_text(plain(comment or ""), room), "mhz": mhz or None, "tone": tone or None,
                 "offset_khz": offset_khz or None, "via": via, "minutes": minutes,
                 "created": old["created"] if old else now, "sent": 0, "next": max(now, start or 0),
                 "last_sent": None, "step": 0, "start": start or None, "until": until or None,
                 "on_air": bool(old and old.get("on_air"))}
        if wx_file:
            entry["wx_file"] = wx_file
        if shape is not None:
            entry["area"] = shape.as_dict()
        if off:  # kept switched off: off the maps if it was out, else quiet
            entry.update(off=True, next=now if entry["on_air"] else None)
        elif entry["next"] > now and entry["on_air"]:  # out already, now to start later: off the maps till then
            entry.update(retract=True, next=now)
        self.items = [e for e in self.items if e["name"] != name]  # a killed one with this name comes back to life
        self.items.append(entry)
        if replaces and replaces.strip() != name:
            self.kill(replaces, now)
        return entry

    def switch(self, name: str, on: bool, now: float | None = None) -> dict[str, Any] | None:
        """Switched on: out again at once (soon after, then at its rate). Off: out as killed a few times, then
        quiet, kept in the list."""
        now = time.time() if now is None else now
        entry = self.get(name)
        if entry is None or bool(entry.get("off")) == (not on):
            return entry
        if on and entry.get("until") and entry["until"] <= now:
            raise ValueError("The end date has passed")
        entry.update(off=not on, next=max(now, entry.get("start") or 0) if on else now, step=0)
        entry.pop("retract", None)
        entry.pop("fails", None)
        entry.pop("ended", None)
        entry.pop("taken_kill", None)
        entry.pop("taken_by", None)  # on again: we take it back, the other station is the one to stop
        if not on and not entry.get("on_air"):
            entry["next"] = None  # never went out (its start still to come): nothing to take off the maps
        return entry

    def waiting(self, entry: dict[str, Any], now: float | None = None) -> bool:
        """Switched on, its start still to come."""
        now = time.time() if now is None else now
        return not entry.get("off") and bool(entry.get("start")) and entry["start"] > now

    def take_over(self, name: str, by: str, killed: bool = False) -> dict[str, Any] | None:
        """Another station sent an object of this name, live or killed: ours stops, its kill copies too (after a
        kill nobody has it, and `taken_kill` says so). Returns ours when that
        changed it; None: no such one, quiet already, or not on the air yet (then ours is the one to take over)."""
        entry = next((e for e in self.items if e["name"] == name), None)
        if entry is None or entry.get("next") is None:
            return None
        gone = entry.get("killed") or entry.get("off") or entry.get("retract")
        if not gone and not entry.get("on_air"):
            return None
        entry.update(off=True, next=None, on_air=False, step=0, taken_by=by,
                     taken_kill=killed)  # sent() sees it if a copy is going out
        entry.pop("retract", None)
        entry.pop("fails", None)
        if entry.get("killed"):
            self.forget(name)
        return entry

    def holder(self, name: str, by: str, killed: bool) -> dict[str, Any] | None:
        """Ours, stopped by another station before: who sent that name last, and whether as killed. Returns ours
        when that is news."""
        entry = self.get(name)
        if entry is None or not entry.get("taken_by"):
            return None
        if (entry["taken_by"], bool(entry.get("taken_kill"))) == (by, killed):
            return None
        entry.update(taken_by=by, taken_kill=killed)
        return entry

    def expire(self, now: float) -> list[dict[str, Any]]:
        """Ours past their end: switched off (going out as killed, then quiet). Returns them."""
        ended = []
        for e in self.live():
            if not e.get("off") and e.get("until") and e["until"] <= now:
                e.update(off=True, ended=True, next=now if e.get("on_air") else None, step=0)
                e.pop("retract", None)
                ended.append(e)
        return ended

    def kill(self, name: str, now: float | None = None) -> dict[str, Any] | None:
        """Ours goes off the maps: sent as killed now, then a few times more."""
        entry = self.get(name)
        if entry is None:
            return None
        if entry.get("off") and entry.get("next") is None:  # switched off and gone from the maps: just forget it
            self.forget(entry["name"])
            return entry
        entry.update(killed=True, next=time.time() if now is None else now, step=0)
        entry.pop("retract", None)
        return entry

    def forget(self, name: str) -> None:
        self.items = [e for e in self.items if e["name"] != name]

    def due(self, now: float) -> list[dict[str, Any]]:
        return [e for e in self.items if e.get("next") is not None and e["next"] <= now]

    def sent(self, entry: dict[str, Any], now: float) -> None:
        """One copy went out: when the next one is due (a killed object's last copy: forgotten)."""
        entry["sent"] += 1
        entry["last_sent"] = now
        if entry.get("taken_by"):
            return  # taken over while this copy was going out: it was the last
        gone = entry.get("killed") or entry.get("off") or entry.get("retract")
        entry["on_air"] = not gone
        step = entry.get("step", 0)
        gaps = KILL_GAPS if gone else FIRST_GAPS
        if step < len(gaps):
            entry["next"] = now + gaps[step]
            entry["step"] = step + 1
        elif entry.get("killed"):
            self.forget(entry["name"])
        elif entry.get("off"):
            entry["next"] = None  # off the maps: quiet until switched on
        elif entry.get("retract"):  # off the maps: back at its start
            entry.pop("retract")
            entry.update(next=max(now, entry.get("start") or now), step=0)
        else:
            entry["next"] = now + entry["minutes"] * 60

    def failed(self, entry: dict[str, Any], now: float) -> None:
        """Not sent (transmitting off, the internet down): tried again in a minute. A killed one is given up
        after half an hour of that (it stays on other maps only until they drop old objects)."""
        if entry.get("taken_by"):
            return
        entry["next"] = now + 60
        if entry.get("killed") or entry.get("off"):
            entry["fails"] = entry.get("fails", 0) + 1
            if entry["fails"] >= 30:
                if entry.get("killed"):
                    self.forget(entry["name"])
                else:
                    entry["next"] = None

    def resume(self, now: float) -> None:
        """After a start: ours go out again soon (others' maps may have dropped them meanwhile)."""
        for e in self.items:
            if e.get("next") is not None and not self.waiting(e, now):
                e["next"] = min(e["next"], now + 20)


_DAY_DMY = re.compile(r"(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?\s*(\d{2,4})?")
_DAY_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")


def parse_day(text: str | None, end: bool = False, today: float | None = None) -> float | None:
    """A day typed as '10.5.2027', '10. 5. 27', '10.5.' (this year) or '2027-05-10' → its start in local time
    (epoch seconds); with `end` the start of the next day (the object goes out the whole day). '' → None."""
    import datetime as dt  # noqa: PLC0415

    text = (text or "").strip()
    if not text:
        return None
    if m := _DAY_ISO.fullmatch(text):
        y, mo, d = (int(x) for x in m.groups())
    elif m := _DAY_DMY.fullmatch(text):
        d, mo = int(m[1]), int(m[2])
        y = int(m[3]) if m[3] else dt.date.fromtimestamp(time.time() if today is None else today).year
        if y < 100:
            y += 2000
    else:
        raise ValueError("Not a date")
    day = dt.date(y, mo, d)  # ValueError for 31.2.
    try:
        if end:
            day += dt.timedelta(days=1)
        return dt.datetime(day.year, day.month, day.day).timestamp()
    except (OverflowError, OSError):
        raise ValueError("Date out of range") from None


def day_text(ts: float | None, end: bool = False, iso: bool = False) -> str:
    """The day of `ts` as typed: '10.5.2027' (or '2027-05-10'); for an end, the last day it goes out."""
    import datetime as dt  # noqa: PLC0415

    if not ts:
        return ""
    day = dt.datetime.fromtimestamp(ts - (1 if end else 0)).date()
    return day.isoformat() if iso else f"{day.day}.{day.month}.{day.year}"
