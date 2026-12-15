"""The monitor's search: which lines to show for what was typed in its search box.

Free text and field terms, all of which a line must match (AND):

    N2CALL                  the text anywhere in the line
    "hello world"           a phrase with spaces, in quotes
    source: N2CALL          from N2CALL, any SSID (N2CALL, N2CALL-9, …)
    source: N2CALL-9        from N2CALL-9 only; N2CALL-0 is N2CALL without an SSID only
    to: APDW*               * stands for any letters (? for one)
    from: N2CALL,N0CALL     a comma: either of them
    -type: weather          a minus in front: the lines that do NOT match

Fields (the names in brackets are the same field):
    source (from, src)        the sender; for third-party traffic ("}") also the station inside
    destination (to, dest, dst) the AX.25 destination (APRS, APDW17, …) or a message's addressee
    path (via, digi)          a digipeater or iGate in the path (with or without the * of a used one)
    type (t)                  position, weather, message, bulletin, object, item, status, telemetry, query,
                              capabilities, thirdparty, nmea, other (a beginning is enough: pos, wx, msg, obj, …)
    object (obj, item, name)  an object's or item's name: every packet that carries it, whoever sent it
    port (if, interface)      rf (heard on or sent by the radio) or is (APRS-IS, the internet)

Capitals never matter. A word with a colon that is not a field name ("ack12:") is searched as text.

Works on the monitor's lines as the engine writes them:
    '12:04:05 << OK1ABC>APRS,WIDE1-1* <UI>: !5005.00N/01400.00E>'   (the radio, TNC style)
    '12:04:05 << [IS] OK1ABC>APRS,TCPIP*,qAC,T2CZ:!5005.00N/…'     (APRS-IS, TNC2)
Only the standard library; the type is told by the APRS data type identifier (APRS 1.2 ch. 5), no full parse.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field

FIELDS = {
    "source": "source", "from": "source", "src": "source",
    "destination": "dest", "dest": "dest", "dst": "dest", "to": "dest",
    "path": "path", "via": "path", "digi": "path",
    "type": "type", "t": "type",
    "object": "object", "obj": "object", "item": "object", "name": "object",
    "port": "port", "if": "port", "interface": "port",
}

TYPES = ("position", "weather", "message", "bulletin", "object", "item", "status", "telemetry", "query",
         "capabilities", "thirdparty", "nmea", "other")
TYPE_ALIASES = {"pos": "position", "wx": "weather", "msg": "message", "bln": "bulletin", "obj": "object",
                "tlm": "telemetry", "3rd": "thirdparty", "mice": "position", "mic-e": "position"}
PORTS = {"rf": "rf", "radio": "rf", "is": "is", "aprs-is": "is", "aprsis": "is", "internet": "is", "inet": "is",
         "net": "is"}

# '12:04:05 << ' then '[IS] ' for APRS-IS, then 'SRC>DEST,PATH' and ' <UI>: info' (radio) or ':info' (APRS-IS)
_LINE = re.compile(r"^\d\d:\d\d:\d\d (?:<<|>>) (\[IS\] )?([^\s>]+)>([^\s,:<]+)((?:,[^\s,:<]+)*)"
                   r"(?: <([^>]*)>(?:: ?(.*))?|:(.*))?$", re.S)
_TNC2 = re.compile(r"^([^\s>]+)>([^\s,:]+)((?:,[^\s,:]+)*):(.*)$", re.S)


@dataclass
class Fields:
    """What a monitor line says, as far as the search needs it."""
    internet: bool = False
    sources: list[str] = field(default_factory=list)
    dests: list[str] = field(default_factory=list)
    path: list[str] = field(default_factory=list)
    types: set[str] = field(default_factory=set)
    objects: list[str] = field(default_factory=list)


def _symbol_code(body: str) -> str:
    """The symbol code of a position (APRS 1.2 ch. 8, 9): uncompressed after lat/table/lon, compressed at 9."""
    if body[:1].isdigit() or body[:1] == " ":
        return body[18:19]
    return body[9:10]


def _describe(info: str, out: Fields, depth: int = 0) -> None:
    """The types and object names of an APRS information field."""
    if not info:
        out.types.add("other")
        return
    dti = info[0]
    if dti in "!=":
        out.types.add("position")
        if _symbol_code(info[1:]) == "_":
            out.types.add("weather")
    elif dti in "/@":
        out.types.add("position")
        if _symbol_code(info[8:]) == "_":
            out.types.add("weather")
    elif dti in "`'\x1c\x1d":
        out.types.add("position")  # Mic-E
        if info[7:8] == "_":
            out.types.add("weather")
    elif dti == "$":
        out.types.add("weather" if info.startswith("$ULTW") else "nmea")
        if not info.startswith("$ULTW"):
            out.types.add("position")
    elif dti in "_#*":
        out.types.add("weather")
    elif dti == ":" and len(info) >= 11 and info[10] == ":":
        addressee = info[1:10].strip()
        text = info[11:]
        out.dests.append(addressee.upper())
        if addressee.upper().startswith(("BLN", "NWS")):
            out.types.add("bulletin")
        elif text.startswith(("PARM.", "UNIT.", "EQNS.", "BITS.")):
            out.types.add("telemetry")
        else:
            out.types.add("message")
    elif dti == ";" and len(info) >= 11:
        out.types.add("object")
        out.objects.append(info[1:10].strip().upper())
        if _symbol_code(info[18:]) == "_":
            out.types.add("weather")
    elif dti == ")":
        m = re.match(r"\)([^!_]{3,9})([!_])(.*)", info, re.S)
        out.types.add("item")
        if m:
            out.objects.append(m.group(1).strip().upper())
            if _symbol_code(m.group(3)) == "_":
                out.types.add("weather")
    elif dti == ">":
        out.types.add("status")
    elif dti == "<":
        out.types.add("capabilities")
    elif dti == "?":
        out.types.add("query")
    elif dti == "T" and info.startswith("T#"):
        out.types.add("telemetry")
    elif dti == "}":
        out.types.add("thirdparty")
        m = _TNC2.match(info[1:])
        if m and depth < 2:  # the station inside matters: its call, its type, its object
            out.sources.append(m.group(1).upper())
            _describe(m.group(4), out, depth + 1)
    else:
        out.types.add("other")


def fields(line: str) -> Fields | None:
    """The fields of a monitor line; None for a note ('? undecodable frame …') that has none."""
    m = _LINE.match(line)
    if not m:
        return None
    internet, source, dest, path, kind, rf_info, is_info = m.groups()
    out = Fields(internet=bool(internet), sources=[source.upper()], dests=[dest.upper()],
                 path=[p.rstrip("*").upper() for p in path.split(",") if p])
    if internet or kind == "UI":
        _describe(is_info if internet else (rf_info or ""), out)
    else:
        out.types.add("other")  # a connected link's frames (I, RR, SABM, …): no APRS in them
    return out


def _call_matches(pattern: str, call: str) -> bool:
    """N2CALL: any SSID; N2CALL-9: that one; N2CALL-0: none; with * or ?: as typed (N2CALL-* = with an SSID)."""
    if any(c in pattern for c in "*?["):
        return fnmatch.fnmatchcase(call, pattern)
    base, dash, ssid = pattern.partition("-")
    if not dash:
        return call == base or (call.startswith(base + "-"))
    if ssid == "0":
        return call == base
    return call == pattern


def _name_matches(pattern: str, name: str) -> bool:
    if any(c in pattern for c in "*?["):
        return fnmatch.fnmatchcase(name, pattern)
    return name == pattern


@dataclass
class Term:
    field: str  # "" for free text
    values: list[str]
    negate: bool = False

    def _hit(self, line: str, low: str, info: Fields | None) -> bool:
        if not self.field:
            return self.values[0].lower() in low
        if self.field == "port":
            internet = info.internet if info else line[12:17] == "[IS] "
            return any((v == "is") == internet for v in self.values)
        if info is None:
            return False
        if self.field == "source":
            return any(_call_matches(v, c) for v in self.values for c in info.sources)
        if self.field == "dest":
            return any(_call_matches(v, c) for v in self.values for c in info.dests)
        if self.field == "path":
            return any(_call_matches(v, c) for v in self.values for c in info.path)
        if self.field == "type":
            return any(v in info.types for v in self.values)
        if self.field == "object":
            return any(_name_matches(v, n) for v in self.values for n in info.objects)
        return False

    def matches(self, line: str, low: str, info: Fields | None) -> bool:
        return self._hit(line, low, info) != self.negate


def _tokens(text: str) -> list[str]:
    """Words, a "quoted phrase" kept whole (also after a colon: object:"MY OBJ")."""
    return re.findall(r'-?[^\s"]*"[^"]*"?|\S+', text)


def _unquote(word: str) -> str:
    return word.replace('"', "")


@dataclass
class Search:
    """What was typed, read into terms. Empty: every line matches."""
    text: str = ""
    terms: list[Term] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # the values not understood ("type: banana")

    def __bool__(self) -> bool:
        return bool(self.terms) or bool(self.errors)

    @property
    def needs_fields(self) -> bool:
        return any(t.field not in ("", "port") for t in self.terms)

    def matches(self, line: str) -> bool:
        if self.errors:
            return False  # a term not understood: nothing rather than everything
        if not self.terms:
            return True
        low = line.lower()
        info = fields(line) if self.needs_fields else None
        return all(t.matches(line, low, info) for t in self.terms)

    def marks(self) -> list[str]:
        """The texts to highlight in a shown line (lower case): the free text and the values looked for."""
        out = []
        for t in self.terms:
            if t.negate or t.field in ("type", "port"):
                continue
            out += [v.lower().removesuffix("-0").strip("*?") for v in t.values]
        return [m for m in dict.fromkeys(out) if m]


def _values(name: str, raw: str, errors: list[str]) -> list[str]:
    values = [v.strip() for v in _unquote(raw).split(",") if v.strip()]
    if name == "type":
        known = []
        for v in values:
            v = v.lower()
            v = TYPE_ALIASES.get(v, v)
            hits = [t for t in TYPES if t.startswith(v)]
            if v in TYPES:
                known.append(v)
            elif len(hits) == 1:
                known.append(hits[0])
            else:
                errors.append(v)
        return known
    if name == "port":
        known = []
        for v in values:
            if v.lower() in PORTS:
                known.append(PORTS[v.lower()])
            else:
                errors.append(v)
        return known
    return [v.upper() for v in values]


def parse(text: str) -> Search:
    """'source: N2CALL type:pos "a phrase" -port:is' read into terms, all of which a line must match."""
    search = Search(text=text)
    words = _tokens(text or "")
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        negate = word.startswith("-") and len(word) > 1
        body = word[1:] if negate else word
        name, colon, value = body.partition(":")
        key = FIELDS.get(name.lower()) if colon and name else None
        if key is None:  # free text (a minus alone, or a word whose colon is not a field's)
            text_value = _unquote(body if negate else word)
            if text_value:
                search.terms.append(Term("", [text_value], negate))
            continue
        if not value:  # 'source: N2CALL': the value is the next word
            if i >= len(words):
                continue  # still being typed
            value = words[i]
            i += 1
        values = _values(key, value, search.errors)
        if values:
            search.terms.append(Term(key, values, negate))
    return search


def _quoted(value: str) -> str:
    return f'"{value}"' if any(c in value for c in ' ",') else value


def for_station(call: str, object_of: str | None = None) -> str:
    """The search that shows a station's packets (an object's or an area's: the packets that carry its name).
    A callsign without an SSID gets -0, so its other SSIDs stay out."""
    if object_of:
        return f"object: {_quoted(call)}"
    return f"source: {call if '-' in call else call + '-0'}"


def saved_packet(entry: dict) -> tuple[str, float, bool] | None:
    """A station's last packet as the map keeps it (also across restarts): (TNC2, when, over APRS-IS).
    The radio's copy is the one kept when it was ever heard on the radio."""
    raw = entry.get("last_raw")
    if not raw:
        return None
    rf = entry.get("last_rf")
    when = rf or entry.get("last_is") or entry.get("last_heard") or 0
    return str(raw), float(when), not rf


def holds(lines, raw: str) -> bool:
    """Whether the monitor's lines still have this packet (TNC2): its sender and its contents in one line.
    The radio's lines show the path and contents in their own way ('SRC>DEST,PATH <UI>: info')."""
    head, _, info = raw.partition(":")
    source = head.partition(">")[0]
    info = info.replace("\r", "\n").rstrip()
    return any(source in line and line.rstrip().endswith(info) for line in lines)
