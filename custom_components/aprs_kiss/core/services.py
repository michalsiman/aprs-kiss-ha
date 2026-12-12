"""Services on APRS-IS that answer an APRS message (from the registry at aprs.hemna.com and each one's own docs).

Each is a callsign to write to, with its commands; the answer comes back as a message in that conversation. Sent
by radio like any message: an iGate in range passes it on. A command with arguments (Slot) is built in a small
form: a choice of the words the service knows, or a field to type (a callsign, a place, an address).

- FIND (aprs.wiki/find): a callsign → when and where it was last heard, iGate, speed, distance, locator.
- WHOIS: a callsign → the licence database's name and place.
- ECHOMY: "TEST" → the hops and distance the message took.
- WXNOW (hemna/aprsd-wxnow-plugin): "n[earest] [count]" → the nearest weather stations, 5 at most.
- WXBOT: "[where] [when] [what] [outnet]", all optional, the NWS
  forecast (USA); where = City,ST (first), ZIP, callsign, CWOP id, locator, lat/lon, ICAO or IATA; when = today,
  tonight, tomorrow [night], a weekday [night]; what = brief, full, current, metar, cwop, help.
- UTC: "TIME" (or UTC, T, Z).
- CA2RXU-15 (APRS_WX_REPORT_STATION): "WRH" → the weather at our position (as aprs.fi knows it), "W <city>" → in a
  city, "?EQ" → earthquakes near us (USGS, the last 24 h), "?HFR <direction> <km>" → HF bands towards a direction
  and distance (VOACAP), "HELP" → the rest. One station: it may be off the air now and then.
- 9M2PJU-4 (hamradio.my/9m2pju-aprs-bot): weather (today, tomorrow, "<city> <day>", metar/taf <icao>,
  cwop <id>), sun and moon (riseset, sunrise, sunset, moonrise, moonset, moonphase [callsign]), prop [band],
  whereami, whereis/distance/bearing/track <callsign>, sota, pota, satpass/satfreq <satellite>,
  repeater [2m|70cm] [c4fm|dmr|dstar|fm] [top2..top5], places nearby (fuel, hospital, atm…), sonde <id>,
  posmsg <e-mail>, dapnet/dapnethp <callsign> <text>; "imperial" or "metric" after a weather command.
- REPEAT (hemna/aprsd-repeat-plugins): "n[earest] [count] [band] [+filter…]" → the nearest repeaters to our last
  beacon; count 1-10, band 160m … 3cm (2m when left out), filters ares, races, skywarn, allstar, echolink, irlp,
  wires, dmr, dstar (several at once). "+fm" is read as a band (ends in m) and lost: not offered.
- EMAIL-2 (aprs-is.net/Email.aspx): "<address> <text>" in 67 characters; "<shortcut> <address>" saves a shortcut,
  "<shortcut> <text>" sends with it, "<shortcut> L" lists, "<shortcut> R" removes; "get" fetches waiting e-mail.
- MAILMY (9M2PJU): "EMAIL <address> <text>", more lines, "SEND"; 5 an hour.
- MAIL (aprs.wiki/mail, NA7Q): "@CALL text", "APRSM", "del", "join <group>", "unjoin <group>", "#group text".
- QRX (qrx.forkum.net): REG, UNREG, I, R, N, D, CLR, RLY [ALL], W, A, S, NOTIFY ON|OFF, QUIET n, SET TIMEOUT s,
  GET SETTINGS, IGNORE/UNIGNORE/WHICH <call>, SET IDENT <ssid> <type>, SPLIT/UNSPLIT n, HELP, BUG <text>.
- WLNK-1 (Winlink APRSLink, see winlink.py): L, R#, Y#, F# <address>, K#, SP <address> <subject>, SMS <address>
  <text>, /EX, P, A name=address, AL, I, ?.
- ANSRVR, CQSRVR (aprs-is.net/CQSrvr.aspx): CQ <group> <text>, J <group>, U <group>, L, ?, ? <group>,
  K <group…>, D <group> [description]. ANSRVR also runs #APRSThursday (its own screen).
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_TEXT = 67  # one APRS message
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass(frozen=True)
class Slot:
    """An argument of a command: one of `choices`, or (without choices) typed."""
    name: str  # its label: the message key svc_p_<name>
    choices: tuple[str, ...] = ()
    required: bool = False
    default: str = ""
    hint: str = ""  # an example in the typed field (a format: not translated)
    upper: bool = False  # a callsign: in capitals
    prefix: str = ""  # put before the value ("@" for a callsign in MAIL, "+" for REPEAT's filters)
    glue: bool = False  # straight after the word before, no space ("R" + "1" → "R1")
    multi: bool = False  # several of the choices at once (REPEAT's filters)


@dataclass(frozen=True)
class Command:
    text: str  # the command's word(s); for a plain command the whole message
    label: str = ""  # the button's text: a message key when it starts with "svc_", else as it is
    slots: tuple[Slot, ...] = ()
    tail: str = ""  # a word after the arguments ("<shortcut> L")

    def build(self, values: dict[str, str] | None = None) -> str:
        """The message with these arguments (a slot's value; a multi slot's values space-separated)."""
        values = values or {}
        words = self.text.split() if self.text.strip() else []
        for slot in self.slots:
            value = (values.get(slot.name) or slot.default or "").strip()
            if not value:
                continue
            for part in (value.split() if slot.multi else [value]):
                part = slot.prefix + (part.upper() if slot.upper else part)
                if slot.glue and words:
                    words[-1] += part
                else:
                    words.append(part)
        if self.tail:
            words.append(self.tail)
        return " ".join(words)

    def missing(self, values: dict[str, str] | None = None) -> list[str]:
        """The required arguments still empty (their names)."""
        values = values or {}
        return [s.name for s in self.slots if s.required and not (values.get(s.name) or s.default or "").strip()]


def c(text: str, *slots: Slot, label: str = "", tail: str = "") -> Command:
    return Command(text, label, tuple(slots), tail)


def _call(name: str = "call", required: bool = True, **kw) -> Slot:
    return Slot(name, required=required, hint="N0CALL-9", upper=True, **kw)


def _text(name: str = "text", required: bool = True, **kw) -> Slot:
    return Slot(name, required=required, **kw)


ADDRESS = Slot("address", required=True, hint="name@example.com")
GROUP = Slot("group", required=True, hint="GROUP")
NUMBER = Slot("number", choices=tuple(str(n) for n in range(1, 11)), required=True, default="1", glue=True)
WX_WHEN = ("today", "tonight", "tomorrow", "tomorrow night", *(f"{d}{n}" for d in DAYS for n in ("", " night")))
REPEAT_BANDS = ("160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m", "2m", "1.25m", "70cm",
                "33cm", "23cm", "13cm", "9cm", "5cm", "3cm")
REPEAT_FILTERS = ("echolink", "allstar", "irlp", "wires", "dmr", "dstar", "ares", "races", "skywarn")
PLACES = ("fuel", "hospital", "clinic", "pharmacy", "police", "fire_station", "atm", "bank", "hotel", "restaurant",
          "cafe", "pub", "supermarket", "train_station", "post_office", "toilets", "drinking_water")
DIRECTIONS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
QRX_TYPES = ("HT", "MOBILE", "BASE", "DIGI", "IGATE", "WX", "UNMANNED")


def _groups() -> tuple[Command, ...]:
    """ANSRVR's and CQSRVR's commands (the same)."""
    return (c("CQ", GROUP, _text()), c("J", GROUP), c("U", GROUP), c("L"), c("?"), c("?", GROUP),
            c("K", Slot("groups", required=True, hint="GROUP1 GROUP2")),
            c("D", GROUP, _text("description", required=False)))


@dataclass(frozen=True)
class Service:
    call: str
    key: str  # the description's message key; its one-line summary is key + "_s"
    group: str  # GROUPS
    commands: tuple[Command, ...]
    recent: bool = False  # the stations messaged lately offered as buttons too (FIND, WHOIS)


GROUPS = ("lookup", "weather", "sky", "repeaters", "mail", "groups")  # in this order; the title is svc_g_<name>

SERVICES = (
    Service("FIND", "svc_find", "lookup", (c("", _call()),), recent=True),
    Service("WHOIS", "svc_whois", "lookup", (c("", _call()),), recent=True),
    Service("ECHOMY", "svc_echo", "lookup", (c("TEST"),)),
    Service("WXNOW", "svc_wxnow", "weather", (
        c("nearest"), c("nearest", Slot("count", choices=("2", "3", "4", "5"), required=True, default="3")))),
    Service("WXBOT", "svc_wxbot", "weather", (
        c("brief"), c("current"), c("full"), c("metar"), c("cwop"), c("help"),
        c("", Slot("where", hint="Boston,MA · 90210 · N0CALL · FN42 · KJFK"), Slot("when", choices=WX_WHEN),
          Slot("what", choices=("brief", "full", "current", "metar", "cwop")), Slot("extra", choices=("outnet",)),
          label="svc_c_forecast"))),
    Service("CA2RXU-15", "svc_wxreport", "weather", (
        c("WRH"), c("?EQ"), c("HELP"), c("W", Slot("where", required=True, hint="Prague")),
        c("?HFR", Slot("direction", choices=DIRECTIONS, required=True, default="NE"),
          Slot("km", choices=("500", "1000", "2000", "3000", "5000", "8000", "12000"), required=True,
               default="3000")))),
    Service("UTC", "svc_utc", "sky", (c("TIME"),)),
    Service("9M2PJU-4", "svc_sat", "sky", (
        c("today"), c("tomorrow"), c("whereami"), c("riseset"), c("moonphase"), c("prop"), c("sota"), c("pota"),
        c("repeater"),
        c("", Slot("where", required=True, hint="kuala lumpur,my"), Slot("when", choices=("today", "tomorrow", *DAYS)),
          Slot("units", choices=("metric", "imperial")), label="svc_c_forecast"),
        c("", Slot("what", choices=("metar", "taf"), required=True, default="metar"),
          Slot("icao", required=True, hint="WMKK", upper=True), label="metar"),
        c("cwop", Slot("id", required=True, hint="DW1234", upper=True)),
        c("", Slot("what", choices=("riseset", "sunrise", "sunset", "moonrise", "moonset", "moonphase"),
                   required=True, default="sunrise"), _call(required=False), label="sunrise"),
        c("prop", Slot("band", choices=("80", "60", "40", "30", "20", "17", "15", "12", "10"), required=True,
                       default="40")),
        c("", Slot("what", choices=("whereis", "distance", "bearing", "track"), required=True, default="whereis"),
          _call(), label="whereis"),
        c("", Slot("what", choices=("sota alerts", "pota alerts"), required=True, default="sota alerts"),
          label="alerts"),
        c("satpass", Slot("sat", required=True, hint="iss · ao-91 · so-50")),
        c("satfreq", Slot("sat", required=True, hint="iss · noaa-19")),
        c("repeater", Slot("band", choices=("2m", "70cm")), Slot("mode", choices=("fm", "c4fm", "dmr", "dstar")),
          Slot("best", choices=("top2", "top3", "top4", "top5"))),
        c("", Slot("amenity", choices=PLACES, required=True, default="fuel")),
        c("sonde", Slot("id", required=True, hint="T1234567", upper=True)),
        c("posmsg", ADDRESS),
        c("", Slot("what", choices=("dapnet", "dapnethp"), required=True, default="dapnet"), _call(), _text(),
          label="dapnet"))),
    Service("REPEAT", "svc_repeat", "repeaters", (
        c("n"), c("n 3 2m"), c("n 3 70cm"),
        c("n", Slot("count", choices=tuple(str(n) for n in range(1, 11)), default="3"),
          Slot("band", choices=REPEAT_BANDS, default="2m"), Slot("filter", choices=REPEAT_FILTERS, prefix="+",
                                                                  multi=True), label="nearest"),
        c("help nearest"))),
    Service("EMAIL-2", "svc_email2", "mail", (
        c("", ADDRESS, _text(), label="svc_c_email"),
        c("", Slot("shortcut", required=True, hint="me"), _text(), label="svc_c_shortcut"),
        c("", Slot("shortcut", required=True, hint="me"), ADDRESS, label="svc_c_shortcut_new"),
        c("", Slot("shortcut", required=True, hint="me"), tail="L", label="svc_c_shortcut_list"),
        c("", Slot("shortcut", required=True, hint="me"), tail="R", label="svc_c_shortcut_del"),
        c("get"))),
    Service("MAILMY", "svc_mail", "mail", (c("EMAIL", ADDRESS, _text(required=False)), c("SEND"))),
    Service("MAIL", "svc_aprsmail", "mail", (
        c("APRSM"), c("", _call(prefix="@"), _text(), label="svc_c_to_station"),
        c("", Slot("group", required=True, hint="GROUP", prefix="#"), _text(), label="svc_c_to_group"),
        c("join", GROUP), c("unjoin", GROUP), c("del"))),  # aprs.wiki/mail (NA7Q)
    Service("QRX", "svc_qrx", "mail", (
        c("REG"), c("I"), c("R"), c("N"), c("D"), c("RLY"), c("RLY ALL"), c("W"), c("A"), c("S"), c("CLR"),
        c("NOTIFY ON"), c("NOTIFY OFF"), c("GET SETTINGS"), c("HELP"), c("UNREG"),
        c("QUIET", Slot("minutes", required=True, hint="30")),
        c("SET TIMEOUT", Slot("seconds", choices=("60", "120", "300", "600", "1800", "3600"), required=True,
                              default="300")),
        c("IGNORE", _call()), c("UNIGNORE", _call()), c("WHICH", _call()),
        c("SET IDENT", Slot("ssid", choices=tuple(str(n) for n in range(16)), required=True, default="7"),
          Slot("type", choices=QRX_TYPES, required=True, default="HT")),
        c("SPLIT", Slot("number", required=True, hint="2")), c("UNSPLIT", Slot("number", required=True, hint="2")),
        c("BUG", _text()))),
    Service("WLNK-1", "svc_winlink", "mail", (
        c("L"), c("R", NUMBER), c("Y", NUMBER), c("F", NUMBER, ADDRESS), c("K", NUMBER),
        c("SP", ADDRESS, _text("subject")), c("SMS", ADDRESS, _text()), c("/EX"), c("P"),
        c("A", Slot("name", required=True, hint="mom"), Slot("address", required=True, hint="name@example.com",
                                                             prefix="=", glue=True), label="svc_c_alias"),
        c("AL"), c("I"), c("?"))),
    Service("ANSRVR", "svc_ansrvr", "groups", _groups()),
    Service("CQSRVR", "svc_cqsrvr", "groups", _groups()),
)

BY_CALL = {s.call: s for s in SERVICES}

SLOT_NAMES = sorted({slot.name for s in SERVICES for cmd in s.commands for slot in cmd.slots})
LABEL_KEYS = sorted({cmd.label for s in SERVICES for cmd in s.commands if cmd.label.startswith("svc_")})


def find(call: str | None) -> Service | None:
    """The service with this callsign (any case), or None."""
    return BY_CALL.get((call or "").strip().upper())


def grouped() -> list[tuple[str, list[Service]]]:
    """The services under their groups' names, in GROUPS order."""
    return [(g, [s for s in SERVICES if s.group == g]) for g in GROUPS]


def recent_partners(calls: list[str], limit: int = 4) -> list[str]:
    """The stations messaged lately (newest first), without the services themselves and duplicates: buttons for
    FIND and WHOIS."""
    out: list[str] = []
    for call in calls:
        call = (call or "").strip().upper()
        if call and call not in BY_CALL and call not in out and not call.startswith("#"):
            out.append(call)
        if len(out) >= limit:
            break
    return out
