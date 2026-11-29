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
    word = text.strip().split(" ", 1)[0].upper() if text.strip() else ""
    if word.startswith("@"):
        return "CHASE"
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
    words = text.strip().split(" ")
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
    chasers: list[str] = field(default_factory=list)  # relayed to us, waiting on our QSL, longest first
    awaiting_beacon: str = ""  # "HOST" or "CHASE": the bot asked for our position report
    worked: dict[str, float] = field(default_factory=dict)  # hosts whose QSL we got (base call: when)

    def has_worked(self, station: str, now: float) -> bool:
        """We have this host's QSL from its op now on the air (an op lasts two hours at most)."""
        when = self.worked.get(base_call(station))
        return when is not None and now - when < MAX_OP_MINUTES * 60

    def as_dict(self) -> dict:
        return {"hosting": self.hosting, "host_until": self.host_until, "host_started": self.host_started,
                "chasing": self.chasing, "chasers": list(self.chasers), "worked": dict(self.worked)}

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
        worked = data.get("worked") if isinstance(data.get("worked"), dict) else {}
        s.worked = {str(c): float(t) for c, t in worked.items()
                    if isinstance(t, (int, float)) and now - t < MAX_OP_MINUTES * 60}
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
        state.chasing, state.awaiting_beacon = t.split()[2].upper(), ""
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
    km = round(distance_m(*here, *where) / 1000, 1) if here and where else None
    return {"time": now, "role": role, "station": station.upper(), "grid": grid or "", "km": km,
            "text": text.strip()}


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
                call = words[1].lstrip("@")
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
