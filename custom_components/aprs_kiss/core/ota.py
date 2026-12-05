"""APRS On The Air (aprsota.org): ops run through the OTA messaging bot.

A host sends "HOST <description>" to OTA (over the radio: the bot checks it), beacons within 5 minutes and is
on the air for 60 minutes (STAY adds 30, at most 2 hours; DONE ends it). A chaser sends "CHASE <host> <text>",
beacons within 5 minutes; the bot relays "DE <chaser> <grid> <text>" to the host, who confirms with
"QSL <chaser> <text>" (by radio too), relayed back as "DE <host> QSL <text>".

The bot also answers in machine forms, one record per message, fields split by spaces, "_" for nothing:
  CQ! 1/2 5 OK1ABC-7 JO70fc 12 OK2XYZ-9 JN89ab 45 …  (page/pages, ops on the air, station grid minutes-left …)
  INFO! OK1ABC-7 DESC hill op                       (the description, before the record)
  INFO! OK1ABC-7 JO70fc 22 5 3 5 50.0542 14.5250    (grid, minutes left, QSOs, chasing, points, lat, lon)
  INFO! OK1DEF NIL                                  (not hosting)
  CHASERS! 1/1 2 OK2XYZ-9 N0CALL-7                  (waiting on our QSL, longest first)
Every command is rate limited per callsign; a command over its limit gets no answer at all.
See https://aprsota.org/handbook.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

BOT = "OTA"
SITE = "https://aprsota.org"
NOW_URL = f"{SITE}/now"
HELP_URL = f"{SITE}/handbook"
BEACON_PROMPT = "send a position report within"  # after HOST or CHASE: the bot waits for our beacon
OP_MINUTES = 60
MAX_OP_MINUTES = 120

# the rate limits the bot keeps (per callsign, every SSID together): (count, seconds), …
LIMITS: dict[str, tuple[tuple[int, int], ...]] = {
    "CQ": ((1, 180), (3, 900)), "INFO": ((1, 180), (3, 900)), "CHASERS": ((1, 180), (3, 900)),
    "STAY": ((1, 180), (3, 900)), "TIME": ((1, 180), (3, 900)), "HELP": ((1, 180), (3, 900)),
    "CHASE": ((4, 60), (8, 600)), "HOST": ((2, 60), (3, 600)), "PING": ((2, 60), (5, 600)),
    "BLAST": ((4, 600), (8, 3600)), "PLAN": ((2, 60), (3, 600)),
}
SYNONYMS = {"QRV": "HOST", "QRT": "DONE", "QRT?": "TIME", "QRX": "PLAN", "QST": "BLAST", "CANCEL": "UNPLAN"}
RF_ONLY = ("HOST", "QSL")  # the bot takes these only when they came by radio (rule 3: a host is on RF)

_GRID = re.compile(r"^[A-R]{2}\d{2}([A-X]{2})?$", re.IGNORECASE)


def is_bot(call: str) -> bool:
    return call.strip().upper() == BOT


def command_of(text: str) -> str:
    """The command a message to the bot is ("HOST", "CHASE", "CQ"…; "CHASE" for "@OK1ABC …", "" for none)."""
    words = text.upper().split()
    word = words[0] if words else ""
    if word.startswith("@"):
        # "@<chaser> QSL …" is a host's QSL (no rate limit), anything else after "@" a chase
        return "QSL" if len(words) > 1 and words[1] == "QSL" else "CHASE"
    if word != "QRT?":
        word = word.rstrip("!")
    return SYNONYMS.get(word, word)


def base_call(call: str) -> str:
    return call.strip().upper().split("-")[0]


@dataclass
class Op:
    """An op on the air, as CQ! or INFO! told it."""

    station: str
    grid: str | None = None
    minutes: int | None = None  # left when it was heard
    heard: float = 0.0  # when (our clock)
    qsos: int | None = None
    chasing: int | None = None
    points: int | None = None
    lat: float | None = None
    lon: float | None = None
    description: str = ""

    def minutes_left(self, now: float) -> int | None:
        if self.minutes is None:
            return None
        return max(0, self.minutes - int((now - self.heard) // 60))

    @property
    def end(self) -> float | None:
        """When the op goes off the air (our clock), as last heard; None when not known."""
        return None if self.minutes is None or not self.heard else self.heard + self.minutes * 60

    @property
    def url(self) -> str:
        return f"{SITE}/{base_call(self.station)}"


def _null(value: str) -> str | None:
    return None if value in ("_", "") else value


def _int(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None


def _float(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


@dataclass
class Page:
    """One page of a CQ! or CHASERS! answer."""

    number: int
    pages: int
    total: int
    items: list = field(default_factory=list)


def _page_head(words: list[str]) -> tuple[int, int, int] | None:
    if len(words) < 3 or "/" not in words[1]:
        return None
    number, _, pages = words[1].partition("/")
    n, p, total = _int(number), _int(pages), _int(words[2])
    return (n, p, total) if None not in (n, p, total) else None


def parse_cq(text: str, now: float) -> Page | None:
    """'CQ! 1/2 5 OK1ABC-7 JO70fc 12 …' → a page of ops; None for anything else."""
    words = text.split()
    if not words or words[0].upper() != "CQ!":
        return None
    head = _page_head(words)
    if not head:
        return None
    page = Page(*head)
    rest = words[3:]
    for i in range(0, len(rest) - 2, 3):
        station, grid, minutes = rest[i:i + 3]
        page.items.append(Op(station.upper(), _null(grid), _int(minutes), now))
    return page


def parse_chasers(text: str) -> Page | None:
    """'CHASERS! 1/1 2 OK2XYZ-9 N0CALL-7' → a page of stations waiting on our QSL."""
    words = text.split()
    if not words or words[0].upper() != "CHASERS!":
        return None
    head = _page_head(words)
    if not head:
        return None
    return Page(*head, items=[w.upper() for w in words[3:] if "." not in w and w.lower() not in ("more", "at")])


def parse_info(text: str, now: float) -> tuple[str, str, Op | str | None] | None:
    """'INFO! …' → (station, "desc", description) | (station, "op", Op) | (callsign, "nil", None)."""
    words = text.split()
    if len(words) < 3 or words[0].upper() != "INFO!":
        return None
    station = words[1].upper()
    if words[2].upper() == "NIL":
        return station, "nil", None
    if words[2] == "DESC":
        return station, "desc", text.split(" DESC ", 1)[1].strip() if " DESC " in text else ""
    f = words[2:] + ["_"] * 7
    op = Op(station, _null(f[0]), _int(f[1]), now, _int(f[2]), _int(f[3]), _int(f[4]), _float(f[5]), _float(f[6]))
    return station, "op", op


def parse_de(text: str) -> tuple[str, str | None, str, bool] | None:
    """A relay: 'DE OK2XYZ-9 JN89ab hello' (a chaser, to the host) → ("OK2XYZ-9", "JN89ab", "hello", False);
    'DE OK1ABC-7 QSL thx 73' (the host's QSL, to the chaser) → ("OK1ABC-7", None, "thx 73", True)."""
    words = text.strip().split()
    if len(words) < 2 or words[0].upper() != "DE":
        return None
    call = words[1].upper()
    rest = words[2:]
    if rest and rest[0].upper() == "QSL":
        return call, None, " ".join(rest[1:]).strip(), True
    grid = rest[0] if rest and _GRID.match(rest[0]) else None
    return call, grid, " ".join(rest[1 if grid else 0:]).strip(), False


def grid_to_latlon(grid: str | None) -> tuple[float, float] | None:
    """The middle of a Maidenhead locator (4 or 6 characters)."""
    if not grid or not _GRID.match(grid):
        return None
    g = grid.upper()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6:
        lon += (ord(g[4]) - 65) / 12 + 1 / 24
        lat += (ord(g[5]) - 65) / 24 + 1 / 48
    else:
        lon, lat = lon + 1, lat + 0.5
    return lat, lon


class Limiter:
    """The bot's rate limits kept on our side: a command it would not answer is not sent at all."""

    def __init__(self) -> None:
        self.sent: dict[str, list[float]] = {}

    def wait(self, command: str, now: float) -> float:
        """Seconds before the bot takes `command` again (0: now)."""
        limits = LIMITS.get(command)
        if not limits:
            return 0.0
        times = self.sent.get(command, [])
        out = 0.0
        for count, seconds in limits:
            recent = sorted(t for t in times if now - t < seconds)
            if len(recent) >= count:
                out = max(out, recent[-count] + seconds - now)
        return out

    def note(self, command: str, now: float) -> None:
        longest = max((s for _c, s in LIMITS.get(command, ())), default=0)
        self.sent[command] = [t for t in self.sent.get(command, []) if now - t < longest] + [now]


@dataclass
class State:
    """What we are doing on APRS OTA, from what we sent and what the bot answered."""

    hosting: bool = False
    host_until: float = 0.0  # when our op goes off the air unless extended (our clock)
    host_started: float = 0.0
    chasing: str = ""  # the host we called and wait on for the QSL
    chasing_since: float = 0.0  # when the bot said we chase it
    chasers: list[str] = field(default_factory=list)  # relayed to us, waiting on our QSL, longest first
    awaiting_beacon: str = ""  # "HOST" or "CHASE": the bot asked for our position report
    worked: dict[str, float] = field(default_factory=dict)  # hosts whose QSL we got (base call: when)
    op_end: dict[str, float] = field(default_factory=dict)  # each host's op: when it goes off the air, as last heard
    op_since: dict[str, float] = field(default_factory=dict)  # a host's new op began after this (its last one ended)

    def op_heard(self, op: Op) -> None:
        """Note when a host's op ends; an end an hour or more past the last one, heard after that one went by,
        is a new op (a STAY adds at most an hour to the same op: 60 minutes to 120)."""
        end = op.end
        if end is None:
            return
        key = base_call(op.station)
        last = self.op_end.get(key)
        if last is not None and op.heard > last and end - last >= (MAX_OP_MINUTES - OP_MINUTES - 1) * 60:
            self.op_since[key] = last
        self.op_end[key] = end

    def has_worked(self, station: str, now: float, op: Op | None = None) -> bool:
        """We have this host's QSL from the op it has on the air now: a chaser scores once per op, and again in
        the host's next op. An op runs 60 minutes (STAY: up to 120), so a QSL more than 120 minutes before its
        end was in an earlier op, one within its last 60 minutes in this one; between, unless we saw the
        earlier op end, it counts as this one. Without the op's end: the last two hours."""
        key = base_call(station)
        when = self.worked.get(key)
        if when is None:
            return False
        end = op.end if op is not None else None
        if end is None:
            return now - when < MAX_OP_MINUTES * 60
        if when < end - MAX_OP_MINUTES * 60:
            return False
        if when >= end - OP_MINUTES * 60:
            return True
        return when >= self.op_since.get(key, 0.0)

    def expire(self, now: float) -> bool:
        """No more waiting for a QSL from an op that is over: its end went by (as last heard), or, its end not
        known, two hours (the longest an op runs) after we called. True when it changed."""
        if not self.chasing:
            return False
        end = self.op_end.get(base_call(self.chasing))
        since = self.chasing_since or now
        if (end is not None and since < end < now) or now - since > MAX_OP_MINUTES * 60:
            self.chasing, self.chasing_since = "", 0.0
            return True
        return False

    def as_dict(self) -> dict:
        return {"hosting": self.hosting, "host_until": self.host_until, "host_started": self.host_started,
                "chasing": self.chasing, "chasing_since": self.chasing_since, "chasers": list(self.chasers),
                "worked": dict(self.worked),
                "op_end": dict(self.op_end), "op_since": dict(self.op_since)}

    @classmethod
    def from_dict(cls, data: dict | None, now: float) -> State:
        s = cls()
        if not data:
            return s
        s.host_until = float(data.get("host_until") or 0)
        s.hosting = bool(data.get("hosting")) and s.host_until > now
        s.host_started = float(data.get("host_started") or 0) if s.hosting else 0.0
        s.chasers = [str(c) for c in data.get("chasers") or []] if s.hosting else []
        s.chasing = str(data.get("chasing") or "")
        # saved by an older version without the time: counted from now, so it still goes in two hours
        s.chasing_since = float(data.get("chasing_since") or 0) or (now if s.chasing else 0.0)
        s.expire(now)
        worked = data.get("worked") if isinstance(data.get("worked"), dict) else {}
        # an op lasts two hours at most: older ones say nothing about the ops on the air now
        s.worked = {str(c): float(t) for c, t in worked.items()
                    if isinstance(t, (int, float)) and now - t < MAX_OP_MINUTES * 60}
        for name in ("op_end", "op_since"):
            got = data.get(name) if isinstance(data.get(name), dict) else {}
            setattr(s, name, {str(c): float(t) for c, t in got.items()
                              if isinstance(t, (int, float)) and now - t < 2 * MAX_OP_MINUTES * 60})
        return s


_MINUTES = re.compile(r"off the air in (\d+)", re.IGNORECASE)
_LEFT = re.compile(r"(\d+) min left", re.IGNORECASE)


def follow(state: State, text: str, now: float, me: str) -> str | None:
    """What a message from the bot changes; returns what happened ("on_air", "off_air", "chasing",
    "chaser", "qsl", "beacon", "chasers", "time") or None."""
    t = text.strip()
    low = t.lower()
    if low.startswith(BEACON_PROMPT):
        state.awaiting_beacon = "HOST" if low.endswith("go on the air") else "CHASE"
        return "beacon"
    if low.startswith(f"{me.lower()} is on the air"):
        state.hosting, state.host_started, state.host_until = True, now, now + OP_MINUTES * 60
        state.chasers, state.awaiting_beacon = [], ""
        return "on_air"
    if low.startswith("op complete"):
        state.hosting, state.host_until, state.chasers, state.awaiting_beacon = False, 0.0, [], ""
        return "off_air"
    if low.startswith("now chasing "):
        state.chasing, state.awaiting_beacon, state.chasing_since = t.split()[2].upper(), "", now
        return "chasing"
    if low.startswith(("no beacon", "beacons arrived", "beacons had")):
        state.awaiting_beacon = ""
        return None
    if low.startswith(("staying on the air", "at the 2 hour max")):
        m = _MINUTES.search(t)
        if m:
            state.host_until = now + int(m.group(1)) * 60
        return "time"
    if low.startswith("time! "):
        words = t.split()
        if len(words) > 1 and (minutes := _int(words[1])) is not None:
            state.host_until = now + minutes * 60
        return "time"
    if low.startswith("chasers! "):
        page = parse_chasers(t)
        if page:
            state.chasers = page.items if page.number == 1 else state.chasers + page.items
        return "chasers"
    if low.startswith("no one is waiting"):
        state.chasers = []
        return "chasers"
    if low.startswith(("done needs an op", "stay needs an op", "chasers needs an op", "qsl needs an op")):
        state.hosting, state.chasers = False, []
        return "off_air"
    if low.endswith("went off the air. send cq to find another op.") and state.chasing:
        if base_call(t.split()[0]) == base_call(state.chasing):
            state.chasing = ""
        return "chasing"
    de = parse_de(t)
    if de:
        call, _grid, _text, qsl = de
        if qsl:
            state.worked[base_call(call)] = now
            if base_call(call) == base_call(state.chasing):
                state.chasing = ""
            return "qsl"
        if state.hosting and call not in state.chasers:
            state.chasers.append(call)
        return "chaser"
    if state.hosting and "chasing" in low and (m := _LEFT.search(t)):
        state.host_until = now + int(m.group(1)) * 60
        return "time"
    return None


# ─── the log: every QSO and award kept (never cleared), and what it adds up to ───

_AWARD = re.compile(r"^you earned (.+?)!", re.IGNORECASE)


def award_of(text: str) -> str | None:
    """'You earned First APRS-IS QSO! aprsota.org/...' → 'First APRS-IS QSO'."""
    m = _AWARD.match(text.strip())
    return m.group(1).strip() if m else None


def qso(now: float, role: str, station: str, text: str = "", grid: str | None = None,
        where: tuple[float, float] | None = None, here: tuple[float, float] | None = None) -> dict:
    """One QSO for the log. role: "chase" (we called a host and got its QSL) or "host" (on our op, we sent a
    chaser our QSL). The distance from where we were, when both places are known."""
    from .tracker import distance_m  # noqa: PLC0415

    where = where or grid_to_latlon(grid)
    from .locgrid import name as locator  # noqa: PLC0415

    km = round(distance_m(*here, *where) / 1000, 1) if here and where else None
    return {"time": now, "role": role, "station": station.upper(), "grid": grid or "", "km": km,
            "text": text.strip(), "my_grid": locator(*here, 6) if here else ""}


def log_from_feed(feed, here: tuple[float, float] | None = None) -> tuple[list[dict], list[dict]]:
    """QSOs and awards found in the talk with the bot (for a log that did not exist yet: what is still in the
    feed comes in)."""
    log: list[dict] = []
    awards: list[dict] = []
    grids: dict[str, str] = {}
    for e in feed:
        text, now = str(e.get("text", "")), float(e.get("time", 0) or 0)
        page = parse_cq(text, now)
        if page:
            grids.update({base_call(op.station): op.grid for op in page.items if op.grid})
        if e.get("kind") == "out":
            if command_of(text) == "QSL" and len(text.split()) > 1:
                words = text.split()
                call = words[0][1:] if words[0].startswith("@") else words[1].lstrip("@")
                if call:
                    log.append(qso(now, "host", call, " ".join(words[2:]), grids.get(base_call(call)), here=here))
            continue
        de = parse_de(text)
        if de and de[3]:
            log.append(qso(now, "chase", de[0], de[2], grids.get(base_call(de[0])), here=here))
        elif de and de[1]:
            grids[base_call(de[0])] = de[1]
        name = award_of(text)
        if name:
            awards.append({"time": now, "name": name})
    return log, awards


def stats(log: list[dict], now: float, day_start: float) -> dict:
    """What the log adds up to: QSOs (all, as a chaser, on our ops, today), different stations, the furthest."""
    far = max((q for q in log if q.get("km") is not None), key=lambda q: q["km"], default=None)
    return {
        "total": len(log),
        "chased": sum(1 for q in log if q.get("role") == "chase"),
        "hosted": sum(1 for q in log if q.get("role") == "host"),
        "stations": len({base_call(q.get("station", "")) for q in log}),
        "today": sum(1 for q in log if q.get("time", 0) >= day_start),
        "far": far,
    }


# ─── the log as ADIF (for other logbooks) ────────────────────────────────

def _ascii(text: str) -> str:
    """ADIF fields are ASCII: accents dropped (Plzeň → Plzen), anything else left out."""
    import unicodedata  # noqa: PLC0415

    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join("".join(ch for ch in plain if " " <= ch <= "~").split())


def _field(name: str, value: object) -> str:
    text = _ascii(str(value)) if value is not None else ""
    return f"<{name}:{len(text)}>{text} " if text else ""


def adif_record(q: dict, my_call: str, band: str | None = None, my_grid: bool = True,
                extra: tuple[tuple[str, str], ...] = ()) -> str:
    """One QSO of the log as an ADIF record (see to_adif); "" for one without a station or a time."""
    import datetime as dt  # noqa: PLC0415

    me = base_call(my_call)
    station = str(q.get("station", "")).upper()
    if not station or not q.get("time"):
        return ""
    when = dt.datetime.fromtimestamp(float(q["time"]), dt.timezone.utc)
    grid = q.get("grid") or ""
    mine = (q.get("my_grid") or "") if my_grid else ""
    chase = q.get("role") == "chase"
    rec = [_field("CALL", base_call(station)), _field("QSO_DATE", when.strftime("%Y%m%d")),
           _field("TIME_ON", when.strftime("%H%M%S")), _field("BAND", band), _field("MODE", "PKT"),
           _field("STATION_CALLSIGN", me), _field("OPERATOR", me),
           _field("GRIDSQUARE", grid if _GRID.match(grid) else ""),
           _field("MY_GRIDSQUARE", mine if _GRID.match(mine) else ""),
           _field("DISTANCE", q.get("km")),
           _field("SIG" if chase else "MY_SIG", "APRSOTA"),
           _field("SIG_INFO" if chase else "MY_SIG_INFO", station if chase else my_call.upper()),
           _field("COMMENT", q.get("text") or ""), *(_field(n, v) for n, v in extra), "<EOR>\n"]
    return "".join(rec)


def to_adif(log: list[dict], my_call: str, program: str = "APRS & Packet", version: str = "",
            band: str | None = None) -> str:
    """The QSO log in ADIF 3.1.4: one record a QSO, times in UTC, MODE PKT (APRS has no ADIF mode of its own),
    the op as SIG APRSOTA (the host's call in SIG_INFO; MY_SIG for our own ops). Callsigns without the APRS SSID
    (-7, -9…), which logbooks and QSL services do not take. The band only when asked ("2m"): an APRS OTA QSO may
    have gone over the internet, and the APRS frequency differs by region, so no FREQ."""
    import datetime as dt  # noqa: PLC0415

    me = base_call(my_call)
    out = [f"APRS OTA log of {me}, exported by {_ascii(program)}\n",
           _field("ADIF_VER", "3.1.4"), _field("PROGRAMID", program), _field("PROGRAMVERSION", version),
           _field("CREATED_TIMESTAMP", dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d %H%M%S")), "<EOH>\n\n"]
    out += [adif_record(q, my_call, band) for q in sorted(log, key=lambda q: q.get("time", 0))]
    return "".join(out)
